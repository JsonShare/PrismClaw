"""合同审查结论的唯一提交入口。

模型只提交结构化 findings；audit job 编号、findings 留档、交付物生成、
apply_report 全部由本工具在进程内确定性完成。模型不执行 bash、不拼路径、
不声明 present_files。产物写入 outbox 后由既有 ArtifactScanner 增量扫描
自动进右栏，本工具不推 WebSocket 事件。
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from prismclaw.engine.toolkit.file.workspace import (
    WorkspaceBoundaryError,
    WorkspaceResolver,
)
from prismclaw.engine.toolkit.office.review_delivery import (
    DeliveryRequest,
    deliver,
)
from prismclaw.engine.toolkit.registry.tool_runtime import (
    ToolContext,
    error_result,
    text_result,
)
from prismclaw.infra.workspace_paths import session_dir_in
from prismclaw.schema.config.config import WorkspaceConfig
from prismclaw.schema.content.content_types import ToolResult

logger = logging.getLogger(__name__)


def _lexical_source_path(
    context: ToolContext, *, session_root: Path, candidate: str
) -> Path | None:
    """按虚拟路径映射得到尚未 resolve 的词法路径，仅用于检测末级链接。"""
    raw = candidate.lstrip("/")
    if raw.startswith("inbox/"):
        return session_root / raw
    if raw.startswith("sessions/"):
        parts = raw.split("/", 2)
        if len(parts) == 3 and parts[1] == session_root.name:
            return session_root / parts[2]
        return Path(context.workspace_path) / raw
    if raw.startswith("project/"):
        return Path(context.workspace_path) / raw.removeprefix("project/")
    return None


def _resolve_source(
    context: ToolContext,
    *,
    session_root: Path,
    inbox_dir: Path,
    source_name: str,
    source_ref: str,
) -> tuple[Path | None, str]:
    """把 ref/路径/文件名解析为唯一可读原件，不按目录顺序猜同名文件。"""
    refs = tuple(getattr(context, "attachment_refs", ()) or ())
    selected = None
    if source_ref:
        selected = next((ref for ref in refs if ref.ref_id == source_ref), None)
        if selected is None:
            return None, f"source_ref {source_ref!r} 不在本轮附件清单中。"
    if selected is not None:
        # path 是已通过附件归一化的工作区相对路径；优先于可能为模型折叠
        # 的 model_path，尤其避免跨会话 sessions/<other> 被误当本会话 inbox。
        candidates = [selected.path, selected.model_path]
    elif source_name:
        exact = [ref for ref in refs if source_name in {ref.name, ref.path, ref.model_path}]
        if len(exact) > 1:
            choices = "\n".join(f"- {ref.ref_id}: {ref.model_path}" for ref in exact)
            return None, f"文件名 {source_name!r} 对应多个本轮附件，请改用 source_ref：\n{choices}"
        if len(exact) == 1:
            selected = exact[0]
            candidates = [selected.path, selected.model_path]
        else:
            candidates = [f"inbox/{source_name}"]
    else:
        return None, "缺少 source_ref 或 source_name。"

    resolver = WorkspaceResolver(WorkspaceConfig())
    last_error = ""
    for candidate in dict.fromkeys(candidates):
        # resolve_within 会把已存在的链接 resolve 成目标，必须先保留词法路径
        # 检查最后一级是否为符号链接，否则内部链接会漏过下面的 source.is_symlink。
        lexical = _lexical_source_path(context, session_root=session_root, candidate=candidate)
        if lexical is not None and lexical.is_symlink():
            try:
                lexical.resolve().relative_to(inbox_dir.resolve())
            except ValueError:
                return None, "submit_review_findings：原件路径越出 inbox，拒绝外部符号链接。"
            return None, "submit_review_findings：原件不能是符号链接，请使用实际上传文件。"
        try:
            source = resolver.resolve_within(
                Path(context.workspace_path),
                candidate,
                session_root=session_root,
            )
        except WorkspaceBoundaryError as exc:
            last_error = str(exc)
            continue
        # 审查工具不接受符号链接，避免通过链接跳出已校验的附件边界。
        if source.is_symlink() or not source.is_file():
            last_error = f"原件不存在或为符号链接：{candidate}"
            continue
        if selected is None:
            try:
                source.resolve().relative_to(inbox_dir.resolve())
            except ValueError:
                return None, f"source_name 只能读取本会话 inbox 原件，收到 {candidate!r}。"
        return source, ""
    return None, (
        f"submit_review_findings：无法定位唯一原件 {source_ref or source_name!r}。"
        f"{last_error}。请使用本轮附件清单中的 source_ref，不要拼物理路径。"
    )


def _cleanup_failed_job(job_dir: Path, outbox_dir: Path) -> None:
    """失败的 job 不留半成品：只清理本工具刚写的文件与空目录。

    rmdir 仅在目录为空时成功；若 deliver 已部分产出则保留现场供排障，
    绝不递归删除任何非本工具创建的内容。
    """
    with contextlib.suppress(OSError):
        (job_dir / "findings.json").unlink(missing_ok=True)
        (job_dir / "apply_report.json").unlink(missing_ok=True)
    for directory in (outbox_dir, job_dir):
        with contextlib.suppress(OSError):
            directory.rmdir()


class SubmitReviewFindingsTool:
    name = "submit_review_findings"
    description = (
        "提交合同审查的结构化结论并生成最终交付物。这是合同审查结论的唯一入口："
        "优先传入本轮附件清单中的 source_ref；无附件清单时（如粘贴文本物化件）"
        "用会话 inbox 下的 source_name。系统会生成 Word 审阅修订版或 PDF 审阅批注版"
        "以及审查意见书。"
        "调用成功后只需把工具返回的索引表贴进回复，"
        "不要再自行撰写长篇分析、不要执行 bash、不要声明 present_files。"
    )
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {
            "source_ref": {
                "type": "string",
                "description": (
                    "本轮附件清单中的 ref_id；优先使用，"
                    "可精确定位 inbox/.refs 或跨会话引用"
                ),
            },
            "source_name": {
                "type": "string",
                "description": (
                    "会话 inbox/ 中的原件文件名，含扩展名"
                    "（.docx / .pdf / .md / .txt）；粘贴文本物化件为 粘贴合同.md。"
                    "有 source_ref 时省略"
                ),
            },
            "findings": {
                "type": "array",
                "items": {"type": "object"},
                "description": (
                    "审查结论数组。每条含 id / severity / clause / anchor.quote / issue / "
                    "basis / action / original_text / recommended_text / comment / verified / "
                    "verification_note；action 为 replace|delete|insert|comment，"
                    "各 action 的必填与留空规则由校验器在失败时返回。"
                ),
            },
            "review": {
                "type": "object",
                "description": "审查参数留档：stance / strictness / contract_type / reviewer 等",
            },
        },
        "required": ["findings", "review"],
        "additionalProperties": False,
    }
    side_effect = True
    tool_class = "write"
    effect_class = "local_mutation"
    approval_eligible = False
    is_concurrency_safe = True

    async def execute(self, args: dict[str, Any], context: ToolContext) -> ToolResult:
        call_id = args.get("_call_id", "")
        source_name = args.get("source_name")
        source_ref = args.get("source_ref")
        findings = args.get("findings")
        review = args.get("review")

        if source_name is not None and not isinstance(source_name, str):
            return error_result(call_id, "submit_review_findings：source_name 必须是字符串。")
        if source_ref is not None and not isinstance(source_ref, str):
            return error_result(call_id, "submit_review_findings：source_ref 必须是字符串。")
        source_name = source_name.strip() if isinstance(source_name, str) else ""
        source_ref = source_ref.strip() if isinstance(source_ref, str) else ""
        if not source_name and not source_ref:
            return error_result(
                call_id,
                "submit_review_findings：必须提供本轮 source_ref，或 inbox 下的 source_name。",
            )
        if source_name and (
            source_name in {".", ".."}
            or "\\" in source_name
            or Path(source_name).name != source_name
        ):
            return error_result(
                call_id,
                "submit_review_findings：source_name 只能是 inbox 下的纯文件名，"
                f"收到 {source_name!r}。",
            )
        if not isinstance(findings, list) or not findings:
            return error_result(call_id, "submit_review_findings：findings 必须是非空数组。")
        if not isinstance(review, dict):
            return error_result(call_id, "submit_review_findings：review 必须是对象。")
        if not context.session_id or not context.workspace_path:
            return error_result(
                call_id, "submit_review_findings：缺少会话上下文，无法确定交付目录。"
            )

        session_root = session_dir_in(Path(context.workspace_path), context.session_id)
        inbox_dir = session_root / "inbox"
        source, resolve_error = _resolve_source(
            context,
            session_root=session_root,
            inbox_dir=inbox_dir,
            source_name=source_name,
            source_ref=source_ref,
        )
        if source is None:
            return error_result(call_id, resolve_error)

        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f")
        audit_id = f"audit_{stamp}_{os.getpid()}"
        job_dir = session_root / "tool_results" / audit_id
        outbox_dir = session_root / "outbox" / audit_id
        delivery_payload = {
            "schema_version": "1",
            # 用实际读到的文件名留档：只传 source_ref 时 source_name 是空串，
            # 直接写进去会让 findings.json 的来源名为空。
            "source": {"name": source.name},
            "review": review,
            "findings": findings,
            "summary": {"total": len(findings)},
        }

        try:
            job_dir.mkdir(parents=True, exist_ok=True)
            outbox_dir.mkdir(parents=True, exist_ok=True)
            (job_dir / "findings.json").write_text(
                json.dumps(delivery_payload, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            report = deliver(
                DeliveryRequest(
                    source=source,
                    findings=delivery_payload,
                    outbox=outbox_dir,
                    report=job_dir / "apply_report.json",
                )
            )
        except Exception as exc:
            _cleanup_failed_job(job_dir, outbox_dir)
            logger.exception("web.contract_review.deliver_failed audit_id=%s", audit_id)
            return error_result(
                call_id,
                f"submit_review_findings：交付物生成失败（{type(exc).__name__}）：{exc}。"
                "请按提示核对原件（加密或损坏需重新上传）与 findings 后重新提交，"
                "不要改用其它方式生成文件。",
            )

        status_by_id = {item["id"]: item["status"] for item in report["items"]}
        lines = [
            f"已生成审查交付物（{audit_id}）。",
            "",
            "| 编号 | 等级 | 条款 | 落痕 |",
            "|---|---|---|---|",
        ]
        # findings 已经过 deliver 的契约校验，id / severity / clause 必然存在；
        # 这里用索引而不是 .get 兜底，缺字段时宁可报错也不要静默输出空单元格。
        for item in findings:
            state = "已落痕" if status_by_id[item["id"]] == "located" else "未落痕（见意见书）"
            clause = item["clause"].replace("|", "｜")
            lines.append(f"| {item['id']} | {item['severity']} | {clause} | {state} |")
        lines.extend(
            [
                "",
                f"共 {report['total']} 项，落痕 {report['applied_inline']} 项，"
                f"批注 {report['applied_comment']} 项，跳过 {report['skipped']} 项。",
                "交付文件：",
            ]
        )
        for path in sorted(outbox_dir.iterdir()):
            if path.is_file():
                lines.append(f"- outbox/{audit_id}/{path.name}")
        lines.extend(
            [
                "",
                "把以上索引表原样贴入回复即可；不要复述长篇分析，不要编造下载链接。",
            ]
        )
        return text_result(call_id, "\n".join(lines))
