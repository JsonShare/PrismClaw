"""profile 驱动的文档审阅提交入口：授权、编译、生成、唯一发布与回执。"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from prismclaw.engine.toolkit.file.workspace import (
    WorkspaceResolver,
    assert_no_path_symlink,
    attachment_tool_path,
    hash_file_sha256,
)
from prismclaw.engine.toolkit.office.delivery_dirs import prepare_delivery_dirs
from prismclaw.engine.toolkit.office.review_delivery import (
    DeliveryRequest,
    deliver,
    review_artifact_names,
)
from prismclaw.engine.toolkit.registry.tool_runtime import (
    ToolContext,
    error_result,
    text_result,
)
from prismclaw.infra.workspace_paths import session_dir_in
from prismclaw.schema.agent.review_profile import RECEIPT_VERIFIER, SUBMIT_TOOL
from prismclaw.schema.agent.task_types import DeliveryContract
from prismclaw.schema.config.config import WorkspaceConfig
from prismclaw.schema.content.content_types import RuntimeControlArtifact, ToolResult
from prismclaw.schema.shared.exceptions import WorkspaceBoundaryError

from .contract import compile_findings, finding_json_schema
from .errors import FindingsValidationError

logger = logging.getLogger(__name__)

_PUBLISHED_STATE = "published_without_receipt"


class PublishedWithoutReceiptError(RuntimeError):
    def __init__(self, message: str, *, report_path: str) -> None:
        super().__init__(message)
        self.report_path = report_path


def _contract(context: ToolContext) -> DeliveryContract | None:
    state = getattr(context.completion_state, "review_contract", None)
    persisted = context.task_spec.review_contract if context.task_spec is not None else None
    if state is not None and persisted is not None and state != persisted:
        raise RuntimeError("review_engine_binding_immutable")
    return state or persisted


def _active_identities(context: ToolContext) -> frozenset[str]:
    raw = context.invoked_skill_state
    if not isinstance(raw, dict):
        return frozenset()
    invocation = raw.get("active_invocation")
    if not isinstance(invocation, dict) or not invocation.get("is_active"):
        return frozenset()
    raw_identities = invocation.get("identities")
    if not isinstance(raw_identities, list):
        return frozenset()
    from prismclaw.engine.execution.skills.scope_activation import resolved_manifest_qid
    from prismclaw.schema.services.skills import SkillIdentity

    view = context.skill_view()
    identities: set[str] = set()
    for raw_identity in raw_identities:
        if not isinstance(raw_identity, dict):
            continue
        try:
            identity = SkillIdentity.model_validate(raw_identity)
        except ValueError:
            continue
        if identity.expert_name is not None:
            identities.add(identity.qualified_name)
            continue
        manifest = view.surface.by_name.get(identity.name)
        if manifest is not None:
            identities.add(resolved_manifest_qid(manifest))
    return frozenset(identities)


def authorize_submit(context: ToolContext, contract: DeliveryContract) -> str:
    """当前 root 会话 + task 绑定 + canonical active qid。"""
    if context.subagent_depth or context.parent_session_id:
        return (
            "submit_document_review 仅允许当前 root 主会话执行；"
            "子代理和团队成员请通过 handoff 提交材料。"
        )
    if context.callable_tools is not None and SUBMIT_TOOL not in context.callable_tools:
        return "submit_document_review 未在当前可执行工具集中。"
    if contract.name not in _active_identities(context):
        return (
            f"当前 canonical 技能调用中没有审阅绑定 {contract.name}，禁止借用其他技能的合并授权。"
        )
    return ""


def _resolve_source(
    context: ToolContext,
    *,
    session_root: Path,
    source_ref: str,
) -> tuple[Path | None, Any | None, str, str]:
    refs = tuple(getattr(context, "attachment_refs", ()) or ())
    selected = next((ref for ref in refs if ref.ref_id == source_ref), None)
    if selected is None:
        return None, None, "", f"source_ref {source_ref!r} 不在本轮附件清单中。"
    workspace = Path(context.workspace_path)
    try:
        assert_no_path_symlink(workspace, selected.path)
        candidate = attachment_tool_path(selected, workspace, session_root)
        source = WorkspaceResolver(WorkspaceConfig()).resolve_within(
            workspace, candidate, session_root=session_root
        )
    except WorkspaceBoundaryError as exc:
        return None, None, "", f"submit_document_review：{exc}"
    if not source.is_file():
        return None, None, "", f"source_ref {source_ref!r} 对应的原件不存在或不是文件。"
    manifest = getattr(context.task_spec, "attachment_refs", ()) if context.task_spec else ()
    expected = next((entry.sha256 for entry in manifest if entry.path == selected.path), None)
    if expected is None:
        return None, None, "", "附件缺少任务级 SHA 清单，拒绝提交。"
    actual = hash_file_sha256(source)
    if actual != expected:
        return None, None, "", "attachment_changed：原件自任务创建后已变更，请重新确认并创建任务。"
    return source, selected, actual, ""


def _workspace_relative(path: Path, workspace: Path) -> str | None:
    try:
        return path.resolve().relative_to(workspace.resolve()).as_posix()
    except ValueError:
        return None


def _cleanup_failed_job(job_dir: Path, outbox_dir: Path, filenames: tuple[str, ...]) -> None:
    """只删除本工具确定创建的文件；其他内容保留，非空目录不递归删除。"""
    for name in filenames:
        path = job_dir / name
        if path.is_file() and not path.is_symlink():
            with contextlib.suppress(OSError):
                path.unlink()
    for directory in (outbox_dir, job_dir):
        with contextlib.suppress(OSError):
            directory.rmdir()


def _validation_result(call_id: str, exc: FindingsValidationError, session_id: str) -> ToolResult:
    counts: dict[str, int] = {}
    for issue in exc.issues:
        counts[issue.code] = counts.get(issue.code, 0) + 1
    logger.info(
        "document_review.validation_failed session_id=%s call_id=%s issues=%s counts=%s",
        session_id,
        call_id,
        len(exc.issues),
        counts,
    )
    return error_result(
        call_id,
        f"{SUBMIT_TOOL}：findings 校验未通过（尚未生成交付物）。\n{exc}\n"
        "请按完整问题清单一次性修正整批 findings；不要逐条重试，也不要改用其他方式生成文件。",
        metadata={"error_code": "findings_validation_failed", "issue_codes": counts},
    )


def _publish(
    job_dir: Path,
    outbox_dir: Path,
    filename: str,
    *,
    workspace: Path,
    published: list[str],
) -> Path:
    source = job_dir / filename
    target = outbox_dir / filename
    os.link(source, target)  # 目标已存在时原子失败，绝不覆盖旧稿。
    relative = _workspace_relative(target, workspace)
    if relative:
        published.append(relative)
    return target


def _generate(
    *,
    context: ToolContext,
    contract: DeliveryContract,
    source: Path,
    source_identity: dict[str, str],
    review: dict[str, Any],
    findings: list[dict[str, Any]],
    author: str,
    job_id: str,
    job_dir: Path,
    outbox_dir: Path,
    source_sha256: str,
    published: list[str],
) -> tuple[Path, dict[str, Any]]:
    profile = contract.profile
    workspace = Path(context.workspace_path)
    # 显式 dict[str, Any]：联合推断会把嵌套 dict 收成 Collection，堵死 engine 键的赋值
    payload: dict[str, Any] = {
        "schema_version": "document-review-v1",
        "engine": {"name": contract.name, "profile_version": profile["version"]},
        "source": source_identity,
        "review": review,
        "findings": findings,
        "summary": {"total": len(findings)},
    }
    job_dir.mkdir(parents=False, exist_ok=False)
    outbox_dir.mkdir(parents=False, exist_ok=False)
    payload["engine"]["profile_fingerprint"] = contract.profile_fingerprint
    report = deliver(
        DeliveryRequest(
            source=source,
            findings=payload,
            outbox=job_dir,
            report=job_dir / "apply_report.json",
            source_ref=source_identity["ref"],
            source_path=source_identity["path"],
            author=author,
            presentation=profile,
            report_suffix=contract.report_suffix,
        )
    )
    if hash_file_sha256(source) != source_sha256:
        raise RuntimeError("原件在审阅过程中发生变化")

    report_name = source.stem + contract.report_suffix
    artifact_path: Path | None = None
    if "artifact_name" in report:
        artifact_name = report["artifact_name"]
        if not isinstance(artifact_name, str) or Path(artifact_name).name != artifact_name:
            raise RuntimeError("apply report 的 artifact_name 不安全")
        artifact_path = job_dir / artifact_name
        if not artifact_path.is_file():
            raise RuntimeError("apply report 声明的落痕产物不存在")
        _publish(
            job_dir,
            outbox_dir,
            artifact_path.name,
            workspace=workspace,
            published=published,
        )
    # 报告最后发布；看到报告即表示其关联落痕产物已完成发布。
    report_path = _publish(
        job_dir,
        outbox_dir,
        report_name,
        workspace=workspace,
        published=published,
    )

    final_report_hash = hash_file_sha256(report_path)
    if final_report_hash != report["report_sha256"]:
        raise PublishedWithoutReceiptError(
            "报告发布后 SHA 回读不一致",
            report_path=_workspace_relative(report_path, Path(context.workspace_path)) or "",
        )
    apply_report_path = job_dir / "apply_report.json"
    if json.loads(apply_report_path.read_text(encoding="utf-8")) != report:
        raise PublishedWithoutReceiptError(
            "发布后的 apply report 与本次生成结果不一致",
            report_path=_workspace_relative(report_path, workspace) or "",
        )
    receipt = {
        "verifier": RECEIPT_VERIFIER,
        "status": "passed",
        "job_id": job_id,
        "report_path": _workspace_relative(report_path, workspace),
        "report_sha256": final_report_hash,
        "apply_report_sha256": hash_file_sha256(apply_report_path),
        "source": {"path": source_identity["path"], "sha256": source_sha256},
        "profile_fingerprint": contract.profile_fingerprint,
    }
    (job_dir / "receipt.json").write_text(
        json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return report_path, {**report, "receipt": receipt, "published": list(published)}


class SubmitDocumentReviewTool:
    name = SUBMIT_TOOL
    description = (
        "提交当前专家的结构化审阅 findings，并由系统生成通用 Office 落痕与审阅报告。"
        "这是审阅交付物的唯一提交入口；source_ref 必须来自本轮附件清单。"
        "不要自行写 outbox、不要声明 present_files、不要重复提交同一 job。"
    )
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {
            "source_ref": {"type": "string", "minLength": 1},
            "findings": {"type": "array", "minItems": 1, "items": {}},
            "review": {
                "type": "object",
                "properties": {
                    "reviewer": {"type": "string", "maxLength": 30},
                    "stance": {"type": "string", "maxLength": 40},
                    "strictness": {"type": "string", "maxLength": 40},
                    "document_type": {"type": "string", "maxLength": 80},
                },
                "additionalProperties": False,
            },
        },
        "required": ["source_ref", "findings", "review"],
        "additionalProperties": False,
    }
    side_effect = True
    tool_class = "write"
    effect_class = "local_mutation"
    approval_eligible = False
    is_concurrency_safe = False
    skill_gated = True
    visibility_scope = "main_only"

    def schema_for(self, contract: DeliveryContract | None) -> dict[str, Any]:
        if contract is None:
            items: dict[str, Any] = {"type": "object"}
        else:
            items = finding_json_schema(contract.profile)
        # json 往返结果显式标注为 dict[str, Any]，与 self.parameters 的形状一致
        parameters: dict[str, Any] = json.loads(json.dumps(self.parameters))
        parameters["properties"]["findings"]["items"] = items
        if contract is not None:
            hints = contract.profile.get("hints", {})
            parameters["properties"]["findings"]["description"] = hints.get("findings", "")
            parameters["properties"]["review"]["description"] = hints.get("review", "")
        return parameters

    async def execute(self, args: dict[str, Any], context: ToolContext) -> ToolResult:
        call_id = str(args.get("_call_id", ""))
        try:
            contract = _contract(context)
        except RuntimeError as exc:
            return error_result(call_id, str(exc))
        if contract is None:
            return error_result(
                call_id, "当前 task 未绑定文档审阅技能，不能调用 submit_document_review。"
            )
        denied = authorize_submit(context, contract)
        if denied:
            return error_result(call_id, denied)
        unknown = sorted(set(args) - set(self.parameters["properties"]) - {"_call_id"})
        if unknown:
            return error_result(call_id, f"不支持的参数: {', '.join(unknown)}")
        source_ref = args.get("source_ref")
        review = args.get("review")
        raw_findings = args.get("findings")
        if not isinstance(source_ref, str) or not source_ref.strip():
            return error_result(call_id, "source_ref 必须是非空字符串。")
        if not isinstance(review, dict):
            return error_result(call_id, "review 必须是对象。")
        review_limits = {
            "reviewer": 30,
            "stance": 40,
            "strictness": 40,
            "document_type": 80,
        }
        unknown_review = sorted(set(review) - set(review_limits))
        if unknown_review:
            return error_result(call_id, f"review 含不支持的参数: {', '.join(unknown_review)}")
        for key, limit in review_limits.items():
            if key not in review:
                continue
            value = review[key]
            if not isinstance(value, str) or len(value) > limit:
                return error_result(call_id, f"review.{key} 必须是长度不超过 {limit} 的字符串。")
        reviewer = review.get("reviewer")
        author = reviewer.strip() if isinstance(reviewer, str) and reviewer.strip() else "PrismClaw"
        try:
            findings = compile_findings(raw_findings, contract.profile)
        except FindingsValidationError as exc:
            return _validation_result(call_id, exc, context.session_id)
        if not findings:
            return error_result(call_id, "findings 必须是非空数组；没有审查意见时不要生成空报告。")
        if not context.session_id or not context.workspace_path:
            return error_result(call_id, "缺少会话或工作区上下文。")

        workspace = Path(context.workspace_path)
        session_root = session_dir_in(workspace, context.session_id)
        source, selected, source_sha, resolve_error = _resolve_source(
            context, session_root=session_root, source_ref=source_ref.strip()
        )
        if source is None or selected is None:
            return error_result(call_id, resolve_error)
        source_path = _workspace_relative(source, workspace)
        if source_path is None:
            return error_result(call_id, "原件不在当前工作区内，拒绝归档。")
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f")
        job_id = f"review_{stamp}_{os.getpid()}"
        try:
            job_dir, outbox_dir = prepare_delivery_dirs(
                workspace, session_root, job_id, tool_name=SUBMIT_TOOL
            )
        except WorkspaceBoundaryError as exc:
            return error_result(call_id, str(exc))
        source_identity = {
            "ref": selected.ref_id,
            "path": source_path,
            "name": source.name,
        }
        published: list[str] = []
        generated_names = (
            "findings.json",
            "apply_report.json",
            "receipt.json",
            f"{source.stem}{contract.report_suffix}",
            *review_artifact_names(source.stem),
        )
        try:
            report, delivery = await asyncio.to_thread(
                _generate,
                context=context,
                contract=contract,
                source=source,
                source_identity=source_identity,
                review=review,
                findings=findings,
                author=author,
                job_id=job_id,
                job_dir=job_dir,
                outbox_dir=outbox_dir,
                source_sha256=source_sha,
                published=published,
            )
        except PublishedWithoutReceiptError as exc:
            relative = exc.report_path
            return error_result(
                call_id,
                "文件已发布，但审阅回执不完整；不要重复提交或覆盖正式产物，"
                f"请人工核对完成状态。path={relative}",
                metadata={"error_code": _PUBLISHED_STATE},
                runtime_control=RuntimeControlArtifact(
                    evidence_files=(relative,) if relative else (),
                    review_contract=contract,
                ),
            )
        except FindingsValidationError as exc:
            _cleanup_failed_job(job_dir, outbox_dir, generated_names)
            return _validation_result(call_id, exc, context.session_id)
        except Exception as exc:
            if published:
                relative = next(
                    (path for path in reversed(published) if path.endswith(".md")), published[-1]
                )
                return error_result(
                    call_id,
                    "审阅文件已开始发布，但回执登记未完成；不要重复提交或覆盖正式产物，"
                    f"请人工核对完成状态。path={relative}",
                    metadata={"error_code": _PUBLISHED_STATE},
                    runtime_control=RuntimeControlArtifact(
                        evidence_files=tuple(path for path in published if path),
                        review_contract=contract,
                    ),
                )
            _cleanup_failed_job(job_dir, outbox_dir, generated_names)
            logger.exception("document_review.delivery_failed job=%s", job_id)
            return error_result(
                call_id,
                f"submit_document_review：交付物生成失败（{type(exc).__name__}）：{exc}。"
                "请按提示核对原件与 findings 后重新提交；不要改用其他方式生成 outbox 文件。",
            )

        receipt = delivery["receipt"]
        lines = [
            f"已生成审阅交付物（{job_id}）。",
            "",
            f"共 {delivery['total']} 项；"
            f"行内修订 {delivery['applied_inline']} 项，"
            f"批注 {delivery['applied_comment']} 项，跳过 {delivery['skipped']} 项。",
            delivery["delivery_notice"],
            "交付文件：",
            *[f"- {path}" for path in delivery["published"]],
            "",
            "只需把以上事实与文件作为交付结果，不要复述长篇分析或编造下载链接。",
        ]
        evidence_files = tuple(path for path in delivery["published"] if path)
        return text_result(
            call_id,
            "\n".join(lines),
            metadata={
                "audit_id": job_id,
                "content_sha256": receipt["report_sha256"],
                "delivery_verification": {
                    **receipt,
                    "report_path": receipt["report_path"],
                },
            },
            runtime_control=RuntimeControlArtifact(
                evidence_files=evidence_files,
                review_contract=contract,
            ),
        )


__all__ = ["SubmitDocumentReviewTool", "authorize_submit"]
