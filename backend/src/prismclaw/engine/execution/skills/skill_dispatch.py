from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from prismclaw.engine.compression.preservation import project_active_skill_invocation
from prismclaw.engine.execution.capabilities.catalog import RuntimeCatalog, SkillCatalogEntry
from prismclaw.engine.execution.capabilities.view import SkillView
from prismclaw.engine.execution.checkpoint import RunSnapshot
from prismclaw.engine.execution.skills.audit import record_skill_activation
from prismclaw.engine.execution.skills.scope_activation import entry_for_manifest
from prismclaw.engine.subagent.definition.manifest import AgentManifest
from prismclaw.engine.toolkit.registry.governance import normalize_skill_allowed_tools
from prismclaw.engine.toolkit.registry.registry import ToolRegistry
from prismclaw.engine.toolkit.registry.tool_runtime import ToolContext
from prismclaw.schema.agent.data_types import TextBlock
from prismclaw.schema.agent.session import (
    AgentMessageDict,
    ProjectionInputMessage,
    SystemReminderProjection,
)
from prismclaw.schema.content.content_types import (
    RuntimeControlArtifact,
    ToolResult,
    ToolSkillExecutionStrategy,
)
from prismclaw.schema.services.skills import SkillIdentity, SkillInvocationState

if TYPE_CHECKING:
    from prismclaw.engine.execution.loop.deps import AgentRunnerDeps
    from prismclaw.engine.execution.loop.runner import RunRequest

logger = logging.getLogger(__name__)


def _coerce_appended_messages(raw: object) -> list[ProjectionInputMessage]:
    if not isinstance(raw, list):
        return []
    out: list[ProjectionInputMessage] = []
    for item in raw:
        if isinstance(item, dict):
            out.append(cast(AgentMessageDict, dict(item)))
    return out


def _merge_runtime_control(
    *,
    original: RuntimeControlArtifact | None,
    dispatched: RuntimeControlArtifact | None,
) -> RuntimeControlArtifact | None:
    if original is None and dispatched is None:
        return None
    if dispatched is None:
        return original
    if original is None:
        return dispatched
    return dispatched.model_copy(
        update={
            "skill_name": dispatched.skill_name or original.skill_name,
            "skill_summary": dispatched.skill_summary or original.skill_summary,
            "skill_invocation": dispatched.skill_invocation or original.skill_invocation,
            "skill_execution_strategy": dispatched.skill_execution_strategy
            or original.skill_execution_strategy,
            "context_modifier": dispatched.context_modifier or original.context_modifier,
        }
    )


def _append_control_message_override(
    messages_override: list[ProjectionInputMessage] | None,
    message: ProjectionInputMessage,
) -> list[ProjectionInputMessage]:
    copied_message: ProjectionInputMessage
    if isinstance(message, SystemReminderProjection):
        copied_message = message
    else:
        copied_message = cast(AgentMessageDict, dict(message))
    if messages_override is None:
        return [copied_message]
    return [*messages_override, copied_message]


def _normalize_allowed_tool_names(
    registry: ToolRegistry,
    raw: list[str] | None,
    *,
    tool_ctx: ToolContext,
) -> list[str] | None:
    if raw is None:
        return None
    scope = tool_ctx.session_scope
    owners = scope.tool_owners if scope is not None else None
    return normalize_skill_allowed_tools(registry, raw, allowed_tool_owners=owners)


def _entry_for_invocation(
    catalog: RuntimeCatalog | None,
    view: SkillView,
    skill_name: str,
    identity: SkillIdentity | None,
) -> SkillCatalogEntry | None:
    if catalog is None:
        return None
    if identity is not None and identity.expert_name is not None:
        if identity.qualified_name in view.surface.ambiguous_qualified_ids:
            return None
        qualified = view.surface.by_qualified_id.get(identity.qualified_name)
        if qualified is None:
            return None
        return entry_for_manifest(catalog, qualified)
    manifest = view.surface.by_name.get(skill_name)
    if manifest is None:
        return None
    return entry_for_manifest(catalog, manifest)


def _record_invoked_skill_from_runtime_control(
    *,
    deps: AgentRunnerDeps,
    request: RunRequest,
    snapshot: RunSnapshot,
    result: ToolResult,
    skill_view: SkillView,
    tool_ctx: ToolContext,
) -> None:
    runtime_control = result.runtime_control
    if result.is_error or runtime_control is None:
        return
    modifier = runtime_control.context_modifier
    plan = runtime_control.skill_execution_strategy
    if isinstance(runtime_control.skill_name, str) and runtime_control.skill_name:
        skill_name = runtime_control.skill_name
    elif modifier is not None:
        skill_name = modifier.active_skill_name
    else:
        return
    invocation = runtime_control.skill_invocation
    identity = invocation.identity if invocation is not None else None
    catalog_entry = _entry_for_invocation(
        deps.capability_catalog, skill_view, skill_name, identity
    )
    if catalog_entry is not None:
        identity = SkillIdentity.from_entry(catalog_entry)
    if identity is None:
        raise ValueError("skill runtime control is missing its invocation identity")
    raw_allowed_tools = (
        list(plan.allowed_tools)
        if plan is not None and isinstance(plan.allowed_tools, list)
        else (
            list(modifier.allowed_tools_override)
            if modifier is not None and isinstance(modifier.allowed_tools_override, list)
            else None
        )
    )
    allowed_tools = _normalize_allowed_tool_names(
        deps.tools, raw_allowed_tools, tool_ctx=tool_ctx
    )
    record_skill_activation(
        snapshot=snapshot,
        identity=identity,
        entry=catalog_entry,
        append_messages=(
            plan.append_messages
            if plan is not None
            else modifier.append_messages
            if modifier is not None
            else None
        ),
        agent_id=request.agent_id,
        execution_mode=plan.execution_mode if plan is not None else "inline",
        allowed_tools=allowed_tools,
        clear_after_terminal_result=(
            modifier.clear_after_terminal_result if modifier is not None else True
        ),
        session_id=getattr(request, "session_id", ""),
    )


def _skill_dispatch_error_result(
    *,
    call_id: str,
    message: str,
    runtime_control: RuntimeControlArtifact | None,
) -> ToolResult:
    return ToolResult(
        tool_call_id=call_id,
        content=[TextBlock(text=message)],
        is_error=True,
        runtime_control=runtime_control,
    )


async def _dispatch_skill_execution_strategy_result(
    *,
    deps: AgentRunnerDeps,
    tool_ctx: ToolContext,
    result: ToolResult,
    plan: ToolSkillExecutionStrategy,
    runtime_control: RuntimeControlArtifact | None,
) -> ToolResult:
    subagent_tool = deps.tools.get("sub_agent")
    if subagent_tool is None:
        return _skill_dispatch_error_result(
            call_id=result.tool_call_id,
            message=(
                f"技能执行模式 '{plan.execution_mode}' 需要 sub_agent 运行时，"
                "但当前 sub_agent 工具不可用。"
            ),
            runtime_control=runtime_control,
        )
    # sub_agent 这个工具名只绑定 SubAgentTool 一个实现（见 subagent/tool.py 的
    # name 声明）。它的 execute 额外接受技能上下文，这是 Tool 协议之外的专属
    # 能力——写进 Tool 会让其余工具因签名不匹配而不再满足协议。
    from prismclaw.engine.subagent.tool import SubAgentTool

    skill_aware_subagent = cast(SubAgentTool, subagent_tool)
    if not isinstance(plan.subagent_manifest, dict):
        return _skill_dispatch_error_result(
            call_id=result.tool_call_id,
            message=(f"技能执行模式 '{plan.execution_mode}' 未提供子代理清单数据。"),
            runtime_control=runtime_control,
        )
    try:
        manifest = AgentManifest.model_validate(plan.subagent_manifest)
    except Exception:
        logger.debug("invalid subagent manifest in skill_execution_strategy", exc_info=True)
        return _skill_dispatch_error_result(
            call_id=result.tool_call_id,
            message="技能执行计划中包含无效的子代理清单。",
            runtime_control=runtime_control,
        )
    task = ""
    invocation = runtime_control.skill_invocation if runtime_control is not None else None
    if invocation is not None:
        task = invocation.task_context.strip()
    if not task:
        task = f"执行技能 '{plan.skill_name}'。"
    if invocation is None:
        raise ValueError("skill dispatch is missing its invocation identity")
    raw_allowed_tools = (
        list(plan.allowed_tools) if isinstance(plan.allowed_tools, list) else None
    )
    allowed_tools = _normalize_allowed_tool_names(
        deps.tools, raw_allowed_tools, tool_ctx=tool_ctx
    )
    skill_state = SkillInvocationState(
        skill_name=plan.skill_name,
        allowed_tools_override=allowed_tools,
        is_active=True,
        identities=[invocation.identity],
        invocation_context="skill",
    )
    agent_config: dict[str, Any] = {
        "agent_name": manifest.name,
        "task": task,
    }
    if "context_snapshot" in invocation.args:
        agent_config["context_snapshot"] = invocation.args.get("context_snapshot")
    dispatch_args: dict[str, Any] = {
        "_call_id": result.tool_call_id,
        "agents": [agent_config],
        "execution_mode": "sync",
    }
    dispatched = await skill_aware_subagent.execute(
        dispatch_args,
        tool_ctx,
        skill_invocation=skill_state.model_dump(mode="json"),
        agent_manifest=manifest,
    )
    merged_runtime_control = _merge_runtime_control(
        original=runtime_control,
        dispatched=dispatched.runtime_control,
    )
    return dispatched.model_copy(update={"runtime_control": merged_runtime_control})


async def _execute_skill_execution_strategys_from_results(
    *,
    deps: AgentRunnerDeps,
    tool_ctx: ToolContext,
    results: list[ToolResult],
) -> list[ToolResult]:
    resolved: list[ToolResult] = []
    for result in results:
        runtime_control = result.runtime_control
        plan = runtime_control.skill_execution_strategy if runtime_control is not None else None
        if plan is None or plan.execution_mode == "inline":
            resolved.append(result)
            continue
        resolved.append(
            await _dispatch_skill_execution_strategy_result(
                deps=deps,
                tool_ctx=tool_ctx,
                result=result,
                plan=plan,
                runtime_control=runtime_control,
            )
        )
    return resolved


@dataclass(frozen=True)
class ContextInjection:
    """一次技能激活（或切换）注入模型上下文的记录。

    kind='context' cell 的数据源：技能 prompt 本体进系统提示（由 system
    cell 逐轮快照覆盖），这里携带的是激活时点注入的控制消息文本。
    """

    skill_name: str
    content: str
    entry_id: str


def _apply_context_modifiers_from_results(
    *,
    deps: AgentRunnerDeps,
    request: RunRequest,
    snapshot: RunSnapshot,
    tool_ctx: ToolContext,
    results: list[ToolResult],
    skill_invocation: SkillInvocationState | None,
    messages_override: list[ProjectionInputMessage] | None,
) -> tuple[
    SkillInvocationState | None,
    list[ProjectionInputMessage] | None,
    list[ContextInjection],
]:
    resolved_state = skill_invocation
    updated_messages = messages_override
    injections: list[ContextInjection] = []
    skill_view = tool_ctx.skill_view()
    for result in results:
        runtime_control = result.runtime_control
        _record_invoked_skill_from_runtime_control(
            deps=deps,
            request=request,
            snapshot=snapshot,
            result=result,
            skill_view=skill_view,
            tool_ctx=tool_ctx,
        )
        # 先收窄 runtime_control 再取子字段：原写法把两个空值判断合并成
        # 「modifier is None」，mypy 无法据此反推 runtime_control 非 None，
        # 下面读 skill_execution_strategy 时就成为「可能为 None」。
        if result.is_error or runtime_control is None:
            continue
        modifier = runtime_control.context_modifier
        if modifier is None:
            continue
        invocation = runtime_control.skill_invocation
        identity = invocation.identity if invocation is not None else None
        catalog_entry = _entry_for_invocation(
            deps.capability_catalog,
            skill_view,
            modifier.active_skill_name,
            identity,
        )
        if catalog_entry is not None:
            identity = SkillIdentity.from_entry(catalog_entry)
        if identity is None:
            raise ValueError("skill context modifier is missing its invocation identity")
        old_skill_name = resolved_state.skill_name if resolved_state is not None else None
        old_identities = (
            {identity for identity in resolved_state.identities}
            if resolved_state is not None
            else set()
        )
        new_identities = {identity}
        activation_changed = old_identities != new_identities
        already_active = identity in old_identities
        new_skill_name = modifier.active_skill_name
        old_display_name = old_skill_name
        if (
            old_skill_name == new_skill_name
            and activation_changed
            and resolved_state is not None
        ):
            old_display_name = ", ".join(
                item.qualified_name for item in resolved_state.identities
            )
            if identity is not None:
                new_skill_name = identity.qualified_name
        if old_skill_name is not None and not already_active:
            logger.warning(
                "skill_override old=%s new=%s",
                old_display_name,
                identity.qualified_name if identity is not None else modifier.active_skill_name,
            )
            switch_msg: ProjectionInputMessage = {
                "role": "user",
                "content": (
                    f"[已从技能“{old_display_name}”切换到技能“{new_skill_name}”。"
                    "此前技能的约束不再生效。]"
                ),
            }
            updated_messages = _append_control_message_override(updated_messages, switch_msg)
        plan = runtime_control.skill_execution_strategy
        raw_allowed_tools = (
            list(plan.allowed_tools)
            if plan is not None and isinstance(plan.allowed_tools, list)
            else modifier.allowed_tools_override
        )
        resolved_state = SkillInvocationState(
            skill_name=modifier.active_skill_name,
            allowed_tools_override=_normalize_allowed_tool_names(
                deps.tools, raw_allowed_tools, tool_ctx=tool_ctx
            ),
            is_active=True,
            clear_after_terminal_result=modifier.clear_after_terminal_result,
            identities=[identity],
            invocation_context=modifier.invocation_context,
        )
        injected_texts: list[str] = []
        for message in _coerce_appended_messages(modifier.append_messages):
            updated_messages = _append_control_message_override(updated_messages, message)
            content_value = message.get("content") if isinstance(message, dict) else None
            if isinstance(content_value, str) and content_value:
                injected_texts.append(content_value)
        # 只在技能实际变化（激活/切换）时记录 context 注入 —— 同技能的
        # 重复断言不产生新上下文，避免每工具结果刷一条 context cell
        if activation_changed:
            content = "\n\n".join(injected_texts)
            injections.append(
                ContextInjection(
                    skill_name=new_skill_name,
                    content=content,
                    entry_id=f"skill_{identity.qualified_name}_{time.time_ns()}",
                )
            )
    project_active_skill_invocation(
        request=request,
        snapshot=snapshot,
        tool_ctx=tool_ctx,
        skill_invocation=resolved_state,
    )
    return resolved_state, updated_messages, injections
