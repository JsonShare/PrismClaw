"""Latest-by-execution projection for real subagent delivery facts.

The evidence ledger is append-only.  A member may be retried, and a persistent
agent may receive several tasks under the same root run.  Consumers must not
OR every historical wait/block flag, nor treat separate one-shot executions
of the same role as one task.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import Any

from prismclaw.schema.agent.task_runtime import EvidenceRecord

MemberFact = dict[str, Any]


def _identity(member: Mapping[str, Any], *keys: str) -> str:
    for key in keys:
        value = member.get(key)
        if value not in (None, ""):
            return str(value)
    return ""


def execution_identity(member: Mapping[str, Any]) -> str:
    """Return the identity whose newest result governs current state.

    Persistent agents have one stable agent id across follow-up task ids.
    One-shot executions are independent even when they use the same package
    member name, so task/run identity takes precedence.  Legacy records without
    lifecycle are conservatively treated as independent executions.
    """

    lifecycle = member.get("lifecycle")
    if lifecycle == "persistent":
        identity = _identity(member, "agent_id", "agent_name", "run_id", "task_id")
        return f"persistent:{identity}" if identity else ""
    identity = _identity(member, "task_id", "run_id", "child_session_id", "agent_id")
    return f"execution:{identity}" if identity else ""


def _submitted_at_epoch_ms(value: object) -> int | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return int(parsed.timestamp() * 1000)


def latest_member_facts(records: Iterable[EvidenceRecord]) -> list[MemberFact]:
    """Project each real execution unit to its latest aggregated member fact.

    ``records`` must already be scoped to the root task/run/session.  Evidence
    order is the append order and is the tie-breaker when timestamps are equal
    or missing.  The returned dictionaries are copies; source records are not
    mutated.
    """

    latest: dict[str, tuple[tuple[int, int, int], MemberFact]] = {}
    fallback: list[tuple[tuple[int, int, int], MemberFact]] = []
    sequence = 0
    for record in records:
        is_member_result = record.origin == "subagent"
        is_root_control = (
            record.origin == "main" and record.tool_name == "subagent_control"
        )
        if not (is_member_result or is_root_control):
            continue
        if not isinstance(record.delivery_facts, dict):
            continue
        members = record.delivery_facts.get("members")
        if not isinstance(members, list):
            continue
        dict_members = [item for item in members if isinstance(item, dict)]
        if len(dict_members) == 1:
            only = dict_members[0]
            raw_questions = record.delivery_facts.get("open_questions")
            if "open_questions" not in only and isinstance(raw_questions, list):
                only["open_questions"] = raw_questions[:10]
            raw_reasons = record.delivery_facts.get("partial_reasons")
            if "partial_reason" not in only and isinstance(raw_reasons, list):
                reasons = [str(reason) for reason in raw_reasons if reason]
                if reasons:
                    only["partial_reason"] = "；".join(reasons[:20])[:1000]
        for raw_member in dict_members:
            sequence += 1
            member = dict(raw_member)
            member["evidence_id"] = record.evidence_id
            submitted_ms = _submitted_at_epoch_ms(member.get("submitted_at"))
            event_ms = (
                submitted_ms if submitted_ms is not None else record.created_at_epoch_ms
            )
            order = (event_ms, record.created_at_epoch_ms, sequence)
            identity = execution_identity(member)
            if not identity:
                fallback.append((order, member))
                continue
            previous = latest.get(identity)
            if previous is None or order >= previous[0]:
                latest[identity] = (order, member)
    ordered = sorted(latest.values(), key=lambda item: item[0])
    ordered.extend(fallback)
    return [member for _order, member in ordered]


def accepted_handoff_status(member: Mapping[str, Any]) -> str:
    if member.get("submission_status") != "accepted":
        return ""
    return str(member.get("handoff_status") or "")


def _global_wait(member: Mapping[str, Any]) -> bool:
    """Whether a member wait blocks the whole root task.

    A wait without explicit affected outputs fails closed as a global block.
    New handoffs must scope blocking to concrete outputs; scoped waits are
    disclosed in the manifest but do not stop unrelated work.
    """

    affected = member.get("affected_outputs")
    return not isinstance(affected, list) or not affected


def aggregate_wait_state(members: Iterable[Mapping[str, Any]]) -> str | None:
    """Return a root-level wait only for an unscoped/global member block."""

    statuses = {
        accepted_handoff_status(member)
        for member in members
        if _global_wait(member)
    }
    if statuses & {"needs_user_input", "needs_input"}:
        return "needs_user_input"
    if statuses & {"blocked", "cannot_proceed"}:
        return "blocked"
    return None


__all__ = [
    "accepted_handoff_status",
    "aggregate_wait_state",
    "execution_identity",
    "latest_member_facts",
]
