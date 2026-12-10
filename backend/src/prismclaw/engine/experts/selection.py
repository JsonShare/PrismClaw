from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Literal, TypedDict

from prismclaw.engine.experts.codes import ExpertError, ExpertErrorCode
from prismclaw.engine.experts.loading.load_result import ExpertPackage
from prismclaw.engine.experts.registry.expert_registry import ExpertRegistry
from prismclaw.engine.experts.scope import build_session_scope
from prismclaw.engine.trajectory.bus import current_bus
from prismclaw.engine.trajectory.bus_events import (
    ExpertCancelled,
    ExpertStateChanged,
    ExpertUnavailable,
)
from prismclaw.infra.config.capability_policy import CapabilityPolicyRegistry
from prismclaw.infra.environment_catalog import EnvironmentCatalog
from prismclaw.schema.agent.session import MessageEntry, SessionHeader
from prismclaw.schema.session.event_logger import SessionEventLogger
from prismclaw.schema.session.types import SessionTree
from prismclaw.schema.storage.storage_types import SessionStore

logger = logging.getLogger(__name__)
_event_logger = SessionEventLogger()


class ExpertState(TypedDict):
    expert_id: str | None
    source: str | None
    selected_skill_ids: list[str]
    # 会话选中的专家此刻能否生效；None 表示可用或未选专家。
    # 与 run 早退使用同一组错误码，前端据此禁用输入框。
    unavailable_reason: str | None


async def select_session_expert(
    session_id: str,
    expert_id: str | None,
    *,
    session_store: SessionStore,
    expert_registry: ExpertRegistry,
    capability_policy_registry: CapabilityPolicyRegistry,
) -> ExpertState:
    if expert_id is None:
        tree = await _load_session(session_id, session_store)
        header = tree.header
        cancelled_expert_id = header.expert_id or header.last_user_prompt_expert_selection
        header_update: dict[str, object] = {
            "expert_id": None,
            "expert_runtime_identity": None,
            "expert_activation_source": "user",
            "expert_recommend_opt_out": True,
            "expert_recommend_skip_count": 0,
        }
        if header.expert_id:
            header_update["last_user_prompt_expert_selection"] = header.expert_id
        reason = "expert_cancellation"
        expert = None
        kind = None
    else:
        requested_id = expert_id.strip()
        expert = expert_registry.get(requested_id)
        if expert is None:
            code = (
                ExpertErrorCode.EXPERT_UNAVAILABLE
                if _is_listed_but_unavailable(expert_registry, requested_id)
                else ExpertErrorCode.EXPERT_NOT_FOUND
            )
            message = (
                "Expert is listed but unavailable."
                if code == ExpertErrorCode.EXPERT_UNAVAILABLE
                else f"Expert {requested_id!r} is not deployed."
            )
            if code == ExpertErrorCode.EXPERT_UNAVAILABLE:
                tree = await _load_session(session_id, session_store)
                turn = _current_turn(tree)
                current_bus().publish(
                    ExpertUnavailable(
                        session_id=session_id,
                        expert_id=requested_id,
                        code=code,
                        source="user",
                        reason="expert_selection",
                        turn=turn,
                    )
                )
                logger.info(
                    "expert_unavailable",
                    extra={
                        "audit": {
                            "session_id": session_id,
                            "expert_id": requested_id,
                            "source": "user",
                            "reason": "expert_selection",
                            "turn": turn,
                        }
                    },
                )
            raise ExpertError(code, message, {"expert_id": requested_id})
        kind = _expert_kind(expert)
        if not capability_policy_registry.is_enabled(kind, expert.name):
            raise ExpertError(
                ExpertErrorCode.MODULE_DISABLED,
                f"Expert {expert.name!r} is disabled.",
                {"expert_id": expert.name},
            )
        tree = await _load_session(session_id, session_store)
        header = tree.header
        header_update = {
            "expert_id": expert.name,
            "expert_runtime_identity": expert.name,
            "last_user_prompt_expert_selection": expert.name,
            "expert_activation_source": "user",
            "expert_recommend_opt_out": False,
            "expert_recommend_skip_count": 0,
        }
        reason = "expert_selection"
        cancelled_expert_id = None

    if all(getattr(header, key) == value for key, value in header_update.items()):
        return _expert_state(header, expert_registry, capability_policy_registry)

    committed = await session_store.commit_events(
        [
            _event_logger.request_header(
                session_id,
                header_update,
                reason=reason,
            )
        ]
    )
    updated_header = (await _load_session(session_id, session_store)).header
    turn = _current_turn(tree)
    _publish_state_change(
        session_id=session_id,
        revision=committed[0].seq,
        header=header.model_copy(update=header_update),
        expert=expert,
        kind=kind,
        cancelled_expert_id=cancelled_expert_id,
        reason=reason,
        turn=turn,
    )
    _write_audit(
        session_id=session_id,
        previous_expert_id=header.expert_id,
        expert_id=expert.name if expert is not None else cancelled_expert_id,
        cancelled=expert is None,
        reason=reason,
        turn=turn,
    )
    return _expert_state(updated_header, expert_registry, capability_policy_registry)


async def record_expert_gate_outcome(
    session_id: str,
    *,
    session_store: SessionStore,
    decision: Literal["gated", "skipped", "opt_out", "timeout"],
) -> None:
    """门控计数与 pending 标记的唯一写入口；不处理专家选中态。

    ``timeout`` 是服务端到点自动放行：只清 pending，不改动任何计数——超时是用户
    没表态，不是拒绝。把它记成 ``skipped`` 会让 ``expert_recommend_skip_count``
    在两次走神后触顶（``should_attempt`` 的 >=2 阈值），静默永久关闭推荐。
    """
    tree = await _load_session(session_id, session_store)
    pending = [
        entry
        for entry_id in tree.order
        if isinstance(entry := tree.entries.get(entry_id), MessageEntry)
        and entry.pending_expert_gate
    ]
    header_update: dict[str, object] = {}
    if decision == "skipped":
        header_update["expert_recommend_skip_count"] = (
            tree.header.expert_recommend_skip_count + 1
        )
    elif decision == "opt_out":
        header_update["expert_recommend_opt_out"] = True

    events = []
    for entry in pending:
        if decision == "gated" and entry is pending[-1]:
            continue
        entry.pending_expert_gate = False
        events.append(_event_logger.entry_updated(session_id, entry, leaf_id=entry.id))
    for key, value in header_update.items():
        setattr(tree.header, key, value)
    if header_update:
        events.append(
            _event_logger.request_header(
                session_id, header_update, reason=f"expert_gate_{decision}"
            )
        )
    if not events:
        return
    await session_store.commit_events(events)


async def get_session_expert_state(
    session_id: str,
    *,
    session_store: SessionStore,
    expert_registry: ExpertRegistry,
    capability_policy_registry: CapabilityPolicyRegistry,
) -> ExpertState:
    tree = await _load_session(session_id, session_store)
    return _expert_state(tree.header, expert_registry, capability_policy_registry)


def _expert_state(
    header: SessionHeader,
    expert_registry: ExpertRegistry,
    capability_policy_registry: CapabilityPolicyRegistry,
) -> ExpertState:
    catalog = EnvironmentCatalog(
        expert_registry=expert_registry,
        capability_policy_registry=capability_policy_registry,
    ).snapshot()
    scope = build_session_scope(header, catalog)
    return {
        "expert_id": header.expert_id,
        "source": header.expert_activation_source,
        "selected_skill_ids": list(header.selected_skill_ids),
        "unavailable_reason": (
            scope.reject.code.value if scope.reject is not None else None
        ),
    }


async def _load_session(session_id: str, session_store: SessionStore) -> SessionTree:
    tree = await session_store.load(session_id)
    if tree is None:
        raise LookupError(f"Session {session_id!r} not found.")
    return tree


def _current_turn(tree: SessionTree) -> int:
    user_messages = sum(
        1
        for entry_id in tree.order
        if (entry := tree.entries.get(entry_id)) is not None
        and getattr(entry, "role", None) == "user"
    )
    return max(1, user_messages)


def _is_listed_but_unavailable(registry: ExpertRegistry, expert_id: str) -> bool:
    return registry.issue_for(expert_id) is not None


def _expert_kind(expert: ExpertPackage) -> Literal["expert", "team"]:
    manifest = expert.manifest
    return "team" if manifest is not None and manifest.expert_type == "team" else "expert"


def _publish_state_change(
    *,
    session_id: str,
    revision: int,
    header: SessionHeader,
    expert: ExpertPackage | None,
    kind: Literal["expert", "team"] | None,
    cancelled_expert_id: str | None,
    reason: str,
    turn: int,
) -> None:
    now = datetime.now(UTC).isoformat()
    bus = current_bus()
    bus.publish(
        ExpertStateChanged(
            session_id=session_id,
            revision=revision,
            state="active" if expert is not None else "none",
            expert_id=expert.name if expert is not None else None,
            expert_type="team" if kind == "team" else "agent" if kind == "expert" else None,
            source="user",
            updated_at=now,
            reason=reason,
            turn=turn,
        )
    )
    if expert is None and cancelled_expert_id:
        bus.publish(
            ExpertCancelled(
                session_id=session_id,
                expert_id=cancelled_expert_id,
                source="user",
                reason=reason,
                turn=turn,
            )
        )


def _write_audit(
    *,
    session_id: str,
    previous_expert_id: str | None,
    expert_id: str | None,
    cancelled: bool,
    reason: str,
    turn: int,
) -> None:
    if cancelled:
        logger.info(
            "expert_cancelled",
            extra={
                "audit": {
                    "session_id": session_id,
                    "expert_id": expert_id,
                    "source": "user",
                    "reason": reason,
                    "turn": turn,
                }
            },
        )
        return
    logger.info(
        "expert_switch",
        extra={
            "audit": {
                "session_id": session_id,
                "expert_id": expert_id,
                "source": "user",
                "reason": reason,
                "turn": turn,
                "from": previous_expert_id,
                "to": expert_id,
            }
        },
    )


__all__ = [
    "ExpertState",
    "get_session_expert_state",
    "record_expert_gate_outcome",
    "select_session_expert",
]
