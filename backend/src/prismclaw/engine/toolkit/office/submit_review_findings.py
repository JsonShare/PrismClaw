"""合同审查结论的唯一提交入口。

模型只提交结构化 findings；audit job 编号、findings 留档、交付物生成、
apply_report 全部由本工具在进程内确定性完成。模型不执行 bash、不拼路径、
不声明 present_files。产物写入 outbox 后由既有 ArtifactScanner 增量扫描
自动进右栏，本工具不推 WebSocket 事件。
"""

from __future__ import annotations

import contextlib
import logging
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from prismclaw.engine.toolkit.file.workspace import (
    WorkspaceBoundaryError,
    WorkspaceResolver,
    assert_no_path_symlink,
    attachment_tool_path,
    hash_file_sha256,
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
from prismclaw.schema.content.content_types import RuntimeControlArtifact, ToolResult

logger = logging.getLogger(__name__)


def prepare_delivery_dirs(
    workspace: Path, session_root: Path, job_id: str, *, tool_name: str
) -> tuple[Path, Path]:
    """在创建 job 前验证当前会话交付父目录及其词法链接。"""
    workspace_abs = Path(os.path.abspath(workspace))
    session_abs = Path(os.path.abspath(session_root))
    try:
        session_rel = session_abs.relative_to(workspace_abs)
    except ValueError:
        raise WorkspaceBoundaryError("提交目录不在当前工作区内。")
    try:
        for directory in (
            session_rel / "tool_results",
            session_rel / "outbox",
        ):
            assert_no_path_symlink(workspace, directory)
            resolved = (workspace / directory).resolve()
            resolved.relative_to(session_abs.resolve())
        for directory in (
            session_rel / "tool_results" / job_id,
            session_rel / "outbox" / job_id,
        ):
            candidate = workspace / directory
            if candidate.is_symlink() or candidate.exists():
                raise WorkspaceBoundaryError(f"job 目录已存在：{directory}")
    except WorkspaceBoundaryError as exc:
        raise WorkspaceBoundaryError(f"{tool_name}：交付目录不安全：{exc}") from exc
    except (ValueError, OSError) as exc:
        raise WorkspaceBoundaryError(f"{tool_name}：交付目录不安全：{exc}") from exc
    return (
        session_abs / "tool_results" / job_id,
        session_abs / "outbox" / job_id,
    )


def _resolve_source(
    context: ToolContext,
    *,
    session_root: Path,
    source_ref: str,
) -> tuple[Path | None, Any | None, str]:
    """只解析本轮清单中的 source_ref；未知 ref 不做任何文件名或目录回退。"""
    refs = tuple(getattr(context, "attachment_refs", ()) or ())
    selected = next((ref for ref in refs if ref.ref_id == source_ref), None)
    if selected is None:
        return None, None, f"source_ref {source_ref!r} 不在本轮附件清单中。"

    workspace = Path(context.workspace_path)
    try:
        assert_no_path_symlink(workspace, selected.path)
    except WorkspaceBoundaryError:
        return None, None, "submit_review_findings：原件路径包含符号链接，拒绝读取。"
    try:
        candidate = attachment_tool_path(selected, workspace, session_root)
        source = WorkspaceResolver(WorkspaceConfig()).resolve_within(
            workspace, candidate, session_root=session_root
        )
    except WorkspaceBoundaryError as exc:
        return None, None, str(exc)
    if not source.is_file():
        return None, None, f"source_ref {source_ref!r} 对应的原件不存在或不是文件。"
    task_spec = getattr(context, "task_spec", None)
    manifest = getattr(task_spec, "attachment_refs", ()) or ()
    expected = next((entry.sha256 for entry in manifest if entry.path == selected.path), None)
    if expected is None:
        return None, None, "附件缺少任务级 SHA 清单，拒绝提交。"
    if hash_file_sha256(source) != expected:
        return None, None, "attachment_changed：原件自任务恢复后已变更，请重新确认并创建任务。"
    return source, selected, ""


def _workspace_relative_path(source: Path, workspace: Path) -> str | None:
    """归档只保存工作区相对路径；无法证明包含关系时拒绝绝对路径。"""
    try:
        return source.resolve().relative_to(workspace.resolve()).as_posix()
    except ValueError:
        return None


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
        "必须逐字传入本轮附件清单中的 source_ref，不接受文件名或自行拼接路径。"
        "系统会生成 Word 审阅修订版或 PDF 审阅批注版以及审查意见书。"
        "调用成功后只需把工具返回的索引表贴进回复，"
        "不要再自行撰写长篇分析、不要执行 bash、不要声明 present_files。"
    )
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {
            "source_ref": {
                "type": "string",
                "description": "本轮附件清单中的 ref_id；可定位上传、@文件、.refs 或跨会话引用",
            },
            "findings": {
                "type": "array",
                "items": {"type": "object"},
                "description": (
                    "审查结论数组。每条含 id / severity / clause / anchor.quote / issue / "
                    "basis / action / original_text / recommended_text / comment / verified / "
                    "verification_note；action 为 replace|delete|insert|comment。"
                    "insert 固定在 original_text 之前插入，不支持 after；"
                    "replace/delete 的 original_text 可省略并默认等于 anchor.quote。"
                    "各 action 的必填与留空规则由校验器在失败时返回。"
                ),
            },
            "review": {
                "type": "object",
                "description": "审查参数留档：stance / strictness / contract_type / reviewer 等",
            },
        },
        "required": ["source_ref", "findings", "review"],
        "additionalProperties": False,
    }
    side_effect = True
    tool_class = "write"
    effect_class = "local_mutation"
    approval_eligible = False
    is_concurrency_safe = True

    async def execute(self, args: dict[str, Any], context: ToolContext) -> ToolResult:
        call_id = args.get("_call_id", "")
        allowed_args = set(self.parameters["properties"]) | {"_call_id"}
        unknown_args = sorted(set(args) - allowed_args)
        if unknown_args:
            return error_result(
                call_id,
                f"submit_review_findings：不支持的参数 {', '.join(unknown_args)}；"
                "只能使用 source_ref、findings、review。",
            )
        source_ref = args.get("source_ref")
        findings = args.get("findings")
        review = args.get("review")

        if not isinstance(source_ref, str) or not source_ref.strip():
            return error_result(call_id, "submit_review_findings：source_ref 必须是非空字符串。")
        source_ref = source_ref.strip()
        if not isinstance(findings, list) or not findings:
            return error_result(call_id, "submit_review_findings：findings 必须是非空数组。")
        if not isinstance(review, dict):
            return error_result(call_id, "submit_review_findings：review 必须是对象。")
        if not context.session_id or not context.workspace_path:
            return error_result(
                call_id, "submit_review_findings：缺少会话上下文，无法确定交付目录。"
            )

        session_root = session_dir_in(Path(context.workspace_path), context.session_id)
        source, selected_ref, resolve_error = _resolve_source(
            context,
            session_root=session_root,
            source_ref=source_ref,
        )
        if source is None:
            return error_result(call_id, resolve_error)

        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f")
        audit_id = f"audit_{stamp}_{os.getpid()}"
        try:
            job_dir, outbox_dir = prepare_delivery_dirs(
                Path(context.workspace_path),
                session_root,
                audit_id,
                tool_name="submit_review_findings",
            )
        except Exception as exc:
            return error_result(call_id, str(exc))
        archived_path = _workspace_relative_path(source, Path(context.workspace_path))
        if archived_path is None:
            return error_result(call_id, "原件不在当前工作区内，拒绝归档宿主机绝对路径。")
        source_identity = {
            "ref": selected_ref.ref_id if selected_ref is not None else "",
            "path": archived_path,
            "name": source.name,
        }
        delivery_payload = {
            "schema_version": "2",
            "source": source_identity,
            "review": review,
            "findings": findings,
            "summary": {"total": len(findings)},
        }

        try:
            job_dir.mkdir(parents=False, exist_ok=False)
            outbox_dir.mkdir(parents=False, exist_ok=False)
            report = deliver(
                DeliveryRequest(
                    source=source,
                    findings=delivery_payload,
                    outbox=outbox_dir,
                    report=job_dir / "apply_report.json",
                    source_ref=source_identity["ref"],
                    source_path=source_identity["path"],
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
        evidence_files = tuple(
            path.relative_to(context.workspace_path).as_posix()
            for path in sorted(outbox_dir.iterdir())
            if path.is_file()
        )
        return text_result(
            call_id,
            "\n".join(lines),
            metadata={"audit_id": audit_id},
            runtime_control=RuntimeControlArtifact(evidence_files=evidence_files),
        )
