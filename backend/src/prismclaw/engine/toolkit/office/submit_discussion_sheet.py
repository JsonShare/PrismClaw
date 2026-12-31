"""病例讨论单的结构化提交入口：生成、验收、唯一发布与完成回执。"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from prismclaw.engine.document.export.compile import compile_document
from prismclaw.engine.document.export.office import OfficeCLI, officecli, run_batches
from prismclaw.engine.document.export.theme import get_theme
from prismclaw.engine.execution.control.completion import Criterion
from prismclaw.engine.toolkit.file.workspace import hash_file_sha256
from prismclaw.engine.toolkit.office.delivery_dirs import prepare_delivery_dirs
from prismclaw.engine.toolkit.office.discussion_delivery import (
    VERIFIER,
    verify_discussion_delivery,
)
from prismclaw.engine.toolkit.office.discussion_sheet import (
    DiscussionSheetInput,
    DiscussionSheetValidationError,
    build_export_document,
    parse_discussion_sheet,
)
from prismclaw.engine.toolkit.registry.tool_runtime import (
    ToolContext,
    error_result,
    text_result,
)
from prismclaw.infra.workspace_paths import session_dir_in
from prismclaw.schema.content.content_types import RuntimeControlArtifact, ToolResult

logger = logging.getLogger(__name__)

FILENAME = "病例讨论单.docx"


class PublishedWithoutReceiptError(RuntimeError):
    """成品已发布，但 hash、回执或完成义务登记失败；不得回报“未发布”。"""

    def __init__(self, path: Path, reason: str) -> None:
        self.path = path
        self.reason = reason
        super().__init__(f"讨论单已发布到 {path}，但交付回执不完整：{reason}")


def _workspace_relative(path: Path, workspace: Path) -> str:
    return path.resolve().relative_to(workspace.resolve()).as_posix()


def _append_exact_criteria(context: ToolContext, target: str) -> None:
    state = context.completion_state
    reviewer = context.completion_reviewer
    if state is None:
        raise RuntimeError("completion_state is not wired")
    if reviewer is None:
        raise RuntimeError("completion_reviewer is not wired")
    additions = (
        Criterion("file_exists", target, scope="exact_file"),
        Criterion("file_nonempty", target, scope="exact_file"),
        Criterion("template_verified", target, scope="exact_file", verifier=VERIFIER),
    )
    state.contract, added = reviewer.merge_criteria(state.contract, additions)
    if added:
        state.revision += 1


def _generate_and_verify(
    *,
    payload: dict[str, Any],
    workspace: Path,
    session_root: Path,
    job_id: str,
) -> tuple[Path, dict[str, Any]]:
    data = parse_discussion_sheet(payload)
    document = build_export_document(data)
    job_dir, outbox_dir = prepare_delivery_dirs(
        workspace, session_root, job_id, tool_name="submit_discussion_sheet"
    )
    docx_path = job_dir / FILENAME
    job_created = False
    outbox_created = False
    published = False
    try:
        job_dir.parent.mkdir(parents=True, exist_ok=True)
        outbox_dir.parent.mkdir(parents=True, exist_ok=True)
        job_dir.mkdir(parents=False, exist_ok=False)
        job_created = True
        outbox_dir.mkdir(parents=False, exist_ok=False)
        outbox_created = True
        (job_dir / "input.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        commands = compile_document(document, get_theme("light"))
        exe, env = officecli()
        cli = OfficeCLI(exe, env, docx_path, job_dir / "batch.json")
        closed = False
        try:
            cli.create()
            run_batches(cli, commands)
            cli.close()
            closed = True
            cli.validate()
        finally:
            if not closed:
                with contextlib.suppress(Exception):
                    cli.close()
        verification = verify_discussion_delivery(docx_path=docx_path, document=document, data=data)
        report = verification.as_metadata()
        (job_dir / "verification.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        if not verification.accepted:
            if verification.detail == "page_or_clipping_check_failed":
                raise DiscussionSheetValidationError(
                    [
                        {
                            "path": "$.content_capacity",
                            "dotted_path": "content_capacity",
                            "message": (
                                "渲染后超过一页或末行/意见区被裁切，未生成文件；"
                                "请压缩措辞后重新调用：每条候选的支持线索/证据缺口/下一步检查"
                                "只保留最关键短句，case_summary 合并次要事实，discussion_notes "
                                "减少条目并每条单行；不要用相同或更长的内容原样重试"
                            ),
                            "type": "page_overflow",
                        }
                    ]
                )
            raise ValueError(
                f"discussion verification {verification.status}: {verification.detail}"
            )

        final_path = outbox_dir / FILENAME
        # 同一会话文件系统内硬链接发布；link 对已存在目标原子失败，
        # 不像 os.rename 会覆盖旧稿。
        os.link(docx_path, final_path)
        published = True
        try:
            final_hash = hash_file_sha256(final_path)
        except Exception as exc:
            raise PublishedWithoutReceiptError(final_path, "最终内容哈希生成失败") from exc
        with contextlib.suppress(OSError):
            docx_path.unlink()
        report["content_sha256"] = final_hash
        return final_path, report
    except Exception:
        if published:
            # 已发布文件是完整且验收通过的内容；发布后的异常不能触发删除。
            raise
        if job_created:
            for name in ("input.json", "batch.json", "verification.json", FILENAME):
                with contextlib.suppress(OSError):
                    (job_dir / name).unlink()
        for created, directory in (
            (outbox_created, outbox_dir),
            (job_created, job_dir),
        ):
            if created:
                # 非空（可能有并发/外来文件）时 rmdir 失败并保留整个目录。
                with contextlib.suppress(OSError):
                    directory.rmdir()
        raise


class SubmitDiscussionSheetTool:
    name = "submit_discussion_sheet"
    description = (
        "提交结构化病例讨论单并生成一页 Word。只接受病例摘要、候选病因四列和"
        "可选讨论意见；系统完成 OOXML/PDF 验收、唯一发布和交付回执。"
        "不要用 bash/OfficeCLI 手工拼装同一交付物，不要声明 present_files。"
    )
    parameters: dict[str, Any] = DiscussionSheetInput.model_json_schema()
    side_effect = True
    tool_class = "write"
    effect_class = "local_mutation"
    # 子 loop 不记录主完成证据台账；禁止其发布只有回执、无法完成验收的文件。
    visibility_scope = "main_only"
    approval_eligible = False
    is_concurrency_safe = False

    async def execute(self, args: dict[str, Any], context: ToolContext) -> ToolResult:
        call_id = str(args.get("_call_id", ""))
        payload = {key: value for key, value in args.items() if key != "_call_id"}
        if context.subagent_depth:
            return error_result(
                call_id,
                "submit_discussion_sheet：该工具仅对主执行入口开放；"
                "子代理请返回候选材料与讨论意见，由主代理统一提交。",
            )
        if not context.session_id or not context.workspace_path:
            return error_result(call_id, "submit_discussion_sheet：缺少会话或工作区上下文。")
        workspace = Path(context.workspace_path)
        session_root = session_dir_in(workspace, context.session_id)
        job_id = f"discussion_{datetime.now(UTC).strftime('%Y%m%dT%H%M%S%f')}_{os.getpid()}"
        try:
            final_path, report = await asyncio.to_thread(
                _generate_and_verify,
                payload=payload,
                workspace=workspace,
                session_root=session_root,
                job_id=job_id,
            )
        except PublishedWithoutReceiptError as exc:
            logger.exception("discussion_sheet.published_without_receipt path=%s", exc.path)
            return error_result(
                call_id,
                "submit_discussion_sheet：文件已发布，但交付回执不完整"
                f"（{exc.reason}）；不要重复发布，也不要视为已完成交付。"
                f"请人工核对完成状态。 path={exc.path}",
                runtime_control=RuntimeControlArtifact(
                    evidence_files=(_workspace_relative(exc.path, workspace),),
                ),
            )
        except DiscussionSheetValidationError as exc:
            issues = "\n".join(f"- {issue['path']}: {issue['message']}" for issue in exc.issues)
            return error_result(
                call_id,
                f"submit_discussion_sheet：输入校验失败，未生成文件。\n{issues or str(exc)}",
            )
        except Exception as exc:
            logger.exception("discussion_sheet.delivery_failed job=%s", job_id)
            return error_result(
                call_id,
                "submit_discussion_sheet：生成或验收失败，未发布文件。"
                f" {type(exc).__name__}: {str(exc)[:500]}",
            )

        target = _workspace_relative(final_path, workspace)
        try:
            _append_exact_criteria(context, target)
        except Exception as exc:
            logger.exception("discussion_sheet.criteria_append_failed path=%s", final_path)
            return error_result(
                call_id,
                "submit_discussion_sheet：文件已发布，但交付回执不完整"
                f"（完成义务登记失败：{type(exc).__name__}）；"
                "不要重复发布，也不要视为已完成交付。请人工核对完成状态。"
                f" path={final_path}",
                runtime_control=RuntimeControlArtifact(evidence_files=(target,)),
            )
        evidence_files = (target,)
        return text_result(
            call_id,
            "病例讨论单已发布并通过验收。\n"
            f"- path: {target}\n"
            f"- sha256: {report['content_sha256']}\n"
            f"- pages: {report.get('page_count')}\n"
            "只需把该文件作为交付附件展示，不要重复生成或声明 present_files。",
            metadata={
                "content_sha256": report["content_sha256"],
                "delivery_verification": report,
                "page_count": report.get("page_count"),
            },
            runtime_control=RuntimeControlArtifact(evidence_files=evidence_files),
        )
