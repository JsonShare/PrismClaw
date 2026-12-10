from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from prismclaw.engine.toolkit.registry.tool_runtime import ToolContext

import contextlib
import json
import re

import yaml
from pydantic import BaseModel

from prismclaw.engine.execution.checkpoint.models import InvokedSkillState
from prismclaw.engine.execution.skills.runtime_state import coerce_active_invocation
from prismclaw.schema.agent.session import SessionContextItem, SessionContextState
from prismclaw.schema.content.subagent import (
    EvidenceRef,
    SubagentContextSnapshot,
    SubagentResultEnvelope,
)
from prismclaw.schema.shared.model_path import to_model_path


def context_snapshot_json_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "task_goal": {"type": "string"},
            "done_so_far": {
                "type": "array",
                "items": {"type": "string"},
            },
            "key_findings": {
                "type": "array",
                "items": {"type": "string"},
            },
            "constraints": {
                "type": "array",
                "items": {"type": "string"},
            },
            "open_questions": {
                "type": "array",
                "items": {"type": "string"},
            },
            "artifact_refs": {
                "type": "array",
                "items": {"type": "string"},
            },
            "active_skill_name": {"type": "string"},
            "invoked_skill_names": {
                "type": "array",
                "items": {"type": "string"},
            },
            "prior_evidence": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "source_type": {"type": "string"},
                        "source_path": {"type": "string"},
                        "source_location": {"type": "string"},
                        "quoted_text": {"type": "string"},
                        "confidence": {"type": "string"},
                        "domain_extensions": {
                            "type": "object",
                            "additionalProperties": {"type": "string"},
                        },
                    },
                },
            },
        },
        "required": ["task_goal"],
        "additionalProperties": False,
    }


def coerce_context_snapshot(
    raw_snapshot: object,
    *,
    fallback_task: str,
) -> SubagentContextSnapshot:
    if isinstance(raw_snapshot, SubagentContextSnapshot):
        return raw_snapshot
    if isinstance(raw_snapshot, dict):
        normalized = dict(raw_snapshot)
        if not normalized.get("task_goal"):
            normalized["task_goal"] = fallback_task
        return SubagentContextSnapshot.model_validate(normalized)
    raise ValueError("context snapshot must be a structured object")


def build_context_snapshot(
    *,
    task: str,
    parent_ctx: ToolContext,
    raw_snapshot: object | None = None,
) -> SubagentContextSnapshot:
    if raw_snapshot not in (None, {}):
        return coerce_context_snapshot(raw_snapshot, fallback_task=task)

    task_spec = parent_ctx.task_spec
    session_state = _resolve_session_state(parent_ctx)

    task_goal = task.strip() or (task_spec.goal if task_spec is not None else "")
    if not task_goal and session_state is not None and session_state.primary_goal:
        task_goal = session_state.primary_goal
    if not task_goal:
        task_goal = "继续执行被委派的任务。"

    findings = _active_contents(
        getattr(session_state, "facts", []),
        limit=12 if len(getattr(session_state, "facts", [])) > 6 else 6,
    )
    constraints = _dedupe(
        [
            *(_active_contents(getattr(session_state, "constraints", []), limit=6)),
            *(task_spec.constraints if task_spec is not None else []),
        ]
    )
    open_questions = _dedupe(
        _active_contents(getattr(session_state, "open_questions", []), limit=6)
    )
    done_so_far = _dedupe(
        [
            *(_prefixed_lines("Decision", getattr(session_state, "decisions", []), limit=3)),
            *(_recent_messages(session_state, limit=3)),
        ]
    )
    if not done_so_far and session_state is not None and session_state.primary_goal:
        done_so_far = [f"Parent goal: {session_state.primary_goal}"]

    artifact_refs = _dedupe(
        [
            *(_source_refs(getattr(session_state, "facts", []), limit=6)),
            *(_source_refs(getattr(session_state, "decisions", []), limit=4)),
            *(_source_refs(getattr(session_state, "open_questions", []), limit=4)),
            *(_runtime_refs(parent_ctx)),
        ]
    )
    active_skill_name = _active_skill_name(parent_ctx)
    invoked_skill_names = _invoked_skill_names(parent_ctx)
    prior_evidence = _collect_prior_evidence(session_state)

    return SubagentContextSnapshot(
        task_goal=task_goal,
        done_so_far=done_so_far,
        key_findings=findings,
        prior_evidence=prior_evidence,
        constraints=constraints,
        open_questions=open_questions,
        artifact_refs=artifact_refs,
        active_skill_name=active_skill_name,
        invoked_skill_names=invoked_skill_names,
    )


def render_context_snapshot(snapshot: SubagentContextSnapshot) -> str:
    lines = ["<context_handshake>"]
    lines.extend(_render_section("task_goal", [snapshot.task_goal]))
    lines.extend(_render_section("done_so_far", snapshot.done_so_far))
    lines.extend(_render_section("key_findings", snapshot.key_findings))
    lines.extend(_render_section("constraints", snapshot.constraints))
    lines.extend(_render_section("open_questions", snapshot.open_questions))
    lines.extend(_render_section("artifact_refs", snapshot.artifact_refs))
    if snapshot.prior_evidence:
        lines.append("<prior_evidence>")
        for ev in snapshot.prior_evidence:
            lines.append(f"- [{ev.confidence}] {ev.source_type}: {to_model_path(ev.source_path)}")
            if ev.source_location:
                lines.append(f"  location: {ev.source_location}")
            if ev.quoted_text:
                quoted_preview = ev.quoted_text[:200] + ("..." if len(ev.quoted_text) > 200 else "")
                lines.append(f"  quote: {quoted_preview}")
            # 领域扩展（泛化渲染）
            for key, value in ev.domain_extensions.items():
                lines.append(f"  {key}: {value}")
        lines.append("</prior_evidence>")
    if snapshot.active_skill_name:
        lines.extend(_render_section("active_skill_name", [snapshot.active_skill_name]))
    lines.extend(_render_section("invoked_skill_names", snapshot.invoked_skill_names))
    lines.append("</context_handshake>")
    return "\n".join(lines)


def render_task_envelope(task: str, snapshot: SubagentContextSnapshot) -> str:
    return (
        f"<task_goal>\n{task}\n</task_goal>\n\n"
        f"{render_context_snapshot(snapshot)}\n\n"
        "请利用结构化上下文握手继续执行任务，不要重新发现已经确定的状态。\n\n"
        "请只以一个 JSON 对象作为最终输出，字段包括："
        "summary、handoff、findings、decisions、open_questions、artifact_refs、"
        "recommended_next_actions、confidence_assessment。\n"
        "summary 必须是可直接汇总的自包含短摘要：优先写状态、关键事实、结论、冲突、"
        "未决项和详细产物路径，不要复制完整长表格、证据矩阵或过程日志；"
        "完整分析和长表格写入 outbox 产物或 handoff，不能只写免责声明或过程说明；"
        "findings 逐条列出实质发现；缺少的信息、需要追问的问题和无法完成的事项必须写入 "
        "open_questions；recommended_next_actions 列出可执行下一步。"
        "数组没有内容时使用 []，不得把已经给出的实质内容只留在工具调用或过程消息中。"
        "若任务或专家包另要求结构化阶段 handoff，将 handoff 作为独立的 JSON 对象填写，"
        "不要把整份 YAML/JSON 转义后塞进 summary；关键问题同时列入 open_questions。"
        "没有阶段 handoff 时省略 handoff 或填 null；不得在最终 JSON 对象之外再输出代码块。"
    )


def normalize_result_envelope_text(result: dict[str, Any] | str) -> str:
    """Normalize sub-agent success output into the stable JSON envelope contract."""
    if isinstance(result, str):
        text = result.strip()
        if not text:
            text = "子代理已结束，但未返回结论。"
        envelope = parse_subagent_result_envelope(text)
        if envelope is None:
            envelope = _wrap_plaintext_result(text)
        else:
            _promote_legacy_handoff(envelope)
        return envelope.model_dump_json()

    if "summary" in result or "handoff" in result:
        envelope = _validate_envelope_payload(result, location="object")
        if envelope is not None:
            return envelope.model_dump_json()

    summary = str(result.get("conclusion") or "").strip()
    if not summary:
        summary = "子代理已结束，但未返回结论。"
    trace_logs = result.get("trace", [])
    findings = [str(item).strip() for item in trace_logs[-5:] if str(item).strip()]
    envelope = SubagentResultEnvelope(summary=summary, findings=findings)
    return envelope.model_dump_json()


_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*\n(.*?)```", re.S | re.I)
_ENVELOPE_LIST_FIELDS = (
    "findings",
    "decisions",
    "open_questions",
    "artifact_refs",
    "recommended_next_actions",
)


def _envelope_candidates(raw_text: str) -> list[tuple[str, dict[str, Any]]]:
    """Return unambiguous JSON object candidates without repairing bad JSON."""
    text = raw_text.strip()
    if not text:
        return []
    candidates: list[tuple[str, dict[str, Any]]] = []
    try:
        parsed = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        parsed = None
    if isinstance(parsed, dict):
        candidates.append(("direct", parsed))

    blocks = _JSON_FENCE_RE.findall(text)
    if len(blocks) == 1:
        try:
            fenced = json.loads(blocks[0].strip())
        except (json.JSONDecodeError, TypeError):
            fenced = None
        if isinstance(fenced, dict) and fenced != parsed:
            candidates.append(("single_fence", fenced))
    return candidates


def _coerce_envelope_payload(
    payload: dict[str, Any],
) -> tuple[dict[str, Any], list[str]]:
    """Normalize common model shapes without discarding the whole envelope."""
    data = dict(payload)
    warnings: list[str] = []
    if "handoff" in data and data["handoff"] is not None and not isinstance(data["handoff"], dict):
        warnings.append("handoff: expected object; invalid value discarded")
        data["handoff"] = None
    for field_name in _ENVELOPE_LIST_FIELDS:
        raw = data.get(field_name)
        if raw is None:
            continue
        if not isinstance(raw, list):
            warnings.append(f"{field_name}: expected list, preserved as one text item")
            data[field_name] = [str(raw)]
            continue
        normalized: list[Any] = []
        for item in raw:
            if isinstance(item, (str, dict)):
                normalized.append(item)
            elif item is not None:
                normalized.append(str(item))
                warnings.append(f"{field_name}: non-string item converted to text")
        data[field_name] = normalized

    raw_evidence = data.get("evidence")
    if isinstance(raw_evidence, list):
        evidence: list[dict[str, Any]] = []
        for item in raw_evidence:
            candidate: object = item
            if isinstance(item, str) and item.strip():
                candidate = {"source_type": "text", "quoted_text": item}
            if not isinstance(candidate, dict):
                if item is not None:
                    warnings.append("evidence: unsupported item omitted")
                continue
            try:
                EvidenceRef.model_validate(candidate)
            except ValueError:
                warnings.append("evidence: invalid item omitted")
            else:
                evidence.append(candidate)
        data["evidence"] = evidence

    existing = data.get("parse_warnings")
    if isinstance(existing, list):
        warnings.extend(str(item) for item in existing)
    data["parse_warnings"] = list(dict.fromkeys(warnings))
    return data, warnings


def _validate_envelope_payload(
    payload: dict[str, Any],
    *,
    location: str,
) -> SubagentResultEnvelope | None:
    data, warnings = _coerce_envelope_payload(payload)
    try:
        envelope = SubagentResultEnvelope.model_validate(data)
    except ValueError:
        # Last-resort partial preservation: one malformed auxiliary field must
        # not erase summary/handoff/artifact refs. This is explicitly marked.
        preserved: dict[str, Any] = {
            "summary": data.get("summary") if isinstance(data.get("summary"), str) else "",
            "handoff": data.get("handoff") if isinstance(data.get("handoff"), dict) else None,
            "parse_warnings": [
                *warnings,
                f"{location}: full envelope validation failed; "
                "not all auxiliary fields were preserved",
            ],
        }
        raw_refs = data.get("artifact_refs")
        if isinstance(raw_refs, list):
            preserved["artifact_refs"] = [str(item) for item in raw_refs if item is not None]
        if not preserved["summary"] and preserved["handoff"] is None:
            return None
        try:
            envelope = SubagentResultEnvelope.model_validate(preserved)
        except ValueError:
            return None
    _promote_legacy_handoff(envelope)
    return envelope


def parse_subagent_result_envelope(raw_text: str) -> SubagentResultEnvelope | None:
    if not raw_text.strip():
        return None
    for location, payload in _envelope_candidates(raw_text):
        envelope = _validate_envelope_payload(payload, location=location)
        if envelope is not None:
            return envelope
    return None


_HANDOFF_ARRAY_FIELDS = frozenset(
    {
        "confirmed_facts",
        "assumptions",
        "missing_facts_or_files",
        "issues",
        "claims",
        "evidence",
        "sources",
        "analysis",
        "risks",
        "options",
        "actions",
        "next_stage_questions",
        "findings",
    }
)


def _promote_legacy_handoff(envelope: SubagentResultEnvelope) -> None:
    """兼容旧约定：summary 本身是完整 YAML/JSON handoff 时提升为对象。

    只接受整段可解析且同时含 stage/status 与阶段数组的映射；Markdown 报告、
    普通 JSON 结果和损坏的转义字符串都不会被猜测性修复。
    """
    if envelope.handoff is not None or not envelope.summary.strip():
        return
    text = envelope.summary.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if len(lines) >= 3 and lines[-1].strip() == "```":
            text = "\n".join(lines[1:-1]).strip()
    if not text:
        return
    try:
        parsed = yaml.safe_load(text)
    except yaml.YAMLError:
        return
    if not isinstance(parsed, dict):
        return
    if not isinstance(parsed.get("stage"), str) or not parsed["stage"].strip():
        return
    if not isinstance(parsed.get("status"), str) or not parsed["status"].strip():
        return
    if not any(field in parsed for field in _HANDOFF_ARRAY_FIELDS):
        return
    envelope.handoff = parsed


_HANDOFF_INLINE_CHARS = 6000
_HANDOFF_PRIORITY_KEYS = (
    "status",
    "stage",
    "protocol_version",
    "input_materials",
    "scope_checked",
    "not_executed",
    "feasibility_conclusion",
    "retrieval_status",
    "supported_choices",
    "assumption_only_parameters",
    "evidence_gaps",
    "conflicts",
    "limitations_and_conflicts",
    "open_items",
    "open_questions",
    "missing_facts_or_files",
    "next_stage_questions",
    "unverified_items",
)


def _render_handoff(
    handoff: dict[str, Any], *, inline_chars: int = _HANDOFF_INLINE_CHARS
) -> list[str]:
    """Render small handoffs verbatim; bound repetitive large matrices.

    The complete object remains in ``ToolResult.metadata.results`` and the
    persisted session. Large inline handoffs keep decision-relevant fields and
    explicitly name omitted keys instead of silently dropping the matrix.
    """
    full = json.dumps(handoff, ensure_ascii=False, indent=2, sort_keys=True)
    if len(full) <= inline_chars:
        return ["handoff:", full]

    kept: dict[str, Any] = {}
    omitted: set[str] = set()
    used = 0
    ordered_keys = (
        *[key for key in _HANDOFF_PRIORITY_KEYS if key in handoff],
        *[key for key in handoff if key not in _HANDOFF_PRIORITY_KEYS],
    )
    for key in ordered_keys:
        if key in kept or key in omitted:
            continue
        value_text = json.dumps(handoff[key], ensure_ascii=False, indent=2)
        if used + len(value_text) > inline_chars:
            omitted.add(key)
            continue
        kept[key] = handoff[key]
        used += len(value_text)
    rendered = json.dumps(kept, ensure_ascii=False, indent=2, sort_keys=True)
    return [
        f"handoff_summary（完整 handoff {len(full)} 字符；以下为关键字段）:",
        rendered,
        "handoff_omitted_keys:",
        json.dumps(sorted(omitted), ensure_ascii=False),
        "完整 handoff 未在本条展开；可读取成员 outbox 详细产物，"
        "或在确有必要时读取本工具结果的完整归档。",
    ]


def render_result_envelope_handover(
    envelope: SubagentResultEnvelope,
    *,
    artifact_locator: str | None = None,
) -> str:
    lines = ["[subagent_result]"]
    lines.append("summary:")
    lines.append(envelope.summary.strip() or "(empty)")
    if artifact_locator:
        lines.append(artifact_locator)
    if envelope.parse_warnings:
        lines.append("parse_warnings:")
        lines.extend(f"- {warning}" for warning in envelope.parse_warnings[:8])
    if envelope.runtime_fills:
        lines.append("runtime_fills: " + ", ".join(envelope.runtime_fills))
    if envelope.handoff is not None:
        lines.extend(_render_handoff(envelope.handoff, inline_chars=3500))
    for section_name, values in (
        ("findings", envelope.findings),
        ("decisions", envelope.decisions),
        ("open_questions", envelope.open_questions),
        ("artifact_refs", envelope.artifact_refs),
        ("recommended_next_actions", envelope.recommended_next_actions),
    ):
        if not values:
            continue
        lines.append(f"{section_name}:")
        # Every finding/open question can be the only signal of a failed or
        # blocked member. Preserve all entries; only bound individual verbosity.
        for value in values:
            text = (
                json.dumps(value, ensure_ascii=False, sort_keys=True)
                if isinstance(value, dict)
                else str(value)
            )
            if len(text) > 800:
                text = text[:797] + "..."
            lines.append(f"- {text}")
    if envelope.evidence:
        lines.append("evidence:")
        for ev in envelope.evidence:
            source_path = to_model_path(ev.source_path)
            if len(source_path) > 300:
                source_path = source_path[:297] + "..."
            ev_line = f"- [{ev.confidence}] {ev.source_type}: {source_path}"
            if ev.source_location:
                ev_line += f" ({ev.source_location[:120]})"
            for key, value in ev.domain_extensions.items():
                extension = str(value)
                if len(extension) > 200:
                    extension = extension[:197] + "..."
                ev_line += f" [{key}={extension}]"
            lines.append(ev_line)
    if envelope.confidence_assessment:
        confidence = envelope.confidence_assessment
        try:
            structured = json.loads(confidence)
        except (TypeError, ValueError):
            structured = None
        if isinstance(structured, dict):
            overall = structured.get("overall_confidence") or structured.get("level")
            rationale = structured.get("rationale") or structured.get("reason")
            confidence = (
                "; ".join(str(part) for part in (overall, rationale) if part) or confidence[:1000]
            )
        lines.append(f"confidence: {confidence[:1200]}")
    lines.append("[/subagent_result]")
    return "\n".join(lines)


def _render_section(name: str, values: list[str]) -> list[str]:
    if not values:
        return []
    lines = [f"<{name}>"]
    for value in values:
        lines.append(f"- {value}")
    lines.append(f"</{name}>")
    return lines


def _coerce_model[T: BaseModel](raw: object, model_type: type[T]) -> T | None:
    if isinstance(raw, model_type):
        return raw
    if isinstance(raw, dict):
        try:
            return model_type.model_validate(raw)
        except Exception:
            return None
    return None


def _resolve_session_state(parent_ctx: ToolContext) -> SessionContextState | None:
    state = _coerce_model(parent_ctx.session_state, SessionContextState)
    if state is not None:
        return state
    engine = parent_ctx.context_engine
    getter = getattr(engine, "get_session_state", None)
    if not callable(getter):
        return None
    try:
        resolved = getter(parent_ctx.session_id)
    except Exception:
        return None
    return _coerce_model(resolved, SessionContextState)


def _active_contents(items: list[SessionContextItem], *, limit: int) -> list[str]:
    values: list[str] = []
    for item in items:
        if getattr(item, "status", "active") != "active":
            continue
        content = str(getattr(item, "content", "") or "").strip()
        if not content:
            continue
        values.append(content)
        if len(values) >= limit:
            break
    return values


def _prefixed_lines(prefix: str, items: list[SessionContextItem], *, limit: int) -> list[str]:
    return [f"{prefix}: {value}" for value in _active_contents(items, limit=limit)]


def _recent_messages(state: SessionContextState | None, *, limit: int) -> list[str]:
    if state is None:
        return []
    values = [str(item).strip() for item in state.recent_messages if str(item).strip()]
    return values[-limit:]


def _source_refs(items: list[SessionContextItem], *, limit: int) -> list[str]:
    refs: list[str] = []
    for item in items:
        if getattr(item, "status", "active") != "active":
            continue
        for ref in getattr(item, "source_refs", []):
            if isinstance(ref, str) and ref.strip():
                refs.append(ref.strip())
                if len(refs) >= limit:
                    return refs
    return refs


def _runtime_refs(ctx: ToolContext) -> list[str]:
    refs: list[str] = []
    task_id = ctx.task_id
    request_id = ctx.request_id
    if isinstance(task_id, str) and task_id:
        refs.append(f"task:{task_id}")
    if isinstance(request_id, str) and request_id:
        refs.append(f"request:{request_id}")
    for raw in ctx.decision_ledger_tail:
        if isinstance(raw, str) and raw:
            refs.append(f"ledger:{raw}")
    return refs


def _active_skill_name(ctx: ToolContext) -> str | None:
    active = coerce_active_invocation(ctx.invoked_skill_state)
    return active.skill_name.strip() if active is not None else None


def _invoked_skill_names(ctx: ToolContext) -> list[str]:
    raw_state = ctx.invoked_skill_state
    if not isinstance(raw_state, dict):
        return []
    try:
        state = InvokedSkillState.model_validate(raw_state)
    except ValueError:
        return []
    names = [record.identity.name for record in state.records]
    if state.active_invocation is not None:
        names.append(state.active_invocation.skill_name)
    return _dedupe(names)


def _dedupe(values: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for raw in values:
        value = str(raw).strip()
        if not value or value in seen:
            continue
        seen.add(value)
        result.append(value)
    return result


def _wrap_plaintext_result(text: str) -> SubagentResultEnvelope:
    sections: dict[str, list[str]] = {
        "findings": [],
        "decisions": [],
        "open_questions": [],
        "artifact_refs": [],
        "recommended_next_actions": [],
    }
    heading_map = {
        "findings": "findings",
        "finding": "findings",
        "decisions": "decisions",
        "decision": "decisions",
        "open_questions": "open_questions",
        "open_question": "open_questions",
        "questions": "open_questions",
        "question": "open_questions",
        "artifact_refs": "artifact_refs",
        "artifacts": "artifact_refs",
        "artifact": "artifact_refs",
        "recommended_next_actions": "recommended_next_actions",
        "next_actions": "recommended_next_actions",
        "next action": "recommended_next_actions",
        "next actions": "recommended_next_actions",
    }
    summary_lines: list[str] = []
    active_section: str | None = None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            if active_section is None:
                summary_lines.append("")
            continue
        normalized = line.rstrip(":").lower().replace(" ", "_")
        if normalized in heading_map:
            active_section = heading_map[normalized]
            continue
        if active_section is not None and line.startswith(("- ", "* ")):
            value = line[2:].strip()
            if value:
                sections[active_section].append(value)
            continue
        if active_section is None:
            summary_lines.append(line)
            continue
        sections[active_section].append(line)
    summary = "\n".join(part for part in summary_lines if part != "").strip()
    if not summary:
        summary = text
    return SubagentResultEnvelope(summary=summary, **sections)


def _collect_prior_evidence(session_state: SessionContextState | None) -> list[EvidenceRef]:
    """从 SessionContextState 中提取前轮证据"""
    raw_evidence = getattr(session_state, "evidence", [])
    if not raw_evidence:
        return []
    items: list[EvidenceRef] = []
    for e in raw_evidence[:20]:
        if isinstance(e, EvidenceRef):
            items.append(e)
        elif isinstance(e, dict):
            with contextlib.suppress(Exception):
                items.append(EvidenceRef.model_validate(e))
    return items
