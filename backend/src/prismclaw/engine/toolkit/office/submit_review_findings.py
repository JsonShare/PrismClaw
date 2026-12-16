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
    assert_no_path_symlink,
    attachment_tool_path,
    hash_file_sha256,
)
from prismclaw.engine.toolkit.office.findings_contract import (
    FindingsValidationError,
    compile_findings,
    finding_json_schema,
)
from prismclaw.engine.toolkit.office.review_delivery import (
    DeliveryRequest,
    deliver,
    delivery_count_summary,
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
    except ValueError as exc:
        raise WorkspaceBoundaryError("提交目录不在当前工作区内。") from exc
    try:
        for directory in (
            session_rel / "tool_results",
            session_rel / "outbox",
        ):
            # 该函数按词法 posix 相对路径逐段拒绝符号链接，传 as_posix() 才是它的契约：
            # 直接传 Path 在 Windows 上会被整体当成单段，链接检查会变弱。
            assert_no_path_symlink(workspace, directory.as_posix())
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


def _findings_validation_result(
    call_id: str,
    exc: FindingsValidationError,
    *,
    session_id: str = "",
) -> ToolResult:
    """返回完整修正清单；日志/metadata 只含聚合标签，不记录合同正文。"""
    counts: dict[str, int] = {}
    dimensions: dict[tuple[str, str, str], int] = {}
    for issue in exc.issues:
        counts[issue.code] = counts.get(issue.code, 0) + 1
        key = (issue.code, issue.action or "-", issue.field or "-")
        dimensions[key] = dimensions.get(key, 0) + 1

    from prismclaw.engine.foundation.metrics import emit

    emit(
        "contract_review.findings.validation_failed",
        1.0,
        labels={"error_code": "findings_validation_failed"},
    )
    for code, count in counts.items():
        emit(
            "contract_review.findings.issue_total",
            float(count),
            labels={"code": code},
        )
    logger.info(
        "contract_review_findings_validation session_id=%s call_id=%s "
        "issue_count=%s code_counts=%s dimensions=%s",
        session_id,
        call_id,
        len(exc.issues),
        counts,
        [
            {"code": code, "action": action, "field": field, "count": count}
            for (code, action, field), count in sorted(dimensions.items())
        ],
    )
    return error_result(
        call_id,
        f"submit_review_findings：findings 校验未通过（尚未生成交付物）。\n{exc}\n"
        "请按上面的完整问题清单一次性修正整批 findings 后重新提交；"
        "不要改用其它方式生成文件。",
        metadata={
            "error_code": "findings_validation_failed",
            "issue_count": len(exc.issues),
            "issue_codes": counts,
        },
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
                "items": finding_json_schema(),
                "description": (
                    "审查结论数组；直接传 JSON 数组，不要先 json.dumps 成字符串。"
                    "公共必填只有 id/severity/clause/anchor/issue/basis/action/verified；"
                    "其他字段按 action 填写，不适用的字段省略即可，不必传空字符串。"
                    "replace=用非空 recommended_text 替换 original_text；"
                    "delete=删除 original_text，省略 recommended_text；"
                    "insert=在 original_text 之前插入非空 recommended_text，"
                    "两者必填，不支持 after；"
                    "comment=只写非空 comment，"
                    "original_text 和 recommended_text 都必须为空（可省略）。"
                    "verified=false 时必须提供非空 verification_note。"
                    "replace/delete 的 original_text 可省略并默认等于 anchor.quote。"
                    "校验失败会一次列出本批全部问题与修正方向。"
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
        if isinstance(findings, str):
            # 模型常把整个数组再做一次 json.dumps。外层工具参数已经是 JSON，
            # 这里只接受“解析后确实为 finding 对象数组”的字符串，不做猜测修复。
            raw_findings = findings
            try:
                findings = json.loads(raw_findings)
            except json.JSONDecodeError as exc:
                return error_result(
                    call_id,
                    "submit_review_findings：findings 是 JSON 字符串，但不是合法 JSON"
                    f"（行 {exc.lineno}，列 {exc.colno}：{exc.msg}）。"
                    "外层工具参数本身已是 JSON，正确传法是直接传数组："
                    '"findings": [{...}]；不要再次 json.dumps，也不要把未转义的 '
                    '双引号（如中文正文中的 "配合"）放进 JSON 字符串。'
                    "请重新生成完整、合法的参数后一次性提交。",
                )
            if not isinstance(findings, list):
                return error_result(
                    call_id,
                    "submit_review_findings：findings 字符串解析后不是数组；"
                    '请直接传 "findings": [{...}]，不要传对象或再次序列化。',
                )
        if not isinstance(findings, list) or not findings:
            actual = type(findings).__name__
            return error_result(
                call_id,
                "submit_review_findings：findings 必须是非空数组"
                f"（当前类型：{actual}）。正确结构是 "
                '"findings": [{"id": "f001", "action": "comment", ...}]；'
                "不要传 JSON 字符串，也不要把整条 finding 包成字符串。",
            )
        if not isinstance(review, dict):
            return error_result(call_id, "submit_review_findings：review 必须是对象。")
        raw_reviewer = review.get("reviewer")
        author = raw_reviewer.strip() if isinstance(raw_reviewer, str) else ""
        if not author:
            author = "PrismClaw"
        if len(author) > 30:
            return error_result(
                call_id, "submit_review_findings：review.reviewer 最多 30 个字符。"
            )
        # 先完成纯契约编译，再解析附件和创建任何 job 目录。
        try:
            canonical_findings = compile_findings(findings)
        except FindingsValidationError as exc:
            return _findings_validation_result(
                call_id, exc, session_id=context.session_id
            )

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
            "findings": canonical_findings,
            "summary": {"total": len(canonical_findings)},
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
                    author=author,
                )
            )
        except FindingsValidationError as exc:
            _cleanup_failed_job(job_dir, outbox_dir)
            return _findings_validation_result(
                call_id, exc, session_id=context.session_id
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

        delivery_by_id = {
            item["id"]: item.get("delivery_status") for item in report["items"]
        }
        lines = [
            f"已生成审查交付物（{audit_id}）。",
            "",
            "| 编号 | 等级 | 条款 | 落痕 |",
            "|---|---|---|---|",
        ]
        # findings 已经过 deliver 的契约校验，id / severity / clause 必然存在；
        # 这里用索引而不是 .get 兜底，缺字段时宁可报错也不要静默输出空单元格。
        for item in canonical_findings:
            state = (
                "已落痕"
                if delivery_by_id[item["id"]] == "applied"
                else "未落痕（见意见书）"
            )
            clause = item["clause"].replace("|", "｜")
            lines.append(f"| {item['id']} | {item['severity']} | {clause} | {state} |")
        lines.extend(
            [
                "",
                report["delivery_notice"],
                f"共 {report['total']} 项；{delivery_count_summary(report)}，"
                f"跳过 {report['skipped']} 项。",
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
        from prismclaw.engine.foundation.metrics import emit

        emit("contract_review.findings.submit_succeeded", 1.0)
        logger.info(
            "contract_review_findings_succeeded session_id=%s call_id=%s audit_id=%s "
            "total=%s applied_inline=%s applied_comment=%s skipped=%s",
            context.session_id,
            call_id,
            audit_id,
            report["total"],
            report["applied_inline"],
            report["applied_comment"],
            report["skipped"],
        )
        return text_result(
            call_id,
            "\n".join(lines),
            metadata={"audit_id": audit_id},
            runtime_control=RuntimeControlArtifact(evidence_files=evidence_files),
        )
