from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from prismclaw.engine.subagent.core.handoff_validation import validate_handoff_object
from prismclaw.engine.subagent.core.result_acceptance import (
    apply_runtime_handoff_identity,
    validate_artifact_refs,
)
from prismclaw.engine.toolkit.registry.tool_runtime import (
    ToolContext,
    ToolResult,
    error_result,
    text_result,
)
from prismclaw.infra.workspace_paths import ensure_session_layout

_MAX_ATTEMPTS = 2
_MAX_SUMMARY_CHARS = 4000
_MAX_HANDOFF_CHARS = 40_000


def new_submission_state() -> dict[str, Any]:
    """Create the per-child-execution submission ledger."""
    return {
        "attempts": 0,
        "accepted": None,
        "terminal": None,
        "call_ids": [],
        "last_attempt": None,
    }


def _state(context: ToolContext) -> dict[str, Any]:
    if not isinstance(context.handoff_submission_state, dict):
        context.handoff_submission_state = new_submission_state()
    context.handoff_submission_state.setdefault("last_attempt", None)
    return context.handoff_submission_state


def _expert_root(context: ToolContext) -> Path | None:
    scope = context.session_scope
    expert = getattr(scope, "expert", None) if scope is not None else None
    root = getattr(expert, "root_path", None) if expert is not None else None
    if root is None and expert is not None:
        path = getattr(expert, "path", None)
        root = Path(path) if path else None
    return Path(root) if root else None


def _resolve_member_id(context: ToolContext) -> str:
    """Resolve the schema-local member ID from proven runtime identity.

    Runtime manifests are qualified as ``<expert-namespace>-<agent-name>``.
    The lightweight ExpertManifest intentionally ignores ``teamInfo``; the
    loaded ``ExpertPackage.agents`` is therefore the reliable member list.
    """
    scope = context.session_scope
    manifest_name = context.subagent_name or ""
    owner = getattr(scope, "owner", None) if scope is not None else None
    local_name = (
        manifest_name.removeprefix(f"{owner}-")
        if owner and manifest_name.startswith(f"{owner}-")
        else manifest_name
    )
    expert = getattr(scope, "expert", None) if scope is not None else None
    agents = getattr(expert, "agents", None) if expert is not None else None
    member_ids: set[str] = set()
    for agent in agents or []:
        raw_name = str(getattr(agent, "name", "") or "")
        if not raw_name:
            continue
        member_ids.add(
            raw_name.removeprefix(f"{owner}-")
            if owner and raw_name.startswith(f"{owner}-")
            else raw_name
        )
    lead = getattr(scope, "lead_agent", None)
    if lead:
        member_ids.add(str(lead))
    if local_name in member_ids:
        return local_name
    for member_id in sorted(member_ids, key=len, reverse=True):
        if manifest_name.endswith(f"-{member_id}"):
            return member_id
    return local_name


def _apply_proven_identity(
    context: ToolContext,
    handoff: dict[str, Any],
) -> tuple[dict[str, Any], list[str]]:
    scope = context.session_scope
    agent_name = _resolve_member_id(context)
    lead = getattr(scope, "lead_agent", None)
    return apply_runtime_handoff_identity(
        handoff,
        agent_name=agent_name,
        task_goal=context.handoff_task_goal,
        task_id=context.task_runtime_ctx.parallel_task_id or context.task_id,
        parent_agent=lead,
        outcome="success",
        authoritative_sender=True,
    )


def _error(call_id: str, message: str, **metadata: object) -> ToolResult:
    return error_result(call_id, message, metadata={"submission": metadata})


class SubmitHandoffTool:
    """Submit a stage handoff as structured tool arguments, not final prose."""

    name = "submit_handoff"
    description = (
        "提交本阶段结构化 handoff，这是唯一有效的交付方式。必须调用本工具："
        "把 handoff 写进 outbox 的 JSON、Markdown 或最终文本都不算提交，"
        "父级只会看到 not_submitted。"
        "先提交小型 handoff（下一阶段必需的结构、关键缺口和 artifact_refs），"
        "再按剩余预算补写完整矩阵、时间线、来源台账或报告到 outbox；"
        "不要先花完预算写长附件而导致提交失败。"
        "仅当完整大件已真实落盘时才放入 artifact_refs，不得登记不存在的文件。"
        "提交成功后不得再调用工具或重复输出完整 JSON。"
    )
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {
            "summary": {"type": "string", "description": "简短、可直接汇总的阶段摘要"},
            "handoff": {"type": "object", "description": "包 schema 对应的独立 handoff 对象"},
            "artifact_refs": {
                "type": "array",
                "items": {"type": "string"},
                "description": "已真实写入的 outbox/project 文件定位",
            },
            "partial_reason": {"type": "string", "description": "partial/blocked 时的未完成原因"},
        },
        "required": ["summary", "handoff"],
        "additionalProperties": False,
    }
    side_effect = True
    is_concurrency_safe = False
    tool_class = "write"
    effect_class = "local_mutation"
    visibility_scope = "subagent_only"
    read_only_allowed = True

    async def execute(self, args: dict[str, Any], context: ToolContext) -> ToolResult:
        call_id = str(args.get("_call_id") or "")
        state = _state(context)
        if call_id and call_id in state.get("call_ids", []):
            accepted = state.get("accepted")
            if accepted:
                return text_result(
                    call_id,
                    f"handoff already accepted: {accepted['handoff_id']}",
                    metadata={
                        "submission": {
                            "status": "accepted",
                            "handoff_id": accepted["handoff_id"],
                            "attempt": accepted.get("attempt"),
                            "duplicate": True,
                        }
                    },
                )
            if state.get("last_attempt") is not None:
                last_attempt = state["last_attempt"]
                return _error(
                    call_id,
                    str(last_attempt.get("message") or "该提交调用已处理。"),
                    status="duplicate_call",
                    attempt=last_attempt.get("attempt"),
                    terminal=bool(last_attempt.get("terminal")),
                )
            # 没有任何尝试记录：可能是参数预处理/瞬时异常后的同 call 重试，
            # 不把它误判为已经消费。
        if state.get("accepted") is not None:
            return _error(
                call_id,
                "handoff 已提交并接受；不要重复提交或继续调用工具。",
                status="already_accepted",
                handoff_id=state["accepted"].get("handoff_id"),
            )
        if state.get("terminal") == "rejected":
            context.should_break_after_results = True
            return _error(
                call_id,
                "handoff 两次校验均未通过，本次提交已终止；请在最终答复中明确未完成项。",
                status="rejected",
            )

        summary = args.get("summary")
        handoff = args.get("handoff")
        refs = args.get("artifact_refs") or []
        state["candidate"] = {
            "summary": summary if isinstance(summary, str) else "",
            "handoff": handoff if isinstance(handoff, dict) else None,
            "artifact_refs": refs if isinstance(refs, list) else [],
        }
        if not isinstance(summary, str) or not summary.strip():
            return self._reject(call_id, context, state, "summary 必须是非空字符串。")
        if len(summary) > _MAX_SUMMARY_CHARS:
            return self._reject(call_id, context, state, "summary 过长；请压缩为短摘要。")
        partial_reason = args.get("partial_reason")
        if partial_reason is not None and (
            not isinstance(partial_reason, str)
            or len(partial_reason) > _MAX_SUMMARY_CHARS
        ):
            return self._reject(
                call_id,
                context,
                state,
                "partial_reason 必须是不超过 4000 字符的字符串；详细内容写入 artifact。",
            )
        if not isinstance(handoff, dict):
            return self._reject(call_id, context, state, "handoff 必须是 JSON object。")
        if len(json.dumps(handoff, ensure_ascii=False)) > _MAX_HANDOFF_CHARS:
            return self._reject(
                call_id,
                context,
                state,
                "handoff 过大；完整内容写入 outbox，仅保留下一阶段必要字段和 artifact_refs。",
            )
        if not isinstance(refs, list) or not all(isinstance(ref, str) for ref in refs):
            return self._reject(call_id, context, state, "artifact_refs 必须是字符串数组。")

        handoff, runtime_fills = _apply_proven_identity(context, handoff)
        state["candidate"] = {
            "summary": summary,
            "handoff": handoff,
            "artifact_refs": refs,
        }
        handoff_id = str(handoff["handoff_id"])
        validation = validate_handoff_object(handoff, expert_root=_expert_root(context))
        if validation.get("status") != "valid":
            details = "; ".join(
                f"{item.get('path')}: {item.get('message')}"
                for item in validation.get("errors", [])[:3]
                if isinstance(item, dict)
            )
            return self._reject(
                call_id,
                context,
                state,
                f"handoff_validation: {validation.get('status')}。{details}",
                validation=validation,
            )

        artifacts = validate_artifact_refs(
            refs,
            workspace_path=context.workspace_path,
            child_session_id=context.session_id,
        )
        if artifacts.get("status") in {"missing", "unavailable"}:
            missing = ", ".join(artifacts.get("missing", [])[:5])
            reason = (
                f"以下引用不存在：{missing}。"
                if artifacts.get("status") == "missing"
                else "当前无法定位 child session 或工作区，不能核验文件。"
            )
            return self._reject(
                call_id,
                context,
                state,
                f"artifact_validation: {artifacts['status']}。{reason}"
                "请实际写入文件、修正引用，或删除不存在的引用并说明缺失。",
                artifact_validation=artifacts,
            )

        attempt = int(state["attempts"]) + 1
        record = {
            "handoff_id": handoff_id,
            "summary": summary,
            "handoff": handoff,
            "artifact_refs": refs,
            "partial_reason": partial_reason,
            "attempt": attempt,
            "call_id": call_id,
            "submitted_at": datetime.now(UTC).isoformat(),
            "session_id": context.session_id,
            "task_id": context.task_runtime_ctx.parallel_task_id or context.task_id or None,
            "run_id": context.subagent_run_id or context.request_id or None,
            "validation": validation,
            "artifact_validation": artifacts,
            "runtime_fills": sorted(set(runtime_fills)),
        }
        session_root = ensure_session_layout(context.workspace_path, context.session_id)
        handoff_dir = session_root / "handoffs"
        handoff_dir.mkdir(parents=True, exist_ok=True)
        path = handoff_dir / f"{attempt:02d}-{handoff_id}.json"
        path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        record["path"] = str(path)
        state["attempts"] = attempt
        if call_id:
            state["call_ids"] = [*state.get("call_ids", []), call_id]
        state["accepted"] = record
        state["terminal"] = "accepted"
        context.should_break_after_results = True
        return text_result(
            call_id,
            f"handoff accepted: {handoff_id}。不要再调用工具；最终只输出简短阶段结论和缺口。",
            metadata={
                "submission": {
                    "status": "accepted",
                    "handoff_id": handoff_id,
                    "attempt": attempt,
                    "artifact_validation": artifacts.get("status"),
                }
            },
        )

    def _reject(
        self,
        call_id: str,
        context: ToolContext,
        state: dict[str, Any],
        message: str,
        **extra: object,
    ) -> ToolResult:
        attempt = int(state["attempts"]) + 1
        terminal = attempt >= _MAX_ATTEMPTS
        state["attempts"] = attempt
        # 即使校验失败，也保留模型本次声明的 refs/handoff 供结果装配与追溯；
        # 它们不代表 accepted，artifact 是否真实存在仍单独检查。
        candidate = state.get("candidate")
        if not isinstance(candidate, dict):
            candidate = {}
        state["last_attempt"] = {
            "attempt": attempt,
            "call_id": call_id,
            "summary": candidate.get("summary", ""),
            "handoff": candidate.get("handoff"),
            "artifact_refs": candidate.get("artifact_refs", []),
            "message": message,
            "terminal": terminal,
            **extra,
        }
        if call_id:
            state["call_ids"] = [*state.get("call_ids", []), call_id]
        if terminal:
            state["terminal"] = "rejected"
            context.should_break_after_results = True
        guidance = (
            "已达上限，不再接受提交；请在最终答复中明确未完成项。"
            if terminal
            else "请只修正上述问题后重新提交。"
        )
        return _error(
            call_id,
            f"{message}\n提交尝试 {attempt}/{_MAX_ATTEMPTS}。{guidance}",
            status="rejected",
            attempt=attempt,
            terminal=terminal,
            **extra,
        )
