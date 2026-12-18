"""``sub_agent`` tool: the parent-agent-side gate that spawns sub-agents.

Why ``tool_class = "write"``:
The parent's classifier cannot reliably know what the sub-agent will do, so we
pessimistically classify the spawn itself as write-class.

Why ``read_only_allowed = True``:
Spawning a sub-agent is not itself a write. The spawned sub-agent inherits the
parent's permission traits and is governed by the same reducers, including
``ServerReadOnlyReducer`` for MCP servers configured as read-only.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from prismclaw.engine.execution.capabilities.catalog import RuntimeCatalog
from prismclaw.engine.experts.manifest.manifest import (
    expert_kind,
    read_package_manifest,
)
from prismclaw.engine.security.gate.types import (
    ParallelTaskExtras,
    TaskRuntimeContext,
)
from prismclaw.engine.subagent.core.contract import (
    build_context_snapshot,
    context_snapshot_json_schema,
)
from prismclaw.engine.subagent.core.executor import SubAgentExecutor
from prismclaw.engine.subagent.definition.manifest import AgentManifest
from prismclaw.engine.subagent.definition.registry import SubAgentRegistry, _closest_match
from prismclaw.engine.subagent.runtime.collaboration import (
    SubagentCollaborationService,
    SubagentRunLaunch,
    SubagentSpawnOutcome,
)
from prismclaw.engine.subagent.runtime.records import AgentLifecycle
from prismclaw.engine.subagent.team_guard import (
    TeamDispatchEntry,
    TeamGuardError,
    guard_dispatch,
)
from prismclaw.engine.subagent.team_registry import TeamErrorCode, get_team_registry
from prismclaw.engine.toolkit.registry.discovery import resolve_package_lead_entry
from prismclaw.engine.toolkit.registry.tool_runtime import ToolContext, error_result
from prismclaw.schema.config.config import SubAgentConfig
from prismclaw.schema.content.content_types import (
    RuntimeControlArtifact,
    SubagentResultItem,
    TextBlock,
    ToolResult,
)
from prismclaw.schema.content.subagent import EvidenceRef, SubagentContextSnapshot

logger = logging.getLogger(__name__)

_AUDIT_LOGGER_NAME = "prismclaw.audit.subagent"
_PURPOSE_PATTERN = re.compile(r"^[A-Za-z0-9_.:-]{1,80}$")


@dataclass(frozen=True, slots=True)
class _DirectAgentEntry:
    """单 agent 直配时的等价条目，满足 ``TeamDispatchEntry``。

    这类条目来自 manifest 而非专家包 catalog，因此 ``trusted_internal=True``
    让 team guard 跳过「必须是当前专家包成员」的校验（guard 用 getattr 读取）。
    """

    name: str
    manifest: Any
    expert_name: str | None = None
    trusted_internal: bool = True


def _expert_kind(entry: Any) -> Literal["expert", "team"]:
    """从条目自带的包根判定包级 kind；团队注册与派发共用这一份口径。"""
    root = getattr(entry, "expert_root", None)
    return expert_kind(read_package_manifest(root) if root is not None else None)


def _stable_spawn_key(
    *,
    root_run_id: str,
    agent_name: str,
    purpose: str,
    task: str,
    context_snapshot: SubagentContextSnapshot,
    overrides: dict[str, Any],
) -> str:
    """Return the caller-independent identity of one logical spawn step."""
    input_payload = {
        "task": task,
        "context_snapshot": context_snapshot.model_dump(mode="json", exclude_none=True),
        "overrides": overrides,
    }
    input_hash = hashlib.sha256(
        json.dumps(
            input_payload,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            default=str,
        ).encode("utf-8")
    ).hexdigest()
    root = root_run_id.strip() or "unscoped-run"
    return f"{root}:{agent_name}:{purpose}:{input_hash}"


def _normalize_agents_config(raw: object) -> object:
    """兼容模型把 agents 数组再次 JSON 编码成字符串的常见偏差。

    只接受完整、合法的 JSON；解析结果仍会经过原有 list/object、成员归属
    和任务字段校验。损坏 JSON、YAML 或普通文本保持原值并由调用方拒绝。
    """
    if not isinstance(raw, str):
        return raw
    try:
        parsed = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return raw
    # 已观察到模型把参数写成 ``[{"agents": [...]})``；只在唯一键确实是
    # agents 且值为列表时解包。其它对象仍按原校验拒绝，不猜测语义。
    if (
        isinstance(parsed, list)
        and len(parsed) == 1
        and isinstance(parsed[0], dict)
        and set(parsed[0]) == {"agents"}
        and isinstance(parsed[0]["agents"], list)
    ):
        return parsed[0]["agents"]
    return parsed


# Agent item schema（静态：不再动态注入 agent_name enum）。
# 专家包由 `search_experts` 列出；`agent_name` 填专家包名时按包动态构建执行体。
# 未知名由 execute 的校验给出最近邻提示。
# Each item supports optional model override for multi-LLM parallel scenarios.
_AGENT_ITEM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "agent_name": {
            "type": "string",
            "description": (
                "子代理角色名：核心子代理名（见 `<subagents>`）、专家包名"
                "（见 `search_experts` 目录；填包名时系统按该专家包动态构建执行体，"
                "不改变当前会话专家状态），或当前专家团队成员 id；"
                "须逐字一致（区分大小写）。"
            ),
        },
        "task": {
            "type": "string",
            "description": "给该子代理的独立自洽任务描述。",
        },
        "lifecycle": {
            "type": "string",
            "enum": ["one_shot", "persistent"],
            "description": (
                "'one_shot' 完成后关闭（默认）；'persistent' 保留身份与子会话，"
                "可用 subagent_control 继续发送消息。"
            ),
        },
        "purpose": {
            "type": "string",
            "maxLength": 80,
            "pattern": "^[A-Za-z0-9_.:-]+$",
            "description": (
                "可选派发目的，默认 general；与 task、上下文、模型共同决定幂等键。"
                "完整团队报告的每个阶段使用稳定 output_id（如 evidence_matrix/report），"
                "独立复核使用 independent_review 或专用复核 purpose；不同目的不得复用。"
            ),
        },
        "model": {
            "type": "string",
            "description": (
                "可选：覆盖该子代理使用的模型；省略则用代理清单默认模型，"
                "并行时可分别为各子代理指定不同模型。"
            ),
        },
        "context_snapshot": {
            "description": (
                "可选的结构化移交状态。若省略，PrismClaw 会根据当前任务自动组装上下文。"
            ),
            **context_snapshot_json_schema(),
        },
    },
    "required": ["agent_name", "task"],
    "additionalProperties": False,
}

_PARAMETERS_TEMPLATE: dict[str, Any] = {
    "type": "object",
    "properties": {
        "agents": {
            "type": "array",
            "items": _AGENT_ITEM_SCHEMA,
            "minItems": 1,
            "maxItems": 8,
            "description": (
                "要派生的子代理原生 JSON 数组（1–8 个，每个执行一项独立任务）。"
                "直接传数组，不要再把整个数组序列化成字符串；task 中的引号和"
                "换行必须按 JSON 规则转义，不要在 agents 内再嵌套一层 agents。"
            ),
        },
        "execution_mode": {
            "type": "string",
            "enum": ["sync", "parallel"],
            "description": (
                "'sync' 顺序执行并逐个等待；'parallel' 并发执行并等待全部（默认）。"
                "仅在 dispatch_mode='now' 时生效。"
            ),
        },
        "dispatch_mode": {
            "type": "string",
            "enum": ["now", "background"],
            "description": (
                "'now' 立即执行并等待全部结果（默认）；"
                "'background' 立即返回 task_id，子代理在后台继续。"
            ),
        },
    },
    "required": ["agents"],
    "additionalProperties": False,
}


def _first_text_block_text(result: ToolResult | None) -> str:
    if result is None:
        return ""
    for block in result.content:
        text = getattr(block, "text", None)
        if isinstance(text, str) and text:
            return text
    return ""


def _handoff_validation_note(validation: dict[str, Any] | None) -> str:
    if not validation or validation.get("status") in (None, "not_configured"):
        return ""
    status = str(validation.get("status"))
    if status in ("valid", "not_provided"):
        return f"handoff_validation: {status}"
    # 先落局部变量：mypy 不会把 validation.get("errors") 的两次调用当成同一个值。
    raw_errors = validation.get("errors")
    errors: list[Any] = raw_errors if isinstance(raw_errors, list) else []
    details = "; ".join(
        f"{error.get('path')}: {error.get('message')}"
        for error in errors[:3]
        if isinstance(error, dict)
    )
    count = validation.get("error_count", len(errors))
    return (
        f"handoff_validation: {status}（{count} 项）。首要问题：{details}。"
        "不得把未通过的 handoff 称为完整阶段交接；按缺失字段做最小补正或标记 partial。"
    )


def _submission_note(item: SubagentResultItem) -> str:
    status = item.submission_status
    handoff = f" handoff_id={item.handoff_id}" if item.handoff_id else ""
    if status == "accepted":
        return f"submission_status: accepted{handoff}。"
    if status == "legacy_parsed":
        return (
            "submission_status: legacy_parsed；这是从旧最终文本解析的 handoff，"
            "不是 submit_handoff 的 accepted 提交，不得视为已验收交接。"
        )
    if status == "not_submitted":
        return (
            "submission_status: not_submitted；成员未完成受控 handoff 提交。"
            "以下内容只能作为未验收的部分材料，不能计为完整阶段交付。"
        )
    if status == "rejected":
        return (
            "submission_status: rejected；两次提交均未通过，以下内容不是 accepted handoff。"
            "请按缺失项决定最小补派、补件或如实标记 partial。"
        )
    return ""


def _partial_reason_note(item: SubagentResultItem) -> str:
    reason = item.envelope.partial_reason if item.envelope is not None else None
    if not reason:
        return ""
    return f"partial_reason: {reason[:1200]}"


def _artifact_validation_note(validation: dict[str, Any] | None) -> str:
    if not validation:
        return ""
    status = validation.get("status")
    if status in (None, "no_file_refs"):
        # 窄问答可以没有文件产物；该状态保留在 metadata，不每次打扰主理人。
        return ""
    if status == "valid":
        return f"artifact_validation: valid（{len(validation.get('checked') or [])} 个文件存在）"
    raw_missing = validation.get("missing")
    missing: list[Any] = raw_missing if isinstance(raw_missing, list) else []
    if status == "missing":
        return (
            "artifact_validation: missing；以下被引用的本地产物不存在："
            f"{', '.join(str(ref) for ref in missing[:5])}。"
            "不得声称已写入或已交付这些文件；如确有内容，应改为内联关键结论并标记产物缺失。"
        )
    return f"artifact_validation: {status}（无法完成产物存在性核验）"


def _build_delivery_facts(
    items: list[SubagentResultItem],
    *,
    raw_results: list[dict[str, Any]],
) -> dict[str, Any]:
    """Extract small factual delivery signals from real member results."""
    members: list[dict[str, Any]] = []
    artifacts: list[dict[str, Any]] = []
    questions: list[Any] = []
    partial_reasons: list[str] = []
    for item, raw in zip(items, raw_results, strict=True):
        handoff = item.envelope.handoff if item.envelope is not None else None
        handoff = handoff if isinstance(handoff, dict) else {}
        status = str(handoff.get("status") or "")
        raw_tool_result = raw.get("tool_result")
        artifact = (
            raw_tool_result.subagent_envelope if isinstance(raw_tool_result, ToolResult) else None
        )
        member_questions: list[Any] = []
        if item.envelope is not None and isinstance(item.envelope.open_questions, list):
            member_questions.extend(item.envelope.open_questions[:10])
        for key in ("missing_facts_or_files", "next_stage_questions", "open_questions"):
            value = handoff.get(key)
            if isinstance(value, list):
                member_questions.extend(value[:10])
        affected_outputs = sorted(
            {
                str(output)
                for gap in handoff.get("missing_facts_or_files") or []
                if isinstance(gap, dict) and gap.get("blocking") is True
                for output in gap.get("affected_outputs") or []
                if isinstance(output, str) and output
            }
        )
        member = {
            "task_id": raw.get("task_id") or getattr(artifact, "task_id", None),
            "run_id": item.run_id,
            "retry_of_run_id": item.resumed_from_run_id,
            "child_session_id": item.child_session_id,
            "lifecycle": item.lifecycle,
            "agent_name": item.name,
            "purpose": raw.get("purpose") or "general",
            "agent_id": item.agent_id,
            "execution_status": item.status,
            "submission_status": item.submission_status,
            "handoff_id": item.handoff_id,
            "submitted_at": item.submitted_at,
            "handoff_status": status or None,
            "affected_outputs": affected_outputs,
            "stage": handoff.get("stage"),
            "to_agent": handoff.get("to_agent"),
            "artifact_status": (item.artifact_validation or {}).get("status"),
            "missing_artifacts": (item.artifact_validation or {}).get("missing") or [],
            "partial_reason": (
                item.envelope.partial_reason[:1000]
                if item.envelope is not None and item.envelope.partial_reason
                else None
            ),
            "open_questions": member_questions[:10],
            "source_count": len(item.source_evidence),
        }
        members.append({key: value for key, value in member.items() if value not in (None, [], "")})
        if item.envelope is not None and item.envelope.partial_reason:
            partial_reasons.append(item.envelope.partial_reason[:1000])
        questions.extend(member_questions[:10])
        for checked in (item.artifact_validation or {}).get("checked") or []:
            if isinstance(checked, dict) and checked.get("exists") is True:
                artifacts.append(
                    {
                        "path": checked.get("path"),
                        "ref": checked.get("ref"),
                        "member_run_id": item.run_id,
                        "handoff_id": item.handoff_id,
                        "verified": True,
                    }
                )
    return {
        "members": members,
        "artifacts": artifacts[:50],
        "open_questions": questions[:30],
        "partial_reasons": partial_reasons[:20],
    }


def _delivery_facts_note(facts: dict[str, Any]) -> str:
    members = facts.get("members") if isinstance(facts.get("members"), list) else []
    if not members:
        return ""
    accepted = sum(
        member.get("submission_status") == "accepted"
        for member in members
        if isinstance(member, dict)
    )
    rejected = sum(
        member.get("submission_status") == "rejected"
        for member in members
        if isinstance(member, dict)
    )
    missing = [
        str(ref)
        for member in members
        if isinstance(member, dict)
        for ref in (member.get("missing_artifacts") or [])
    ]
    source_count = sum(
        int(member.get("source_count") or 0) for member in members if isinstance(member, dict)
    )
    line = (
        "delivery_ledger: "
        f"executed={len(members)}, accepted={accepted}, rejected={rejected}, "
        f"source_retrievals={source_count}"
    )
    if missing:
        line += f", missing_artifacts={missing[:5]}"
    from prismclaw.engine.execution.control.member_facts import aggregate_wait_state

    wait_state = aggregate_wait_state(members)
    if wait_state:
        line += f", status={wait_state}"
    return line + "。未列出的成员不属于本轮已执行范围，不得按全员名单推断缺员。"


def _child_artifact_location_note(item: SubagentResultItem) -> str:
    """Locator for the multi-agent plain-text rendering path."""
    child_session_id = (item.child_session_id or "").strip()
    if not child_session_id:
        return ""
    from prismclaw.engine.execution.output.tool_result_rendering import (
        _child_artifact_locator,
    )

    return _child_artifact_locator(child_session_id)


_AGGREGATE_INLINE_CHARS = 8500
_AGGREGATE_GUIDANCE = (
    "[aggregate_budget] 本次多成员结果超过整次调用预算，已裁剪长 summary/handoff/"
    "findings/证据描述；完整 handoff 在 metadata.results 和持久化结果，成员详细产物在各自 "
    "outbox；不要读主会话 tr_call 归档，除非缺必要字段。"
)
_AGGREGATE_HANDOFF_SIGNAL_KEYS = frozenset(
    {
        "not_executed",
        "feasibility_conclusion",
        "retrieval_status",
        "evidence_gaps",
        "conflicts",
        "limitations_and_conflicts",
        "open_items",
        "open_questions",
        "missing_facts_or_files",
        "next_stage_questions",
        "unverified_items",
        "issues",
        "risks",
        "failures",
        "errors",
        "blocked_items",
    }
)
_AGGREGATE_SIGNAL_MARKERS = (
    "blocked",
    "failure",
    "failed",
    "error",
    "missing",
    "gap",
    "open_question",
    "unresolved",
    "unverified",
    "conflict",
    "not_executed",
    "未决",
    "未解决",
    "失败",
    "错误",
    "超时",
    "缺失",
    "未获取",
    "未能",
    "不可获得",
    "待确认",
    "阻断",
    "阻塞",
    "无法",
)


def _clip_aggregate_text(value: object, limit: int) -> str:
    """Compress one entry without discarding its ending/ID locator."""
    text = " ".join(str(value).split())
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    if limit <= 3:
        return text[:limit]
    tail = min(80, max(6, limit // 3))
    head = max(0, limit - tail - 3)
    if head < 6:
        return text[:limit]
    return f"{text[:head]}...{text[-tail:]}"


def _aggregate_id_key(key: object) -> bool:
    normalized = str(key).strip().lower().replace("-", "_")
    return normalized in {"id", "ids"} or normalized.endswith(("_id", "_ids"))


def _compact_handoff_value(value: object) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def _collect_handoff_ids(value: object, *, found: list[str]) -> None:
    if isinstance(value, dict):
        for child_key, child_value in value.items():
            child_name = str(child_key)
            if _aggregate_id_key(child_name):
                if isinstance(child_value, list):
                    found.extend(f"{child_name}={item}" for item in child_value)
                elif child_value is not None and not isinstance(child_value, (dict, list)):
                    found.append(f"{child_name}={child_value}")
            if isinstance(child_value, (dict, list)):
                _collect_handoff_ids(child_value, found=found)
    elif isinstance(value, list):
        for child in value:
            _collect_handoff_ids(child, found=found)


def _handoff_signal_values(handoff: dict[str, Any]) -> list[str]:
    values: list[str] = []
    ordered_keys = (
        *(key for key in _AGGREGATE_HANDOFF_SIGNAL_KEYS if key in handoff),
        *(
            str(key)
            for key in handoff
            if str(key) not in _AGGREGATE_HANDOFF_SIGNAL_KEYS
            and any(marker in str(key).lower() for marker in _AGGREGATE_SIGNAL_MARKERS)
        ),
    )
    for key in dict.fromkeys(ordered_keys):
        value = handoff.get(key)
        if value in (None, "", [], {}):
            continue
        if isinstance(value, list):
            values.extend(f"{key}: {_compact_handoff_value(item)}" for item in value)
        elif isinstance(value, dict):
            values.extend(
                f"{key}.{child_key}: {_compact_handoff_value(child_value)}"
                for child_key, child_value in value.items()
                if child_value not in (None, "", [], {})
            )
        else:
            values.append(f"{key}: {_compact_handoff_value(value)}")
    return values


def _aggregate_evidence_text(evidence: EvidenceRef) -> str:
    from prismclaw.schema.shared.model_path import to_model_path

    path = to_model_path(evidence.source_path)
    text = f"[{evidence.confidence}] {evidence.source_type}: {path}"
    if evidence.source_location:
        text += f" ({evidence.source_location})"
    extensions = [
        f"{key}={value}"
        for key, value in evidence.domain_extensions.items()
        if not _aggregate_id_key(key)
    ]
    if extensions:
        text += " " + " ".join(f"[{item}]" for item in extensions)
    return text


def _aggregate_evidence_ids(item: SubagentResultItem) -> list[str]:
    if item.envelope is None:
        return []
    ids: list[str] = []
    for evidence in item.envelope.evidence:
        for key, value in evidence.domain_extensions.items():
            if _aggregate_id_key(key):
                ids.append(f"{key}={value}")
    if item.envelope.handoff is not None:
        _collect_handoff_ids(item.envelope.handoff, found=ids)
    return list(dict.fromkeys(ids))


def _compact_child_artifact_note(item: SubagentResultItem) -> str:
    child_session_id = (item.child_session_id or "").strip()
    if not child_session_id:
        return ""
    from prismclaw.infra.workspace_paths import session_dir_name

    return (
        "[child_artifact_locator] "
        f"child_session_id={child_session_id}; "
        f"outbox=sessions/{session_dir_name(child_session_id)}/outbox/<相对文件名>"
    )


def _is_aggregate_signal(value: str | dict[str, Any]) -> bool:
    # findings 允许是对象（见 SubagentResultEnvelope.findings 的注释：模型常把
    # findings 写成带 id/severity 的对象，核心原样保留）。原先只收 str 并直接
    # value.lower()，遇到对象会 AttributeError，等于「模型按对象写就崩」。
    text = value if isinstance(value, str) else _compact_handoff_value(value)
    lowered = text.lower()
    return any(marker in lowered for marker in _AGGREGATE_SIGNAL_MARKERS)


def _append_aggregate_section(
    parts: list[str],
    label: str,
    values: Sequence[str | dict[str, Any]],
    *,
    entry_chars: int,
    preserve_all: bool = False,
) -> None:
    if not values:
        return
    # 元素可能是对象：str() 对字符串是恒等，对对象给出稳定文本化，join 才不会炸。
    clipped = [
        str(value) if preserve_all else _clip_aggregate_text(value, entry_chars) for value in values
    ]
    rendered = " | ".join(clipped)
    parts.append(f"{label}[{len(values)}]: {rendered}")


def _render_compact_aggregate_item(
    item: SubagentResultItem,
    raw: dict[str, Any],
    *,
    entry_chars: int,
    include_optional: bool,
    collapse_ordinary: bool,
) -> str:
    parts = [f"--- {item.name} [{item.status}] ---"]
    locator = _compact_child_artifact_note(item)
    if locator:
        parts.append(locator)
    envelope = item.envelope
    if envelope is None:
        raw_text = _first_text_block_text(raw.get("tool_result"))
        values = [value for value in (item.error, raw_text) if value]
        _append_aggregate_section(
            parts,
            "error_or_raw",
            values or ["无结果"],
            entry_chars=min(600, max(36, entry_chars * 3)),
        )
        return "\n".join(parts)

    priority_chars = min(600, max(36, entry_chars * 3))
    summary_chars = min(1000, max(48, entry_chars * 4))
    _append_aggregate_section(
        parts,
        "summary",
        [envelope.summary.strip() or "(empty)"],
        entry_chars=summary_chars,
    )
    if envelope.handoff is not None:
        status = envelope.handoff.get("status") or envelope.handoff.get("stage") or "folded"
        parts.append(
            "handoff_summary: [整次聚合已折叠; "
            f"status={_clip_aggregate_text(_compact_handoff_value(status), 80)}; "
            "完整 handoff 在 metadata.results/持久化结果，详细产物在成员 outbox]"
        )
        _append_aggregate_section(
            parts,
            "handoff_signals",
            _handoff_signal_values(envelope.handoff),
            entry_chars=entry_chars,
        )

    if collapse_ordinary:
        signal_findings = [value for value in envelope.findings if _is_aggregate_signal(value)]
        ordinary_count = len(envelope.findings) - len(signal_findings)
        parts.append(f"findings_total: {len(envelope.findings)}")
        if ordinary_count:
            parts.append(
                f"ordinary_findings_folded: {ordinary_count} 条非失败/未决信号；"
                "按类别折叠而非截取前 N 条，完整内容见 metadata.results。"
            )
        _append_aggregate_section(
            parts, "signal_findings", signal_findings, entry_chars=priority_chars
        )
    else:
        _append_aggregate_section(parts, "findings", envelope.findings, entry_chars=entry_chars)
    # 显式标注 + 不复用 values（上面同一函数里它已被定成 list[str]）：
    # open_questions 的元素可能是对象，artifact_refs 一定是字符串。
    ordered_sections: list[tuple[str, Sequence[str | dict[str, Any]]]] = [
        ("open_questions", envelope.open_questions),
        ("artifact_refs", envelope.artifact_refs),
    ]
    for label, section_values in ordered_sections:
        _append_aggregate_section(parts, label, section_values, entry_chars=priority_chars)

    if collapse_ordinary:
        if envelope.evidence:
            parts.append(
                f"evidence_total: {len(envelope.evidence)}；描述折叠，"
                "证据 ID 保留于下一行，完整描述见 metadata.results。"
            )
    else:
        evidence = [_aggregate_evidence_text(ev) for ev in envelope.evidence]
        _append_aggregate_section(parts, "evidence", evidence, entry_chars=entry_chars)
    _append_aggregate_section(
        parts,
        "evidence_and_handoff_ids",
        _aggregate_evidence_ids(item),
        entry_chars=entry_chars,
        preserve_all=True,
    )

    if include_optional:
        _append_aggregate_section(parts, "decisions", envelope.decisions, entry_chars=entry_chars)
        _append_aggregate_section(
            parts,
            "recommended_next_actions",
            envelope.recommended_next_actions,
            entry_chars=entry_chars,
        )
        if envelope.confidence_assessment:
            _append_aggregate_section(
                parts,
                "confidence",
                [envelope.confidence_assessment],
                entry_chars=entry_chars,
            )
    return "\n".join(parts)


def _render_compact_aggregate(
    items: list[SubagentResultItem],
    results: list[dict[str, Any]],
    *,
    success_count: int,
    entry_chars: int,
    include_optional: bool,
    collapse_ordinary: bool = False,
) -> str:
    error_count = len(items) - success_count
    parts = [
        f"[{len(items)} sub-agent results: {success_count} succeeded, {error_count} failed]",
        _AGGREGATE_GUIDANCE,
    ]
    if not include_optional:
        parts.append(
            "optional_sections_omitted: decisions/recommended_next_actions/confidence; "
            "完整内容见 metadata.results 和持久化会话。"
        )
    for item, raw in zip(items, results, strict=True):
        parts.append(
            _render_compact_aggregate_item(
                item,
                raw,
                entry_chars=entry_chars,
                include_optional=include_optional,
                collapse_ordinary=collapse_ordinary,
            )
        )
    return "\n".join(parts)


def _render_bounded_aggregate(
    items: list[SubagentResultItem],
    results: list[dict[str, Any]],
    *,
    success_count: int,
) -> str:
    """Bound aggregate inline text without dropping a member or list prefix."""
    for include_optional, collapse_ordinary in (
        (True, False),
        (False, False),
        (False, True),
    ):
        high = 600
        best: int | None = None
        low = 12
        while low <= high:
            mid = (low + high) // 2
            rendered = _render_compact_aggregate(
                items,
                results,
                success_count=success_count,
                entry_chars=mid,
                include_optional=include_optional,
                collapse_ordinary=collapse_ordinary,
            )
            if len(rendered) <= _AGGREGATE_INLINE_CHARS:
                best = mid
                low = mid + 1
            else:
                high = mid - 1
        if best is not None:
            return _render_compact_aggregate(
                items,
                results,
                success_count=success_count,
                entry_chars=best,
                include_optional=include_optional,
                collapse_ordinary=collapse_ordinary,
            )

    # Extremes with thousands of entries cannot retain every prose entry in a
    # fixed budget. Still keep all member statuses/locators and explicit counts.
    parts = [
        f"[{len(items)} sub-agent results: {success_count} succeeded, "
        f"{len(items) - success_count} failed]",
        _AGGREGATE_GUIDANCE,
        "aggregate_overflow: 条目数量超过可内联下限，以下仅保留成员状态、定位和摘要；"
        "所有条目与 ID 未从 metadata.results/持久化结果删除。",
    ]
    for item, raw in zip(items, results, strict=True):
        block = [f"--- {item.name} [{item.status}] ---"]
        locator = _compact_child_artifact_note(item)
        if locator:
            block.append(locator)
        if item.envelope is not None:
            summary = _clip_aggregate_text(item.envelope.summary, 160)
            if summary:
                block.append(f"summary: {summary}")
            block.append(
                "entry_counts: "
                f"findings={len(item.envelope.findings)}, "
                f"open_questions={len(item.envelope.open_questions)}, "
                f"artifact_refs={len(item.envelope.artifact_refs)}, "
                f"evidence={len(item.envelope.evidence)}"
            )
        else:
            error = item.error or _first_text_block_text(raw.get("tool_result"))
            if error:
                block.append(f"error_or_raw: {_clip_aggregate_text(error, 160)}")
        parts.append("\n".join(block))
    rendered = "\n".join(parts)
    if len(rendered) <= _AGGREGATE_INLINE_CHARS:
        return rendered

    # Fair per-member fallback: never let an early member consume the entire
    # final clip and erase later status/locator lines.
    identity_chars = max(160, 7600 // max(1, len(items)))
    minimal_parts = [
        f"[{len(items)} sub-agent results: {success_count} succeeded, "
        f"{len(items) - success_count} failed]",
        _AGGREGATE_GUIDANCE,
        "aggregate_minimal: 仅保证每成员状态与定位；完整条目见 metadata.results。",
    ]
    for item in items:
        locator = _compact_child_artifact_note(item)
        line = f"--- {item.name} [{item.status}] --- {locator}"
        minimal_parts.append(_clip_aggregate_text(line, identity_chars))
    return "\n".join(minimal_parts)


class SubAgentTool:
    name = "sub_agent"
    side_effect = True
    tool_class = "write"
    effect_class = "local_mutation"
    read_only_allowed = True

    def __init__(
        self,
        *,
        executor: SubAgentExecutor,
        registry: SubAgentRegistry,
        settings: SubAgentConfig,
        capability_catalog: RuntimeCatalog,
        audit_logger: logging.Logger | None = None,
        allow_background: bool = True,
        collaboration: SubagentCollaborationService | None = None,
        allow_persistent_background: bool = True,
    ) -> None:
        self._executor = executor
        self._registry = registry
        self._settings = settings
        self._capability_catalog = capability_catalog
        self._audit = audit_logger or logging.getLogger(_AUDIT_LOGGER_NAME)
        self._allow_background = allow_background
        self._collaboration = collaboration
        self._allow_persistent_background = allow_persistent_background
        # 静态 schema：专家包子代理名不再注入 enum —— 发现面是 `search_experts`
        # 目录（agent_name 可填包名），未知名由 execute 的校验给出最近邻提示，
        # 避免每轮请求携带全量名单。
        self.parameters = copy.deepcopy(_PARAMETERS_TEMPLATE)
        if not allow_background and not (collaboration is not None and allow_persistent_background):
            # 没有可跨 worker 恢复的 persistent 路径时，多副本不暴露进程内后台任务。
            self.parameters["properties"].pop("dispatch_mode", None)
        self.description = self._render_description()

    @property
    def registry(self) -> SubAgentRegistry:
        return self._registry

    @property
    def settings(self) -> SubAgentConfig:
        return self._settings

    @property
    def capability_catalog(self) -> RuntimeCatalog:
        return self._capability_catalog

    def resolve_dispatch_timeout_seconds(
        self,
        args: dict[str, Any],
        context: ToolContext | None = None,
    ) -> float:
        """子代理外层不另加固定时限，但绝不能超过父运行剩余 hard deadline。

        返回 0 且无父 deadline 时仍表示不另设上限；存在父 deadline 时由
        ``_resolve_dispatch_timeout`` / streaming executor 统一夹到剩余时间。
        内部 turn loop 使用同一个 ``context.run_deadline_at`` 派生预算。
        """
        from prismclaw.engine.execution.control.budget import capped_timeout_s

        deadline_at = getattr(context, "run_deadline_at", None) if context is not None else None
        return capped_timeout_s(0.0, deadline_at)

    async def execute(
        self,
        args: dict[str, Any],
        context: ToolContext,
        *,
        skill_invocation: dict[str, Any] | None = None,
        agent_manifest: AgentManifest | None = None,
    ) -> ToolResult:
        call_id = args.get("_call_id", "")

        scope = context.session_scope
        # 父会话的专家被拒（未部署 / 策略禁用）时不允许派生：子代理有独立
        # run_loop 入口，若不在此拒绝，rejected 不变量只在主循环成立。
        if scope is not None and scope.kind == "rejected":
            assert scope.reject is not None
            return error_result(
                call_id,
                f"sub_agent：当前会话的专家不可用（{scope.reject.code.value}），已拒绝派发子代理。",
            )
        team_name = (
            scope.owner
            if scope is not None and scope.kind == "expert" and scope.expert_type == "team"
            else None
        )
        # 团队 lead：会话级（流程 A 的主 Agent）或派发级（流程 B 的子代理）。
        # 只有它能派成员；也只有它不受「一个子代理层」深度上限约束。
        is_team_lead = team_name is not None and scope is not None and not scope.member
        if team_name and scope is not None and scope.member:
            raw_agents = _normalize_agents_config(args.get("agents"))
            first_agent = raw_agents[0] if isinstance(raw_agents, list) and raw_agents else {}
            agent_name = first_agent.get("agent_name", "") if isinstance(first_agent, dict) else ""
            error = TeamGuardError(
                TeamErrorCode.TEAM_SPAWN_BY_MEMBER,
                team_name=team_name,
                agent_name=agent_name,
                caller=context.subagent_name or "unknown",
                reason="team members cannot dispatch other agents",
            )
            return error_result(call_id, f"sub_agent：{error}", metadata=error.metadata)

        # 深度预算：普通执行体最多派生一层；团队 lead 额外多一层用于派成员，
        # 成员自身仍被上面的 TEAM_SPAWN_BY_MEMBER 挡住，不会继续下钻。
        depth_budget = self._settings.max_depth + (1 if is_team_lead else 0)
        if context.subagent_depth >= depth_budget:
            return error_result(
                call_id,
                f"子代理嵌套深度已超过上限（{depth_budget}），子代理不能再创建子代理。",
            )

        agents_config = _normalize_agents_config(args.get("agents", []))
        if not agents_config:
            return error_result(call_id, "sub_agent：缺少必填参数 'agents'")
        if not isinstance(agents_config, list) or len(agents_config) > 8:
            hint = ""
            if isinstance(agents_config, str):
                hint = (
                    "若你把 agents 写成了 JSON 字符串，请改为原生数组；"
                    "若字符串无法解析，检查 task 中未转义的双引号、换行和括号。"
                    "不要把整个数组再包进 {'agents': ...}。"
                )
            elif isinstance(agents_config, dict):
                hint = "不要把数组包在额外的 {'agents': [...]} 对象中。"
            return error_result(
                call_id,
                "sub_agent：'agents' 必须是包含 1 到 8 个元素的列表。" + hint,
            )

        execution_mode = args.get("execution_mode", "parallel")
        if execution_mode not in ("sync", "parallel"):
            return error_result(
                call_id,
                f"sub_agent：execution_mode '{execution_mode}' 无效，只能是 'sync' 或 'parallel'。",
            )

        dispatch_mode = args.get("dispatch_mode", "now")
        if dispatch_mode not in ("now", "background"):
            return error_result(
                call_id,
                f"sub_agent：dispatch_mode '{dispatch_mode}' 无效，只能是 'now' 或 'background'。",
            )
        # Resolve and validate all agent configs
        catalog = self.capability_catalog
        resolved_configs = []
        errors = []
        team_errors: list[TeamGuardError] = []
        team_registry = get_team_registry(context) if team_name else None
        for i, agent_cfg in enumerate(agents_config):
            if not isinstance(agent_cfg, dict):
                errors.append(f"agents[{i}]：必须是对象")
                continue
            agent_name = agent_cfg.get("agent_name", "")
            task = agent_cfg.get("task", "")
            if not agent_name:
                errors.append(f"agents[{i}]：缺少 'agent_name'")
                continue
            if not task:
                errors.append(f"agents[{i}]：缺少 'task'")
                continue
            if "request_id" in agent_cfg:
                errors.append(
                    f"agents[{i}]：request_id 已移除；幂等键由 root run、agent、purpose 和输入生成"
                )
                continue
            lifecycle = agent_cfg.get("lifecycle", "one_shot")
            if lifecycle not in ("one_shot", "persistent"):
                errors.append(
                    f"agents[{i}]：lifecycle '{lifecycle}' 无效，只能是 'one_shot' 或 'persistent'"
                )
                continue
            purpose = agent_cfg.get("purpose", "general")
            if not isinstance(purpose, str) or not _PURPOSE_PATTERN.fullmatch(purpose):
                errors.append(
                    f"agents[{i}]：purpose 必须是 1–80 位字母、数字或 '_.:-'，"
                    "独立复核使用 independent_review"
                )
                continue
            agent_cfg = {**agent_cfg, "purpose": purpose}
            if lifecycle == "persistent" and self._collaboration is None:
                errors.append(f"agents[{i}]：persistent 生命周期需要协作运行时")
                continue
            entry: TeamDispatchEntry | None = (
                _DirectAgentEntry(name=agent_manifest.name, manifest=agent_manifest)
                if agent_manifest is not None
                and agent_manifest.name == agent_name
                and len(agents_config) == 1
                else catalog.get_agent_entry(agent_name, expert_name=team_name or None)
            )
            if entry is None and team_name is None and agent_manifest is None:
                # 流程 B 动态构建（包名寻址）：当次解析该专家包的 lead 条目，
                # 不缓存、不落盘、不改 catalog；未命中返回 None 走下方报错分支。
                entry = resolve_package_lead_entry(catalog, agent_name)
            if team_name:
                lead_agent = scope.lead_agent if scope is not None else None
                is_member = scope.member if scope is not None else False
                try:
                    await guard_dispatch(
                        context.subagent_name or lead_agent or "",
                        agent_name,
                        team_name,
                        registry=team_registry,
                        lead_agent=lead_agent or "",
                        entry=entry,
                        is_member=is_member,
                    )
                except TeamGuardError as exc:
                    team_errors.append(exc)
                    errors.append(f"agents[{i}]：{exc}")
                    continue
            elif entry is None:
                all_entries = catalog.list_agent_entries()
                registered_names = {e.name for e in all_entries}
                suggestion = _closest_match(agent_name, registered_names, max_dist=2)
                hint = f"（是否想用 '{suggestion}'？）" if suggestion else ""
                errors.append(f"agents[{i}]：未找到子代理 '{agent_name}'{hint}")
                continue
            elif (
                entry.expert_name is not None
                and scope is not None
                and getattr(scope, "kind", None) != "none"
                and entry.expert_name not in scope.tool_owners
            ):
                # 非团队的唯一归属闸门，仅流程 A 锁包；团队已由 guard_dispatch 校验。
                # 流程 B 的 scope.kind == "none"，不在此拦截，改由下方的 policy 校验裁决。
                owner = entry.expert_name
                self._emit_scope_denied_audit(
                    context=context, agent_name=agent_name, owner=owner, scope=scope
                )
                errors.append(
                    f"agents[{i}]：agent_scope_denied:{owner}"
                    f"（该子代理不属于当前专家作用域「{owner}」）"
                )
                continue
            elif entry.expert_name is not None:
                kind = _expert_kind(entry)
                if kind == "team":
                    # 团队包必须先注册，lead 的 sub_agent 才过得了 guard_dispatch。
                    team_error = await self._register_dispatch_team(
                        context,
                        entry=entry,
                        catalog=catalog,
                        team_name=entry.expert_name,
                        lead=entry.manifest.name,
                    )
                    if team_error is not None:
                        errors.append(f"agents[{i}]：{team_error}")
                        continue
            assert entry is not None
            resolved_configs.append(
                {
                    "agent_cfg": agent_cfg,
                    "manifest_entry": entry,
                    "execution_mode": execution_mode,
                }
            )

        lifecycles = {cfg["agent_cfg"].get("lifecycle", "one_shot") for cfg in resolved_configs}
        if "persistent" in lifecycles and len(agents_config) != 1:
            errors.append("persistent 每次 spawn 只能包含一个 Agent")
        if dispatch_mode == "background":
            if "one_shot" in lifecycles and not self._allow_background:
                errors.append(
                    "one_shot 后台派发在当前多副本部署下不可用；"
                    "请使用 dispatch_mode='now' 或 lifecycle='persistent'"
                )
            if "persistent" in lifecycles and not self._allow_persistent_background:
                errors.append("persistent 后台派发在当前部署下不可用")

        if errors:
            metadata: dict[str, Any] | None = None
            if team_errors:
                metadata = dict(team_errors[0].metadata)
                if len(team_errors) > 1:
                    metadata["errors"] = [error.metadata for error in team_errors]
            return error_result(
                call_id,
                "sub_agent：参数校验失败：\n" + "\n".join(f"  - {e}" for e in errors),
                metadata=metadata,
            )

        context.subagent_catalog = catalog

        # 后台派发：全部代理各自排队，立即返回 task_id（不阻塞等待）。
        if dispatch_mode == "background":
            background_results = []
            for cfg in resolved_configs:
                background_results.append(
                    await self._run_single_agent(
                        cfg,
                        context,
                        call_id,
                        background=True,
                        skill_invocation=skill_invocation,
                        agent_manifest=agent_manifest,
                    )
                )
            return self._aggregate_background_results(background_results, call_id)

        # Execute agents
        if execution_mode == "parallel" and len(resolved_configs) > 1:
            results = await self._run_parallel_agents(
                resolved_configs,
                context,
                call_id,
                skill_invocation=skill_invocation,
                agent_manifest=agent_manifest,
            )
        else:
            results = []
            for cfg in resolved_configs:
                result = await self._run_single_agent(
                    cfg,
                    context,
                    call_id,
                    skill_invocation=skill_invocation,
                    agent_manifest=agent_manifest,
                )
                results.append(result)

        for cfg, result in zip(resolved_configs, results, strict=True):
            result["purpose"] = cfg["agent_cfg"].get("purpose", "general")
        return self._aggregate_results(results, call_id, context=context)

    async def _register_dispatch_team(
        self,
        context: ToolContext,
        *,
        entry: Any,
        catalog: Any,
        team_name: str,
        lead: str,
    ) -> str | None:
        """流程 B 派发团队包前补注册团队；成功返回 None，失败返回错误消息。

        流程 A 的团队注册发生在主循环准备阶段（``preparer``），流程 B 没有那一步。
        不补注册的话 lead 的第一次 ``sub_agent`` 会被 ``guard_dispatch`` 判成
        ``TEAM_NOT_CREATED``——「派了团队却编不动成员」的半成品交付比直接报错更糟。
        """
        from prismclaw.engine.subagent.team_registry import get_team_registry
        from prismclaw.engine.subagent.team_tools import (
            TeamRegistrationError,
            ensure_team_registered,
        )

        root = getattr(entry, "expert_root", None)
        registry = get_team_registry(context, create=True)
        if root is None or registry is None:
            return f"团队包「{team_name}」缺少包根或团队注册表，无法注册团队"
        try:
            await ensure_team_registered(
                registry,
                root=Path(root),
                team_name=team_name,
                lead=lead,
                catalog=catalog,
            )
        except TeamRegistrationError as exc:
            return f"团队包「{team_name}」注册失败：{exc.reason}"
        return None

    async def _run_single_agent(
        self,
        cfg: dict[str, Any],
        context: ToolContext,
        call_id: str,
        *,
        background: bool = False,
        skill_invocation: dict[str, Any] | None = None,
        agent_manifest: AgentManifest | None = None,
    ) -> dict[str, Any]:
        agent_cfg = cfg["agent_cfg"]
        entry = cfg["manifest_entry"]
        manifest = entry.manifest
        agent_name = agent_cfg["agent_name"]
        task = agent_cfg["task"]
        execution_mode = str(cfg.get("execution_mode", "sync"))

        # ToolContext.__deepcopy__ 按 _DEEPCOPY_EXCLUDE 排除运行时引用与工具面
        # 快照；此处只回填父子共享的运行时引用。
        # parallel_task_store 是运行时回调通道，deepcopy 前先换成干净容器，
        # 避免把父级运行时引用复制给子 agent（子 agent 自己的记录由 run() 写入）。
        parent_extras = context.task_runtime
        context.task_runtime = ParallelTaskExtras(task_runtime=parent_extras.task_runtime)
        try:
            child_context = copy.deepcopy(context)
        finally:
            context.task_runtime = parent_extras

        # 这些进程内运行时引用不参与 deepcopy，但父子循环共用同一工作区执行
        # 环境和钩子链，必须显式回填；否则文件工具会因 runtime=None 直接失败。
        child_context.runtime = context.runtime
        child_context.completion_state = context.completion_state
        child_context.hook_dispatcher = context.hook_dispatcher
        child_context.capability_catalog = context.capability_catalog
        # 每次 child execution 必须从空的提交账本开始。该 dict 在
        # AgentInstance._build_sub_context 的浅拷贝中保持共享，执行结束后
        # 本对象可直接读取 accepted/rejected 事实。
        from prismclaw.engine.toolkit.handoff_submission import new_submission_state

        child_context.handoff_submission_state = new_submission_state()
        child_context.handoff_submission_required = False
        child_context.should_break_after_results = False
        if skill_invocation is not None:
            child_context.invoked_skill_state = {
                "active_invocation": skill_invocation,
                "records": [],
            }
        _parent_scope = context.session_scope
        if (
            _parent_scope is not None
            and _parent_scope.kind == "expert"
            and _parent_scope.expert_type == "team"
        ):
            # 人格仍取自该成员的 catalog manifest；团队身份只绑定本次 spawn。
            # 父作用域存在时收窄为成员面（member=True）；为 None 表示无作用域上下文，
            # 保持 None 语义＝不做限制，不凭空创建作用域。
            from prismclaw.engine.experts.scope import apply_member_tool_policy

            child_context.session_scope = apply_member_tool_policy(
                replace(_parent_scope, member=True)
            )
            child_context.team_registry = context.team_registry
        elif entry.expert_name is not None:
            # 流程 B：父会话未选专家（kind=none），按被派条目的包构造一次性派发作用域。
            # 不写 header、不改父会话人格；子代理人格仍走自身 manifest.system_prompt。
            from prismclaw.engine.experts.scope import build_dispatch_scope

            kind = _expert_kind(entry)
            # 团队身份一律用包内裸名：teamInfo.leadAgent、caller、注册表都比裸名。
            lead = manifest.name if kind == "team" else None
            if lead is not None:
                # 注册表随引用传给 lead：子会话查表要走父会话的键（见 get_team_registry）。
                child_context.team_registry = context.team_registry
            disabled_member_tools = ()
            if kind == "team" and entry.expert_root is not None:
                from prismclaw.engine.experts.manifest.manifest import read_package_manifest

                package_manifest = read_package_manifest(entry.expert_root)
                disabled_member_tools = tuple(
                    getattr(package_manifest, "member_disabled_tools", ()) or ()
                )
            # 两套词表在边界处显式对齐：manifest 层口径是 expert|team
            # （expert_kind 的文档明确它是唯一口径），而 Scope.expert_type 存的是
            # agent|team。已知只有 team 一档有行为差异，仍显式映射，避免下次
            # 有人按名字猜出第三种取值。
            child_context.session_scope = build_dispatch_scope(
                owner=entry.expert_name,
                expert_type="team" if kind == "team" else "agent",
                lead_agent=lead,
                allowlist=frozenset(getattr(entry.manifest, "preload_skills", ()) or ()),
                member=False,
                disabled_member_tools=disabled_member_tools,
            )

        if background:
            # 后台任务不在父 run 的调用栈内：共享父级 abort，使用户中止整轮时
            # 子代理在下一个检查点退出并落 cancelled 终态；task_manager 与终态
            # 投递 sink 都是运行时引用，deepcopy 后被清空，需要按引用回填。
            child_context.abort = context.abort
            child_context.task_manager = context.task_manager
            child_context.subagent_terminal_sink = context.subagent_terminal_sink

        # Build a strong-typed task runtime context for the child.
        parent_ctx = context
        parent_task_ctx = parent_ctx.task_runtime_ctx

        child_is_fork = parent_task_ctx.is_fork

        child_task_ctx = TaskRuntimeContext(
            parallel_task_id=parent_task_ctx.parallel_task_id,
            managed_task_id=parent_task_ctx.managed_task_id,
            is_fork=child_is_fork,
            progress_batch_id=parent_task_ctx.progress_batch_id,
        )
        child_context.task_runtime = ParallelTaskExtras(
            task_runtime=child_task_ctx,
            parallel_task_store=parent_extras.parallel_task_store,
        )

        # Build context snapshot
        raw_snapshot = agent_cfg.get("context_snapshot")
        try:
            context_snapshot = build_context_snapshot(
                task=task,
                parent_ctx=context,
                raw_snapshot=raw_snapshot,
            )
        except ValueError as exc:
            return {
                "agent_name": agent_name,
                "outcome": "error",
                "error_message": f"context_snapshot 无效：{exc}",
                "tool_result": error_result(call_id, f"context_snapshot 无效：{exc}"),
            }

        # Apply overrides: model
        overrides: dict[str, Any] = {}
        model_override = agent_cfg.get("model")
        if model_override:
            overrides["model"] = model_override
        if overrides:
            manifest = manifest.model_copy(update=overrides)

        if self._collaboration is not None:
            purpose = str(agent_cfg["purpose"])
            spawn_key = _stable_spawn_key(
                root_run_id=context.request_id,
                agent_name=agent_name,
                purpose=purpose,
                task=task,
                context_snapshot=context_snapshot,
                overrides=overrides,
            )
            raw_lifecycle = agent_cfg.get("lifecycle", "one_shot")
            if raw_lifecycle not in {"one_shot", "persistent"}:
                raise ValueError(f"invalid lifecycle: {raw_lifecycle!r}")
            lifecycle: AgentLifecycle = raw_lifecycle
            return await self._run_collaboration_agent(
                agent_name=agent_name,
                task=task,
                manifest=manifest,
                child_context=child_context,
                call_id=call_id,
                context_snapshot=context_snapshot,
                execution_mode=execution_mode,
                lifecycle=lifecycle,
                spawn_key=spawn_key,
                overrides=overrides,
                background=background,
            )

        if background:
            try:
                task_id, agent_id, launch_error = await self._executor.launch_background(
                    manifest,
                    task,
                    child_context,
                    call_id=call_id,
                    context_snapshot=context_snapshot,
                )
            except Exception as exc:
                logger.exception("subagent.background.launch_failed name=%s", agent_name)
                task_id, agent_id, launch_error = None, None, f"{type(exc).__name__}: {exc}"
            self._emit_spawn_audit(
                context=child_context,
                manifest=manifest,
                outcome="background" if task_id is not None else "error",
                turns=0,
                tokens_input=0,
                tokens_output=0,
                duration_seconds=0.0,
                model_used=manifest.model or "",
                execution_mode=execution_mode,
                error_message=launch_error,
            )
            return {
                "agent_name": agent_name,
                "outcome": "background" if task_id is not None else "error",
                "task_id": task_id,
                "agent_id": agent_id,
                "error_message": launch_error,
                "tool_result": None,
            }

        try:
            result = await self._executor.run(
                manifest,
                task,
                child_context,
                call_id=call_id,
                context_snapshot=context_snapshot,
            )
            self._emit_spawn_audit(
                context=child_context,
                manifest=manifest,
                outcome=result.outcome,
                turns=result.turns,
                tokens_input=result.tokens_input,
                tokens_output=result.tokens_output,
                duration_seconds=result.duration_seconds,
                model_used=result.model_used,
                execution_mode=execution_mode,
            )
            return {
                "agent_name": agent_name,
                "task": task,
                "model_used": result.model_used,
                "outcome": result.outcome,
                "turns": result.turns,
                "duration_seconds": result.duration_seconds,
                "submission_status": (
                    result.tool_result.subagent_envelope.submission_status
                    if result.tool_result.subagent_envelope is not None
                    else None
                ),
                "handoff_id": (
                    result.tool_result.subagent_envelope.handoff_id
                    if result.tool_result.subagent_envelope is not None
                    else None
                ),
                "tool_result": result.tool_result,
            }
        except asyncio.CancelledError:
            self._emit_spawn_audit(
                context=child_context,
                manifest=manifest,
                outcome="aborted",
                turns=0,
                tokens_input=0,
                tokens_output=0,
                duration_seconds=0.0,
                model_used=manifest.model or "",
                execution_mode=execution_mode,
                error_message="cancelled",
            )
            return {
                "agent_name": agent_name,
                "outcome": "aborted",
                "tool_result": error_result(call_id, f"子代理 '{agent_name}' 已被取消"),
            }
        except Exception as exc:
            logger.exception("subagent.run_failed name=%s", agent_name)
            self._emit_spawn_audit(
                context=child_context,
                manifest=manifest,
                outcome="error",
                turns=0,
                tokens_input=0,
                tokens_output=0,
                duration_seconds=0.0,
                model_used=manifest.model or "",
                execution_mode=execution_mode,
                error_message=f"{type(exc).__name__}: {exc}",
            )
            return {
                "agent_name": agent_name,
                "model_used": manifest.model or "",
                "outcome": "error",
                "error_message": f"{type(exc).__name__}: {exc}",
                "tool_result": error_result(
                    call_id,
                    f"[子代理执行失败：{agent_name} | {type(exc).__name__}: {exc}]",
                ),
            }

    async def _run_collaboration_agent(
        self,
        *,
        agent_name: str,
        task: str,
        manifest: AgentManifest,
        child_context: ToolContext,
        call_id: str,
        context_snapshot: SubagentContextSnapshot,
        execution_mode: str,
        lifecycle: AgentLifecycle,
        spawn_key: str,
        overrides: dict[str, Any],
        background: bool,
    ) -> dict[str, Any]:
        collaboration = self._collaboration
        if collaboration is None:
            raise RuntimeError("协作运行时未配置")
        try:
            tool_registry = self.capability_catalog.tool_registry
            if tool_registry is None:
                raise RuntimeError("当前能力目录没有工具注册表")
            launch = SubagentRunLaunch(
                manifest=manifest,
                executor=self._executor,
                parent_ctx=child_context,
                tool_registry=tool_registry,
                context_snapshot=context_snapshot,
                call_id=call_id,
                agent_source=str(getattr(manifest, "source", "user") or "user"),
                overrides=overrides,
            )
            outcome = await collaboration.spawn(
                launch,
                task=task,
                lifecycle=lifecycle,
                request_id=spawn_key,
                background=background,
            )
            if outcome.run is None:
                raise RuntimeError("协作运行时没有创建 Run")
            identity = {
                "agent_id": outcome.agent.agent_id,
                "run_id": outcome.run.run_id,
                "resumed_from_run_id": outcome.run.resumed_from_run_id,
                "child_session_id": outcome.agent.child_session_id,
                "lifecycle": lifecycle,
                "task_id": outcome.run.task_id,
            }
            if background:
                self._emit_spawn_audit(
                    context=child_context,
                    manifest=manifest,
                    outcome="background",
                    turns=0,
                    tokens_input=0,
                    tokens_output=0,
                    duration_seconds=0.0,
                    model_used=manifest.model or "",
                    execution_mode=execution_mode,
                )
                return {
                    "agent_name": agent_name,
                    "outcome": "background",
                    **identity,
                    "collaboration_managed": True,
                    "run_status": outcome.run.status,
                    "error_message": outcome.run.error_summary,
                    "tool_result": None,
                }

            tool_result, resolved_outcome = self._collaboration_tool_result(
                outcome,
                call_id,
            )
            # Replay returns the child's stored outcome, but this root tool
            # call has its own correlation id. Do not mutate the child record.
            tool_result = tool_result.model_copy(update={"tool_call_id": call_id})
            artifact = tool_result.subagent_envelope
            if artifact is not None:
                tool_result.subagent_envelope = artifact.model_copy(update=identity)
            result = outcome.result
            self._emit_spawn_audit(
                context=child_context,
                manifest=manifest,
                outcome=resolved_outcome,
                turns=result.turns if result else (artifact.turns if artifact else 0) or 0,
                tokens_input=(
                    result.tokens_input
                    if result
                    else (artifact.tokens_input if artifact else 0) or 0
                ),
                tokens_output=(
                    result.tokens_output
                    if result
                    else (artifact.tokens_output if artifact else 0) or 0
                ),
                duration_seconds=(
                    result.duration_seconds
                    if result
                    else (artifact.duration_seconds if artifact else 0.0) or 0.0
                ),
                model_used=(
                    result.model_used
                    if result
                    else (artifact.model_used if artifact else None)
                    or outcome.agent.definition_snapshot.get("model", "")
                ),
                execution_mode=execution_mode,
                error_message=outcome.run.error_summary,
            )
            return {
                "agent_name": agent_name,
                **identity,
                "task": task,
                "model_used": result.model_used if result else manifest.model or "",
                "outcome": resolved_outcome,
                "turns": result.turns if result else 0,
                "duration_seconds": result.duration_seconds if result else 0.0,
                "error_message": outcome.run.error_summary,
                "submission_status": (artifact.submission_status if artifact is not None else None),
                "handoff_id": artifact.handoff_id if artifact is not None else None,
                "tool_result": tool_result,
            }
        except asyncio.CancelledError:
            self._emit_spawn_audit(
                context=child_context,
                manifest=manifest,
                outcome="aborted",
                turns=0,
                tokens_input=0,
                tokens_output=0,
                duration_seconds=0.0,
                model_used=manifest.model or "",
                execution_mode=execution_mode,
                error_message="cancelled",
            )
            return {
                "agent_name": agent_name,
                "outcome": "aborted",
                "tool_result": error_result(call_id, f"子代理 '{agent_name}' 已被取消"),
            }
        except Exception as exc:
            logger.exception("subagent.collaboration_failed name=%s", agent_name)
            self._emit_spawn_audit(
                context=child_context,
                manifest=manifest,
                outcome="error",
                turns=0,
                tokens_input=0,
                tokens_output=0,
                duration_seconds=0.0,
                model_used=manifest.model or "",
                execution_mode=execution_mode,
                error_message=f"{type(exc).__name__}: {exc}",
            )
            return {
                "agent_name": agent_name,
                "model_used": manifest.model or "",
                "outcome": "error",
                "error_message": f"{type(exc).__name__}: {exc}",
                "tool_result": error_result(
                    call_id,
                    f"[子代理执行失败：{agent_name} | {type(exc).__name__}: {exc}]",
                ),
            }

    @staticmethod
    def _collaboration_tool_result(
        outcome: SubagentSpawnOutcome,
        call_id: str,
    ) -> tuple[ToolResult, str]:
        from prismclaw.schema.content.content_types import SubagentEnvelopeArtifact

        if outcome.result is not None:
            return outcome.result.tool_result, outcome.result.outcome
        if outcome.run is None:
            return error_result(call_id, "子代理没有可用的 Run 记录"), "error"
        if outcome.run.status == "succeeded" and not outcome.run.result_envelope:
            return (
                error_result(
                    call_id,
                    "子代理成功 Run 缺少持久化 result_envelope，无法重建结果；"
                    f"拒绝重跑同一稳定步骤（run_id={outcome.run.run_id}）",
                ),
                "error",
            )
        artifact = SubagentEnvelopeArtifact.model_validate(outcome.run.result_envelope or {})
        resolved_outcome = artifact.outcome or {
            "succeeded": "success",
            "cancelled": "aborted",
            "interrupted": "aborted",
        }.get(outcome.run.status, "error")
        if outcome.run.status == "failed" and resolved_outcome == "success":
            # 记录矛盾时以持久化 Run 终态为准，不能把失败重放成成功。
            resolved_outcome = "error"
        envelope = artifact.result_envelope
        if envelope is not None:
            text = envelope.model_dump_json() if resolved_outcome == "success" else envelope.summary
        else:
            text = (
                artifact.final_text
                or outcome.run.error_summary
                or f"子代理 Run 已结束：{outcome.run.status}"
            )
        return (
            ToolResult(
                tool_call_id=call_id,
                content=[TextBlock(text=text)],
                is_error=(
                    outcome.run.status == "failed"
                    or resolved_outcome in {"delivery_incomplete", "handoff_rejected"}
                    or (resolved_outcome != "success" and envelope is None)
                ),
                subagent_envelope=artifact,
            ),
            resolved_outcome,
        )

    async def _run_parallel_agents(
        self,
        configs: list[dict[str, Any]],
        context: ToolContext,
        call_id: str,
        *,
        skill_invocation: dict[str, Any] | None = None,
        agent_manifest: AgentManifest | None = None,
    ) -> list[dict[str, Any]]:
        """Run multiple sub-agents concurrently using asyncio.gather."""
        tasks = [
            self._run_single_agent(
                cfg,
                context,
                call_id,
                skill_invocation=skill_invocation,
                agent_manifest=agent_manifest,
            )
            for cfg in configs
        ]
        results = await asyncio.gather(*tasks, return_exceptions=True)
        normalized: list[dict[str, Any]] = []
        for cfg, result in zip(configs, results, strict=True):
            if isinstance(result, BaseException):
                agent_name = cfg["agent_cfg"]["agent_name"]
                normalized.append(
                    {
                        "agent_name": agent_name,
                        "outcome": "error",
                        "error_message": str(result),
                        "tool_result": error_result(
                            call_id,
                            f"[子代理执行失败：{agent_name} | {result}]",
                        ),
                    }
                )
            else:
                normalized.append(result)
        return normalized

    def _aggregate_background_results(
        self,
        results: list[dict[str, Any]],
        call_id: str,
    ) -> ToolResult:
        """把「派发回执」聚合成一条不含任何结果正文的秒回消息。"""
        launched = [
            r
            for r in results
            if r.get("task_id") and r.get("run_status", "running") in {"queued", "running"}
        ]
        completed = [r for r in results if r.get("task_id") and r.get("run_status") == "succeeded"]
        failed = [
            r
            for r in results
            if not r.get("task_id")
            or r.get("run_status") not in {None, "queued", "running", "succeeded"}
        ]

        lines: list[str] = []
        if launched:
            lines.append(f"已派出/复用 {len(launched)} 个后台子任务：")
            for r in launched:
                lines.append(
                    f"- {r['task_id']} {r['agent_name']}（进行中）"
                    f" | agent_id={r.get('agent_id') or ''}"
                    f" | run_id={r.get('run_id') or ''}"
                    f" | lifecycle={r.get('lifecycle') or 'one_shot'}"
                )
            if any(r.get("collaboration_managed") for r in launched):
                lines.append(
                    "完成状态会自动更新；状态查询、追加消息、中断、恢复和关闭统一使用"
                    " subagent_control，并同时提供 agent_id 与 task_id 作为组合寻址键。"
                )
            else:
                lines.append("完成状态会自动更新；结果会在任务结束后回到本会话。")
        if completed:
            lines.append(f"复用 {len(completed)} 个已完成 Run（未重复执行）：")
            for r in completed:
                lines.append(
                    f"- {r['task_id']} {r['agent_name']}（succeeded）"
                    f" | agent_id={r.get('agent_id') or ''}"
                    f" | run_id={r.get('run_id') or ''}"
                )
        if failed:
            lines.append("未派出或未重试：")
            for r in failed:
                lines.append(f"- {r['agent_name']}：{r.get('error_message') or '未知原因'}")

        return ToolResult(
            tool_call_id=call_id,
            content=[TextBlock(text="\n".join(lines))],
            is_error=not launched and not completed and bool(failed),
        )

    @staticmethod
    def _result_item(
        raw: dict[str, Any],
        *,
        expert_root: Path | None = None,
        workspace_path: Path | None = None,
        parent_agent: str | None = None,
    ) -> SubagentResultItem:
        from prismclaw.engine.subagent.core.contract import parse_subagent_result_envelope
        from prismclaw.engine.subagent.core.result_acceptance import (
            apply_runtime_handoff_identity,
            validate_artifact_refs,
        )
        from prismclaw.schema.content.subagent import SubagentResultEnvelope

        tool_result: ToolResult | None = raw.get("tool_result")
        artifact = tool_result.subagent_envelope if tool_result is not None else None
        envelope = artifact.result_envelope if artifact is not None else None
        text = _first_text_block_text(tool_result) if tool_result is not None else ""
        if envelope is None and text:
            envelope = parse_subagent_result_envelope(text) or SubagentResultEnvelope(summary=text)
        status = str(raw.get("outcome", "unknown"))
        initial_submission_status = (
            artifact.submission_status if artifact is not None else None
        ) or raw.get("submission_status")
        if (
            envelope is not None
            and initial_submission_status == "accepted"
            and envelope.projection != "accepted_compact"
        ):
            # accepted 的完整工具轨迹仍在 child/run 记录；父级结果不重复内联
            # 原始文件 quote，只保留来源定位与领域扩展。
            handoff = envelope.handoff
            if isinstance(handoff, dict):
                handoff = dict(handoff)
                goal = handoff.get("task_goal")
                if isinstance(goal, str) and len(goal) > 500:
                    task_id = str(handoff.get("task_id") or "")
                    handoff["task_goal"] = (
                        f"[full task goal retained in submission record; task_id={task_id}]"
                    )
            envelope = envelope.model_copy(
                update={
                    "handoff": handoff,
                    "evidence": [
                        item.model_copy(update={"quoted_text": ""}) for item in envelope.evidence
                    ],
                    "projection": "accepted_compact",
                }
            )
            # artifact 是从 tool_result.subagent_envelope 取的（见上方构造），
            # artifact 非空即 tool_result 非空；嵌套书写才让这个蕴含可被静态证明。
            if tool_result is not None:
                tool_result.content = [TextBlock(text=envelope.model_dump_json())]
                if artifact is not None:
                    tool_result.subagent_envelope = artifact.model_copy(
                        update={"result_envelope": envelope}
                    )
                    artifact = tool_result.subagent_envelope
        submission_status = (
            artifact.submission_status if artifact is not None else None
        ) or raw.get("submission_status")
        if submission_status is None:
            if status in {"delivery_incomplete", "handoff_rejected"}:
                submission_status = "rejected" if status == "handoff_rejected" else "not_submitted"
            elif envelope is not None and envelope.handoff is not None:
                # 历史记录没有独立 submission 字段；只能确认可解析，不能推断 accepted。
                submission_status = "legacy_parsed"
            elif status == "success":
                # 未声明需要阶段 handoff 的普通文本/窄任务回答是合法交付。
                submission_status = "not_required"
            else:
                submission_status = "not_configured"
        accepted_handoff = bool(
            envelope is not None
            and envelope.handoff is not None
            and submission_status == "accepted"
        )
        handoff_id = (artifact.handoff_id if artifact is not None else None) or raw.get(
            "handoff_id"
        )
        handoff_validation = None
        artifact_validation = None
        if envelope is not None:
            from prismclaw.engine.subagent.core.handoff_validation import (
                validate_handoff_object,
            )

            if (
                envelope.handoff is not None
                and artifact is not None
                and expert_root is not None
                and (expert_root / "references" / "handoff-schema.json").is_file()
            ):
                task_goal = str(raw.get("task") or "")
                snapshot = raw.get("context_snapshot")
                if not task_goal and isinstance(snapshot, dict):
                    task_goal = str(snapshot.get("task_goal") or "")
                enriched, filled = apply_runtime_handoff_identity(
                    envelope.handoff,
                    agent_name=str(raw.get("agent_name") or artifact.agent_name or ""),
                    task_goal=task_goal,
                    task_id=getattr(artifact, "task_id", None) or raw.get("task_id"),
                    parent_agent=parent_agent,
                    outcome=status,
                )
                if filled:
                    envelope = envelope.model_copy(
                        update={
                            "handoff": enriched,
                            "runtime_fills": [*envelope.runtime_fills, *filled],
                        }
                    )
                    if tool_result is not None:
                        tool_result.content = [TextBlock(text=envelope.model_dump_json())]
                        if artifact is not None:
                            tool_result.subagent_envelope = artifact.model_copy(
                                update={"result_envelope": envelope}
                            )
                            artifact = tool_result.subagent_envelope

            handoff_validation = validate_handoff_object(
                envelope.handoff,
                expert_root=expert_root,
            )
            artifact_validation = validate_artifact_refs(
                envelope.artifact_refs,
                workspace_path=workspace_path,
                child_session_id=getattr(artifact, "child_session_id", None)
                if artifact is not None
                else raw.get("child_session_id"),
            )

        def identity(key: str) -> str | None:
            value = raw.get(key)
            if value is None and artifact is not None:
                value = getattr(artifact, key, None)
            return str(value) if value else None

        submitted_at = raw.get("submitted_at") or (
            artifact.submitted_at if artifact is not None else None
        )

        return SubagentResultItem(
            name=str(raw["agent_name"]),
            agent_id=identity("agent_id"),
            run_id=identity("run_id"),
            resumed_from_run_id=identity("resumed_from_run_id"),
            child_session_id=identity("child_session_id"),
            lifecycle=identity("lifecycle"),
            status=status,
            envelope=envelope,
            submission_status=submission_status,
            handoff_id=handoff_id,
            submitted_at=str(submitted_at) if submitted_at else None,
            handoff_validation=handoff_validation,
            artifact_validation=artifact_validation,
            source_evidence=list(getattr(artifact, "source_evidence", None) or [])
            if artifact is not None
            else [],
            error=raw.get("error_message")
            or (
                None
                if (
                    status == "success"
                    or (status == "break_flag" and accepted_handoff)
                    or (status == "budget_exhausted" and envelope is not None)
                )
                else status
            ),
        )

    def _aggregate_results(
        self,
        results: list[dict[str, Any]],
        call_id: str,
        *,
        context: ToolContext | None = None,
    ) -> ToolResult:
        """Return independent per-agent results without merging conclusions."""
        from prismclaw.engine.subagent.core.contract import render_result_envelope_handover
        from prismclaw.schema.content.content_types import SubagentEnvelopeArtifact

        catalog = getattr(self, "capability_catalog", None)

        def expert_root_for(raw: dict[str, Any]) -> Path | None:
            if catalog is None:
                return None
            name = str(raw.get("agent_name") or "")
            entry = catalog.get_agent_entry(name)
            return getattr(entry, "expert_root", None) if entry is not None else None

        parent_scope = getattr(context, "session_scope", None) if context is not None else None
        parent_agent = getattr(parent_scope, "lead_agent", None)
        workspace_path = getattr(context, "workspace_path", None) if context is not None else None
        items = [
            SubAgentTool._result_item(
                raw,
                expert_root=expert_root_for(raw),
                workspace_path=workspace_path,
                parent_agent=parent_agent,
            )
            for raw in results
        ]
        result_payloads = [item.model_dump(mode="python", exclude_none=True) for item in items]
        verified_artifact_paths = tuple(
            dict.fromkeys(
                str(checked["path"])
                for item in items
                for checked in ((item.artifact_validation or {}).get("checked") or [])
                if isinstance(checked, dict)
                and checked.get("exists") is True
                and isinstance(checked.get("path"), str)
                and checked["path"]
            )
        )
        delivery_facts = _build_delivery_facts(items, raw_results=results)

        if len(results) == 1:
            raw_tool_result = results[0].get("tool_result")
            if not isinstance(raw_tool_result, ToolResult):
                return error_result(call_id, items[0].error or "子代理未返回结果")
            tool_result = raw_tool_result
            item = items[0]
            handover_note = _child_artifact_location_note(item)
            notes = [
                handover_note,
                _submission_note(item),
                _partial_reason_note(item),
                _handoff_validation_note(item.handoff_validation),
                _artifact_validation_note(item.artifact_validation),
                _delivery_facts_note(delivery_facts),
            ]
            notes = [note for note in notes if note]
            if notes:
                tool_result.content = [
                    *tool_result.content,
                    *(TextBlock(text=note) for note in notes),
                ]
            artifact = tool_result.subagent_envelope or SubagentEnvelopeArtifact()
            identity = {
                key: value
                for key, value in {
                    "agent_name": item.name,
                    "agent_id": item.agent_id,
                    "run_id": item.run_id,
                    "resumed_from_run_id": item.resumed_from_run_id,
                    "child_session_id": item.child_session_id,
                    "lifecycle": results[0].get("lifecycle"),
                    "task_id": results[0].get("task_id"),
                }.items()
                if value is not None
            }
            tool_result.subagent_envelope = artifact.model_copy(
                update={
                    **identity,
                    "submission_status": item.submission_status,
                    "submission_attempts": artifact.submission_attempts,
                    "handoff_id": item.handoff_id,
                    "handoff_validation": item.handoff_validation,
                    "artifact_validation": item.artifact_validation,
                    "source_evidence": artifact.source_evidence,
                }
            )
            metadata = dict(tool_result.metadata or {})
            metadata["results"] = result_payloads
            tool_result.metadata = metadata
            control = tool_result.runtime_control or RuntimeControlArtifact()
            tool_result.runtime_control = control.model_copy(
                update={
                    "evidence_files": verified_artifact_paths,
                    "delivery_facts": delivery_facts,
                }
            )
            return tool_result

        # budget_exhausted 只有在真的交付了结果（envelope 非空）时才与 success
        # 同列；空手触顶与单代理路径一样按失败计，避免父级把空结果当答案。
        success_count = sum(
            item.status == "success"
            or (item.status == "break_flag" and item.submission_status == "accepted")
            or (item.status == "budget_exhausted" and item.envelope is not None)
            for item in items
        )
        error_count = len(items) - success_count
        readable_parts = [
            f"[{len(items)} sub-agent results: {success_count} succeeded, {error_count} failed]"
        ]
        delivery_note = _delivery_facts_note(delivery_facts)
        if delivery_note:
            readable_parts.append(delivery_note)
        for item, raw in zip(items, results, strict=True):
            readable_parts.append(f"\n--- {item.name} [{item.status}] ---")
            handover_note = _child_artifact_location_note(item)
            submission_note = _submission_note(item)
            if submission_note:
                readable_parts.append(submission_note)
            partial_note = _partial_reason_note(item)
            if partial_note:
                readable_parts.append(partial_note)
            validation_note = _handoff_validation_note(item.handoff_validation)
            if validation_note:
                readable_parts.append(validation_note)
            artifact_note = _artifact_validation_note(item.artifact_validation)
            if artifact_note:
                readable_parts.append(artifact_note)
            if item.envelope is not None:
                readable_parts.append(
                    render_result_envelope_handover(
                        item.envelope, artifact_locator=handover_note or None
                    )
                )
            else:
                if handover_note:
                    readable_parts.append(handover_note)
                text = _first_text_block_text(raw.get("tool_result"))
                readable_parts.append(text or item.error or "无结果")
        readable_text = "\n".join(readable_parts)
        if len(readable_text) > _AGGREGATE_INLINE_CHARS:
            readable_text = _render_bounded_aggregate(items, results, success_count=success_count)

        is_error = success_count == 0
        return ToolResult(
            tool_call_id=call_id,
            content=[TextBlock(text=readable_text)],
            is_error=is_error,
            error_origin="external" if is_error else None,
            runtime_control=RuntimeControlArtifact(
                evidence_files=verified_artifact_paths,
                delivery_facts=delivery_facts,
            ),
            subagent_envelope=SubagentEnvelopeArtifact(
                results=items,
                handoff_validation=(items[0].handoff_validation if len(items) == 1 else None),
                artifact_validation=(items[0].artifact_validation if len(items) == 1 else None),
            ),
            metadata={"results": result_payloads},
        )

    def _render_description(self) -> str:
        if self.capability_catalog.count_agent_entries() <= 0:
            return (
                "派生一个专门的子代理角色来委派独立自洽的任务。"
                "（当前未安装任何角色；无清单存在时，该工具会对模型隐藏。）"
            )
        background_hint = (
            "``dispatch_mode='background'`` 时立即返回 task_id，"
            "派发后不要等待，完成前不得综合其结果。"
            if self._allow_background
            or (self._collaboration is not None and self._allow_persistent_background)
            else ""
        )
        lifecycle_hint = (
            "默认 lifecycle='one_shot'，完成后关闭；lifecycle='persistent' 时保留"
            "稳定 agent_id 和独立子会话，通过 subagent_control 查询、追加消息、"
            "中断、恢复或关闭。persistent 每次只能派生一个 Agent。"
            if self._collaboration is not None
            else ""
        )
        return "派生一个专门的子代理角色来委派独立自洽的任务。" + lifecycle_hint + background_hint

    def _emit_scope_denied_audit(
        self,
        *,
        context: ToolContext,
        agent_name: str,
        owner: str,
        scope: Any,
    ) -> None:
        """流程 A 归属拒绝的结构化审计；复用 subagent audit logger，不新增事件类。"""
        try:
            payload = {
                "event": "subagent_invocation",
                "event_type": "scope_denied",
                "ts": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                "agent_name": agent_name,
                "owner": owner,
                "scope_kind": getattr(scope, "kind", None),
                "scope_owners": sorted(getattr(scope, "tool_owners", ()) or ()),
                "parent_session_id": context.session_id,
                "subagent_depth": context.subagent_depth,
            }
            self._audit.info(json.dumps(payload, separators=(",", ":"), sort_keys=False))
        except Exception:
            logger.warning("subagent.scope_denied_audit.emit_failed", exc_info=True)

    def _emit_spawn_audit(
        self,
        *,
        context: ToolContext,
        manifest: AgentManifest,
        outcome: str,
        turns: int,
        tokens_input: int,
        tokens_output: int,
        duration_seconds: float,
        model_used: str,
        execution_mode: str,
        error_message: str | None = None,
    ) -> None:
        try:
            payload: dict[str, Any] = {
                "event": "subagent_invocation",
                "event_type": "subagent_spawn",
                "ts": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                "subagent_name": manifest.name,
                "subagent_source": getattr(manifest, "source", "user"),
                "execution_mode": execution_mode,
                "parent_session_id": context.session_id,
                "subagent_depth": context.subagent_depth + 1,
                "outcome": outcome,
                "turns": turns,
                "tokens_input": tokens_input,
                "tokens_output": tokens_output,
                "duration_seconds": round(duration_seconds, 3),
                "model_used": model_used,
            }
            skill_origin = getattr(manifest, "skill_origin", None)
            if isinstance(skill_origin, str) and skill_origin:
                payload["skill_origin"] = skill_origin
            preload_skills = getattr(manifest, "preload_skills", None)
            if isinstance(preload_skills, list) and preload_skills:
                payload["preload_skills"] = [
                    item for item in preload_skills if isinstance(item, str) and item
                ]
            batch_id = context.progress_batch_id
            if batch_id is not None:
                payload["progress_batch_id"] = batch_id
            if context.user_id is not None:
                payload["user_id"] = context.user_id
            if error_message is not None:
                payload["error_message"] = error_message

            self._audit.info(json.dumps(payload, separators=(",", ":"), sort_keys=False))
        except Exception:
            logger.warning("subagent.audit.emit_failed", exc_info=True)


__all__ = ["SubAgentTool"]
