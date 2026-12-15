from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import TYPE_CHECKING

from prismclaw.engine.context.projection_models import ProjectionMessageSet
from prismclaw.engine.execution.checkpoint.models import InvokedSkillState
from prismclaw.schema.agent.session import ProjectionInputMessage, SystemReminderProjection
from prismclaw.schema.session.projection import SessionProjectionEngine
from prismclaw.schema.session.types import SessionTree

if TYPE_CHECKING:
    from prismclaw.engine.execution.loop.deps import AgentRunnerDeps
    from prismclaw.engine.execution.query.state import (
        QueryLoopState,
        QueryRuntimeContext,
    )
    from prismclaw.engine.state.tool_loop_state import ToolLoopState
    from prismclaw.engine.toolkit.registry.tool_runtime import ToolContext
    from prismclaw.schema.agent.types import RunRequest


# [Phase 0' Decoupled Trajectory] — capture layer 0.5 and layer ① at the
# projector single call-site.  The capture constructs bus events and
# publishes to the core-owned SessionBus (NOT trajectory-owned aggregator).
#
# CRITICAL ARCHITECTURE:
#   - Core code imports ONLY `prismclaw.engine.bus.current_bus` and
#     `prismclaw.engine.bus_events.*`.  Never imports trajectory.*.
#   - Trajectory audit is a DOWNSTREAM subscriber (TrajectoryAuditService)
#     that registers itself on the bus via core.bus.  It can be completely
#     disabled / uninstalled without touching ONE line of core code here.
#   - publish() NEVER raises (SessionBus swallows all handler exceptions),
#     so a broken trajectory subscriber can't break the agent loop.
#
# Compare to v1.0 which called `from prismclaw.engine.trajectory import
# current_aggregator` inside every capture site (coupled, invasive).
def _trajectory_capture_projector(
    tree: object,
    source_messages: Sequence[object],
    appended_messages: Sequence[object] | None = None,
) -> None:
    try:
        from prismclaw.engine.trajectory.bus import current_bus
        from prismclaw.engine.trajectory.bus_events import (
            ProjectorInputDone,
            ProjectorOutputDone,
        )
        from prismclaw.engine.utils.summarize import (
            summarize_messages,
            summarize_tree_order,
        )

        bus = current_bus()
        if bus is None or bus._is_noop:
            # Fast path — bus was never initialised (feature off or CLI).
            return

        # Fetch the iteration identity from the trajectory runtime ctx.
        # Outside a runner loop there is no identity to attribute events
        # to — skip publishing entirely (the bus is per-session, a fake
        # session_id event would only be dropped downstream).
        from prismclaw.engine.trajectory.bus_context import current_runtime  # noqa: PLC0415

        _rt = current_runtime()
        if _rt is None:
            return
        sid, turn_counter, iteration = _rt.session_id, _rt.turn, _rt.iteration

        # Layer 0.5: tree.order entries BEFORE MessageProjector ran
        order_entries = list(getattr(tree, "order", ()) or [])
        order_count, entry_types, head_seq, tail_seq, tail_types = summarize_tree_order(
            order_entries
        )
        bus.publish(
            ProjectorInputDone(
                session_id=sid,
                turn_counter=turn_counter,
                iteration=iteration,
                order_count=order_count,
                order_entry_types=entry_types,
                order_head_seq=head_seq,
                order_tail_seq=tail_seq,
                order_tail_types=tail_types,
            )
        )

        # Layer ① projector output messages
        msg_count, roles, head_summ, tail_summ = summarize_messages(source_messages)
        # Surface the count of messages that will be injected
        # downstream via `appended_messages_override`. The projector's
        # msg_count is the tree's history branch only — on a fresh turn
        # with empty history this is 0, but the LLM still receives 1+
        # appended messages. Without this field the panel misleadingly
        # shows "Layer ① = 0 messages" while Layers ②/③/④ show 1+.
        _appended_count = len(list(appended_messages or []))

        # extract actual content previews so the panel can
        # show WHAT the user asked and WHAT tools returned, not just
        # "[user] xxx[:80]" snippets.
        #   user_message_preview = last role='user' message text (500 chars)
        #   tool_results_preview  = each role='tool' message text (200 chars)
        _user_preview: str | None = None
        _tool_previews: list[str] = []
        try:
            _all_msgs = list(source_messages or []) + list(appended_messages or [])
            for _m in _all_msgs:
                if not isinstance(_m, dict):
                    continue
                _r = str(_m.get("role") or "")
                _c = _m.get("content")
                if isinstance(_c, list):
                    _c_str = " ".join(
                        str(getattr(_b, "text", "") or _b if not isinstance(_b, str) else _b)
                        for _b in _c
                    )[:200]
                elif isinstance(_c, str):
                    _c_str = _c
                elif _c is None:
                    _c_str = ""
                else:
                    _c_str = str(_c)
                if _r == "user" and _c_str:
                    _user_preview = _c_str[:500]
                elif _r == "tool" and _c_str:
                    _tool_previews.append(_c_str[:200])
        except Exception:
            _user_preview = None
            _tool_previews = []

        bus.publish(
            ProjectorOutputDone(
                session_id=sid,
                turn_counter=turn_counter,
                iteration=iteration,
                msg_count=msg_count,
                msg_roles=roles,
                head=head_summ,
                tail=tail_summ,
                appended_msg_count=_appended_count,
                user_message_preview=_user_preview,
                tool_results_preview=tuple(_tool_previews),
            )
        )
    except Exception:
        # 🛡️ Never break baseline build — trajectory is diagnostic-only.
        pass


def _build_query_runtime_context(
    *,
    request: RunRequest,
    deps: AgentRunnerDeps,
    tool_ctx: ToolContext,
    effective_model: str,
    attachment_guidance: str | None,
) -> QueryRuntimeContext:
    from prismclaw.engine.execution.query.state import QueryRuntimeContext

    return QueryRuntimeContext(
        query_source="runner",
        capability_snapshot=deps.capability_catalog,
        tool_context=tool_ctx,
        app_context={
            "session_id": request.session_id,
            "workspace_id": request.workspace_id,
            "agent_id": request.agent_id,
            "request_id": request.request_id,
        },
        budget_policy=deps.config.context.budget,
        model_context={
            "effective_model": effective_model,
            "attachment_guidance": attachment_guidance,
        },
        session_hooks=deps.hooks,
    )


def _message_text(message: ProjectionInputMessage) -> str:
    if isinstance(message, SystemReminderProjection):
        return (message.text or "").strip()
    content = message.get("content")
    return content.strip() if isinstance(content, str) else ""


def _active_skill_instruction_messages(
    tool_ctx: ToolContext,
    existing_messages: Iterable[ProjectionInputMessage],
) -> list[SystemReminderProjection]:
    """Replay active skill instructions into every LLM iteration.

    Startup activation travels through the one-shot pending-message queue;
    model-driven activation uses pending meta messages, but that queue is not
    reconstructed from the durable invocation state after restore. The full
    instruction is not a session-tree message in either case. Replaying the
    current records makes the skill directory and workflow survive later tool
    batches and restoration. Only records matching the current active identities
    are replayed; exact-text dedupe avoids duplicating an instruction already
    present in another channel.
    """
    raw_state = getattr(tool_ctx, "invoked_skill_state", None)
    if raw_state is None:
        return []
    try:
        state = InvokedSkillState.model_validate(raw_state)
    except ValueError:
        return []
    active = state.active_invocation
    if active is None or not active.is_active:
        return []

    active_identities = {
        (identity.name, identity.expert_name) for identity in active.identities
    }
    known_texts = {
        text for message in existing_messages if (text := _message_text(message))
    }
    replayed: list[SystemReminderProjection] = []
    for record in state.records:
        identity_key = (record.identity.name, record.identity.expert_name)
        instruction = record.rendered_prompt_fragment.strip()
        if identity_key not in active_identities or not instruction:
            continue
        if instruction in known_texts:
            continue
        known_texts.add(instruction)
        replayed.append(SystemReminderProjection.text_reminder(instruction))
    return replayed


def _build_source_query_loop_state(
    *,
    tree: SessionTree,
    request: RunRequest,
    deps: AgentRunnerDeps,
    tool_ctx: ToolContext,
    effective_model: str,
    attachment_guidance: str | None,
    tool_loop_state: ToolLoopState | None,
    pending_meta_messages: list[ProjectionInputMessage] | None,
    appended_messages_override: list[ProjectionInputMessage] | None,
) -> QueryLoopState:
    from prismclaw.engine.execution.query.builder import build_query_loop_state

    engine = SessionProjectionEngine(tree)
    source_messages = engine.messages.build_runtime_messages()
    source_meta_messages: list[ProjectionInputMessage] = list(
        engine.messages.build_runtime_meta_messages() or []
    )

    # ⚓ [Phase 0' Trajectory] layer 0.5 + layer ① capture (single call-site).
    # Must run AFTER source_messages computed, BEFORE source_message_set is
    # copied — otherwise appended_messages_override mutations would leak into
    # projector snapshot (those are Layer ② assemble entries, not projector).
    #
    # Pass `appended_messages_override` so the projector snapshot can
    # surface appended_msg_count (the count of messages injected downstream
    # via the override path). The projector's msg_count itself stays strict
    # (= tree.build_runtime_messages() output), but appended_msg_count lets
    # the panel show "history=0 + appended=N → total N" instead of a
    # misleading "Layer ① = 0 messages".
    _trajectory_capture_projector(
        tree,
        source_messages,
        appended_messages=appended_messages_override,
    )

    if pending_meta_messages is not None:
        source_meta_messages.extend(pending_meta_messages)
    source_meta_messages.extend(
        _active_skill_instruction_messages(
            tool_ctx,
            (*source_meta_messages, *(appended_messages_override or ())),
        )
    )
    source_message_set = ProjectionMessageSet(
        messages=source_messages,
        meta_messages=source_meta_messages,
        appended_messages=list(appended_messages_override or []),
    )
    return build_query_loop_state(
        source_messages=source_message_set,
        runtime_context=_build_query_runtime_context(
            request=request,
            deps=deps,
            tool_ctx=tool_ctx,
            effective_model=effective_model,
            attachment_guidance=attachment_guidance,
        ),
        tool_loop_state=tool_loop_state,
        attachment_state={"attachment_guidance": attachment_guidance}
        if attachment_guidance is not None
        else None,
    )
