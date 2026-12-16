from __future__ import annotations

from typing import TYPE_CHECKING

from prismclaw.engine.compression.retention import retain_durable_static_sections
from prismclaw.engine.toolkit.registry.tool_runtime import ToolContext
from prismclaw.schema.services.skills import SkillInvocationState

if TYPE_CHECKING:
    # 类型注解所需，runtime 通过 ports 访问。
    from prismclaw.engine.compression.ports import ContextRuntimePorts
    from prismclaw.engine.execution.checkpoint import RunSnapshot
    from prismclaw.schema.agent.types import RunRequest
    from prismclaw.schema.session import SessionTree
    from prismclaw.schema.storage.persistence_types import RunSnapshotStore
    from prismclaw.schema.storage.storage_types import SessionStore


def project_preservation_runtime(
    *,
    request: RunRequest,
    snapshot: RunSnapshot,
    tool_ctx: ToolContext,
) -> None:
    system_prompt_sections_payload = snapshot.system_prompt_sections.model_dump(mode="json")
    invoked_skill_state_payload = snapshot.invoked_skill_state.model_dump(mode="json")
    tool_ctx.system_prompt_sections = system_prompt_sections_payload
    tool_ctx.invoked_skill_state = invoked_skill_state_payload
    active_invocation = snapshot.invoked_skill_state.active_invocation
    # BashTool reads this scalar for cache/runtime names. Keep it in sync with
    # the canonical invocation projection; otherwise every post-activation
    # shell falls back to ``_default`` even when a skill is active.
    tool_ctx.active_skill_name = (
        active_invocation.skill_name
        if active_invocation is not None and active_invocation.is_active
        else None
    )


def project_active_skill_invocation(
    *,
    request: RunRequest,
    snapshot: RunSnapshot,
    tool_ctx: ToolContext,
    skill_invocation: SkillInvocationState | None,
) -> None:
    snapshot.invoked_skill_state.active_invocation = skill_invocation
    project_preservation_runtime(
        request=request,
        snapshot=snapshot,
        tool_ctx=tool_ctx,
    )


async def cleanup_preservation_runtime_on_terminal_exit(
    *,
    session_store: SessionStore | None,
    run_snapshot_store: RunSnapshotStore | None,
    request: RunRequest,
    tree: SessionTree | None,
    snapshot: RunSnapshot | None,
    tool_ctx: ToolContext | None,
    ports: ContextRuntimePorts,
) -> SkillInvocationState | None:
    if snapshot is None or tool_ctx is None:
        return None

    cleaned_sections = retain_durable_static_sections(snapshot.system_prompt_sections)
    cleaned_skills = snapshot.invoked_skill_state.retain_durable_records()
    changed = (
        cleaned_sections != snapshot.system_prompt_sections
        or cleaned_skills != snapshot.invoked_skill_state
    )
    snapshot.system_prompt_sections = cleaned_sections
    snapshot.invoked_skill_state = cleaned_skills
    cleaned_invocation = snapshot.invoked_skill_state.active_invocation

    project_active_skill_invocation(
        request=request,
        snapshot=snapshot,
        tool_ctx=tool_ctx,
        skill_invocation=cleaned_invocation,
    )

    if not changed or session_store is None or tree is None:
        return cleaned_invocation

    await ports.persist_run_snapshot(
        session_store,
        tree,
        snapshot,
        snapshot_store=run_snapshot_store,
    )
    return cleaned_invocation
