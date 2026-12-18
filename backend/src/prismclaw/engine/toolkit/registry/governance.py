from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Protocol

from pydantic import BaseModel, Field

from prismclaw.engine.experts.scope import ToolSurface
from prismclaw.engine.security.gate.types import (
    ActorIdentity,
    AllowedToolsPolicy,
    RuntimeMode,
)
from prismclaw.engine.toolkit.registry.registry import ToolRegistry
from prismclaw.engine.toolkit.registry.specs import (
    ToolExecutionTraits,
    ToolPermissionTraits,
    ToolSpec,
    VisibilityScope,
)
from prismclaw.engine.toolkit.registry.tool_classification import owner_allowed
from prismclaw.engine.toolkit.registry.tool_runtime import Tool
from prismclaw.schema.services.experts import ExpertError, ExpertErrorCode
from prismclaw.schema.services.skills import SkillInvocationState

logger = logging.getLogger(__name__)


# 通用工具面：不受任何 skill 的 allowed_tools 白名单限制，始终对模型可见可调用。
#   - present_files：交付物的可选声明通道（表现层还会扫描 outbox/ 兜底），
#     任何产出文件的 skill 都应能调用它，但不能调用不该导致任务无法完成。
#   - ask_user_question：人机澄清，skill 经常需要向用户确认。
#   - tool_search / skill_search / recommend_experts /
#     activate_skill：能力发现与推荐，是专家包生态的入口，被白名单屏蔽会导致
#     无法发现/推荐/切换能力。
#   - todo_write：多步任务的可选清单通道；系统提示不再强制建清单
#     （强制清单曾把轮次放大到 2N+1），但白名单不能隐藏它。
_UNIVERSAL_TOOLS = frozenset(
    {
        "present_files",
        "ask_user_question",
        "tool_search",
        "skill_search",
        "recommend_experts",
        "activate_skill",
        "todo_write",
        # 委派是平台级能力：任何技能都可能需要拆解并行任务，
        # 被 skill 的 allowed_tools 白名单屏蔽会让任务无法完成。
        "sub_agent",
    }
)

# 核心可见工具集：flag ``tools.core_visible_only`` 开启时，
# 只有这些工具默认对模型可见；其余工具被 DeferredToolReducer 视同
# requires_discovery——不可见不可直调，但仍可被 tool_search 检索，发现后下一轮解锁。
# 成员须同时覆盖 _UNIVERSAL_TOOLS（发现/推荐/交付/澄清通道不应有摩擦）。
_CORE_VISIBLE_TOOLS = frozenset(
    {
        "read",
        "write",
        "edit",
        "bash",
        "ls",
        "grep",
        "glob",
        "todo_write",
        "ask_user_question",
        "tool_search",
        "skill_search",
        "recommend_experts",
        "activate_skill",
        "present_files",
        # 委派同属核心能力：core_visible_only 时若被视作 deferred，
        # 模型首屏看不到委派入口（D6 的第二条触发路径）。
        "sub_agent",
    }
)


class DecisionTraceEntry(BaseModel):
    tool_name: str
    reducer: str
    action: str
    reason: str
    details: dict[str, Any] = Field(default_factory=dict)


class ResolvedToolRecord(BaseModel):
    spec: ToolSpec
    visible_to_llm: bool = True
    callable: bool = True
    searchable: bool = True


class ResolvedToolSet(BaseModel):
    all_resolved_tools: dict[str, ResolvedToolRecord]
    visible_tools_for_llm: tuple[str, ...]
    callable_tools: tuple[str, ...]
    denied_tools: tuple[str, ...]
    searchable_tools: tuple[str, ...]
    decision_trace: tuple[DecisionTraceEntry, ...] = ()


@dataclass(frozen=True)
class GovernanceInput:
    catalog: Sequence[ToolSpec]
    actor_identity: ActorIdentity = "main"
    allowed_tools_policy: AllowedToolsPolicy = field(default_factory=AllowedToolsPolicy)
    runtime_mode: RuntimeMode = field(default_factory=RuntimeMode)
    active_skill_name: str | None = None
    discovered_tools: frozenset[str] = frozenset()
    mcp_available_servers: frozenset[str] = frozenset()
    skill_allowed_tools: frozenset[str] = frozenset()
    tool_surface: ToolSurface | None = None
    allowed_tool_owners: frozenset[str] | None = None


@dataclass(frozen=True)
class ResolvedToolSetDraft:
    tools: dict[str, ResolvedToolRecord]
    decision_trace: tuple[DecisionTraceEntry, ...] = ()

    def append_trace(self, entry: DecisionTraceEntry) -> ResolvedToolSetDraft:
        return replace(self, decision_trace=(*self.decision_trace, entry))

    def with_tool(self, tool_name: str, record: ResolvedToolRecord) -> ResolvedToolSetDraft:
        updated = dict(self.tools)
        updated[tool_name] = record
        return replace(self, tools=updated)


class ToolGovernanceReducer(Protocol):
    name: str

    def apply(
        self,
        input_data: GovernanceInput,
        draft: ResolvedToolSetDraft,
    ) -> ResolvedToolSetDraft: ...


class AllowedToolsPolicyReducer:
    name = "AllowedToolsPolicyReducer"

    def apply(
        self,
        input_data: GovernanceInput,
        draft: ResolvedToolSetDraft,
    ) -> ResolvedToolSetDraft:
        next_draft = draft
        for tool_name, record in draft.tools.items():
            # 通用工具始终放行：它们是平台级能力（交付物声明、人机交互、
            # 技能发现），不应被 skill 的 allowed_tools 白名单屏蔽。
            if tool_name in _UNIVERSAL_TOOLS:
                continue
            # MCP 工具不归 skill 白名单管：其可达性由连接器链路裁决
            # （ToolOwnerReducer 作用域 → ServerReadOnlyReducer / 审批流程），
            # 与 ExpertToolSurfaceReducer「不干预 MCP 工具」保持同一约定。
            # 若让白名单也裁决 server:tool，技能就被硬绑在连接器工具清单上。
            if record.spec.executor_kind == "mcp_remote":
                continue
            if input_data.allowed_tools_policy.allows(tool_name):
                continue
            updated = record.model_copy(
                update={"visible_to_llm": False, "callable": False, "searchable": False}
            )
            next_draft = next_draft.with_tool(tool_name, updated).append_trace(
                DecisionTraceEntry(
                    tool_name=tool_name,
                    reducer=self.name,
                    action="deny",
                    reason="tool_not_allowed_by_policy",
                )
            )
        return next_draft


class ToolOwnerReducer:
    """按会话启用的专家包/连接器收窄工具面；与执行期归属门控同一口径。"""

    name = "ToolOwnerReducer"

    def apply(
        self,
        input_data: GovernanceInput,
        draft: ResolvedToolSetDraft,
    ) -> ResolvedToolSetDraft:
        allowed_owners = input_data.allowed_tool_owners
        if allowed_owners is None:
            return draft
        next_draft = draft
        for tool_name, record in draft.tools.items():
            owner = record.spec.permission_traits.owner
            if owner_allowed(owner, allowed_owners):
                continue
            updated = record.model_copy(
                update={"visible_to_llm": False, "callable": False, "searchable": False}
            )
            next_draft = next_draft.with_tool(tool_name, updated).append_trace(
                DecisionTraceEntry(
                    tool_name=tool_name,
                    reducer=self.name,
                    action="deny",
                    reason="tool_owner_not_in_session_scope",
                    details={"owner": owner},
                )
            )
        return next_draft


class ActorIdentityReducer:
    name = "ActorIdentityReducer"

    def apply(
        self,
        input_data: GovernanceInput,
        draft: ResolvedToolSetDraft,
    ) -> ResolvedToolSetDraft:
        next_draft = draft
        for tool_name, record in draft.tools.items():
            traits = record.spec.permission_traits
            hidden_reason: str | None = None
            if input_data.actor_identity == "subagent" and (
                traits.visibility_scope == "main_only" or traits.parent_only
            ):
                hidden_reason = "tool_hidden_for_subagent"
            elif input_data.actor_identity == "main" and traits.visibility_scope == "subagent_only":
                hidden_reason = "tool_hidden_for_main_agent"
            if hidden_reason is None:
                continue
            updated = record.model_copy(
                update={"visible_to_llm": False, "callable": False, "searchable": False}
            )
            next_draft = next_draft.with_tool(tool_name, updated).append_trace(
                DecisionTraceEntry(
                    tool_name=tool_name,
                    reducer=self.name,
                    action="hide",
                    reason=hidden_reason,
                    details={
                        "actor_identity": input_data.actor_identity,
                        "visibility_scope": traits.visibility_scope,
                        "parent_only": traits.parent_only,
                    },
                )
            )
        return next_draft


class ServerReadOnlyReducer:
    name = "ServerReadOnlyReducer"

    def apply(
        self,
        input_data: GovernanceInput,
        draft: ResolvedToolSetDraft,
    ) -> ResolvedToolSetDraft:
        next_draft = draft
        for tool_name, record in draft.tools.items():
            traits = record.spec.permission_traits
            if not traits.server_read_only:
                continue
            if traits.read_only_allowed:
                continue
            updated = record.model_copy(
                update={"visible_to_llm": False, "callable": False, "searchable": False}
            )
            next_draft = next_draft.with_tool(tool_name, updated).append_trace(
                DecisionTraceEntry(
                    tool_name=tool_name,
                    reducer=self.name,
                    action="deny",
                    reason="tool_server_read_only_blocks_write",
                    details={
                        "tool_class": traits.tool_class,
                        "server_read_only": traits.server_read_only,
                    },
                )
            )
        return next_draft


class HeadlessModeReducer:
    """无头执行时摘除「需要交互用户」的工具。

    判据是能力而非渠道标签：只有持有会话队列、能真正暂停等人回答的执行体
    （当前为 Web 主循环）才算可交互。CLI / 测试与子代理无队列，若仍向模型
    宣传 AskUserQuestion，模型会调用一个只会返回「已提问、等待回答」却根本
    不会等人的工具——那是谎报，比不提供更糟。
    定时任务持有队列但无人值守，由 RunRequest.unattended 显式置位进入本分支：
    「有没有人回答」是每次 run 的事实，不能从渠道或队列推断。
    """

    name = "HeadlessModeReducer"

    def apply(
        self,
        input_data: GovernanceInput,
        draft: ResolvedToolSetDraft,
    ) -> ResolvedToolSetDraft:
        if not input_data.runtime_mode.headless_mode:
            return draft
        next_draft = draft
        for tool_name, record in draft.tools.items():
            if not record.spec.permission_traits.requires_interactive_user:
                continue
            updated = record.model_copy(
                update={"visible_to_llm": False, "callable": False, "searchable": False}
            )
            next_draft = next_draft.with_tool(tool_name, updated).append_trace(
                DecisionTraceEntry(
                    tool_name=tool_name,
                    reducer=self.name,
                    action="hide",
                    reason="tool_requires_interactive_user",
                    details={"headless_mode": True},
                )
            )
        return next_draft


class DeferredToolReducer:
    """延迟工具在「被发现」之前只隐藏直调能力，但不隐藏可搜索性。

    deferred 的语义是「先发现、后调用」：工具必须能通过 tool_search 被检索到，
    模型才有机会发现它并在下一轮获得直调权限。若同时把 searchable 置 False，
    工具既不可见又搜不到，就永远无法被发现——deferred 变成永久不可达。
    """

    name = "DeferredToolReducer"

    def apply(
        self,
        input_data: GovernanceInput,
        draft: ResolvedToolSetDraft,
    ) -> ResolvedToolSetDraft:
        from prismclaw.engine.observability.feature_flags import (
            FLAG_CORE_VISIBLE_TOOLS,
            is_enabled,
        )

        core_visible_only = is_enabled(FLAG_CORE_VISIBLE_TOOLS, default=False)
        next_draft = draft
        explicit_allowed = set(input_data.allowed_tools_policy.allowed_names)
        explicit_policy = not input_data.allowed_tools_policy.allow_all
        for tool_name, record in draft.tools.items():
            outside_core = core_visible_only and tool_name not in _CORE_VISIBLE_TOOLS
            if not record.spec.execution_traits.requires_discovery and not outside_core:
                continue
            if tool_name in input_data.discovered_tools:
                continue
            if explicit_policy and tool_name in explicit_allowed:
                continue
            updated = record.model_copy(update={"visible_to_llm": False, "callable": False})
            next_draft = next_draft.with_tool(tool_name, updated).append_trace(
                DecisionTraceEntry(
                    tool_name=tool_name,
                    reducer=self.name,
                    action="hide",
                    reason=(
                        "tool_outside_core_visible_set"
                        if outside_core
                        else "tool_requires_discovery"
                    ),
                    details={
                        "discovered": False,
                        "explicitly_allowed": explicit_policy and tool_name in explicit_allowed,
                        "core_visible_only": core_visible_only,
                    },
                )
            )
        return next_draft


class DiscoveryReducer:
    name = "DiscoveryReducer"

    def apply(
        self,
        input_data: GovernanceInput,
        draft: ResolvedToolSetDraft,
    ) -> ResolvedToolSetDraft:
        if input_data.runtime_mode.discovery_mode:
            return draft
        next_draft = draft
        for tool_name, record in draft.tools.items():
            if tool_name in input_data.discovered_tools:
                continue
            updated = record.model_copy(update={"searchable": False})
            next_draft = next_draft.with_tool(tool_name, updated).append_trace(
                DecisionTraceEntry(
                    tool_name=tool_name,
                    reducer=self.name,
                    action="search_exclude",
                    reason="discovery_disabled_for_runtime_mode",
                )
            )
        return next_draft


class SkillGatedReducer:
    """隐藏 skill_gated 工具，除非当前激活的 Skill 的 allowed_tools 包含该工具。

    机制用途：领域专用工具声明 skill_gated 后，仅在对应 Skill 激活时
    可见，避免在通用对话中暴露。
    """

    name = "SkillGatedReducer"

    def apply(
        self,
        input_data: GovernanceInput,
        draft: ResolvedToolSetDraft,
    ) -> ResolvedToolSetDraft:
        next_draft = draft
        for tool_name, record in draft.tools.items():
            if not record.spec.permission_traits.skill_gated:
                continue
            if tool_name in input_data.skill_allowed_tools:
                continue
            updated = record.model_copy(
                update={"visible_to_llm": False, "callable": False, "searchable": False}
            )
            next_draft = next_draft.with_tool(tool_name, updated).append_trace(
                DecisionTraceEntry(
                    tool_name=tool_name,
                    reducer=self.name,
                    action="hide",
                    reason="skill_gated_tool_not_unlocked",
                    details={
                        "active_skill": input_data.active_skill_name,
                        "skill_allowed_tools": sorted(input_data.skill_allowed_tools),
                    },
                )
            )
        return next_draft


class ExpertToolSurfaceReducer:
    """按当前会话的专家工具面收窄内置工具，不干预 MCP 工具。"""

    name = "ExpertToolSurfaceReducer"

    def apply(
        self,
        input_data: GovernanceInput,
        draft: ResolvedToolSetDraft,
    ) -> ResolvedToolSetDraft:
        surface = input_data.tool_surface
        if surface is None or not surface.restricted:
            return draft

        is_member = input_data.actor_identity == "subagent"
        allowed = surface.member if is_member else surface.active
        whitelist = surface.member if is_member else surface.deferred
        registered_builtin = {name for name in draft.tools if ":" not in name}
        empty_surface = not (whitelist & registered_builtin)
        if empty_surface:
            raise ExpertError(
                ExpertErrorCode.EXPERT_TOOL_SURFACE_EMPTY,
                "Expert tool whitelist has no registered builtin tools.",
                {
                    "actor_identity": input_data.actor_identity,
                    "registered_builtin": sorted(registered_builtin),
                },
            )

        next_draft = draft
        for tool_name, record in draft.tools.items():
            if ":" in tool_name:
                next_draft = next_draft.append_trace(
                    DecisionTraceEntry(
                        tool_name=tool_name,
                        reducer=self.name,
                        action="skip",
                        reason="mcp_tool_skipped",
                    )
                )
                continue
            if tool_name in allowed:
                continue
            if not is_member and tool_name in surface.deferred:
                if tool_name in input_data.discovered_tools:
                    continue
                if record.visible_to_llm or record.callable:
                    updated = record.model_copy(update={"visible_to_llm": False, "callable": False})
                    next_draft = next_draft.with_tool(tool_name, updated).append_trace(
                        DecisionTraceEntry(
                            tool_name=tool_name,
                            reducer=self.name,
                            action="hide",
                            reason="expert_tool_requires_discovery",
                        )
                    )
                continue
            updated = record.model_copy(
                update={"visible_to_llm": False, "callable": False, "searchable": False}
            )
            next_draft = next_draft.with_tool(tool_name, updated).append_trace(
                DecisionTraceEntry(
                    tool_name=tool_name,
                    reducer=self.name,
                    action="deny",
                    reason="tool_not_in_expert_surface",
                    details={"actor_identity": input_data.actor_identity},
                )
            )
        return next_draft


class ToolGovernance:
    def __init__(
        self,
        *,
        reducers: Sequence[ToolGovernanceReducer] | None = None,
    ) -> None:
        self._reducers = tuple(
            reducers
            or (
                AllowedToolsPolicyReducer(),
                ToolOwnerReducer(),
                ActorIdentityReducer(),
                ServerReadOnlyReducer(),
                HeadlessModeReducer(),
                DeferredToolReducer(),
                SkillGatedReducer(),
                ExpertToolSurfaceReducer(),
                DiscoveryReducer(),
            )
        )

    def add_reducers(self, reducers: Sequence[ToolGovernanceReducer]) -> None:
        """追加 Reducer（不替代默认治理链）"""
        self._reducers = tuple(list(self._reducers) + list(reducers))

    def resolve(self, input_data: GovernanceInput) -> ResolvedToolSet:
        seen_names: set[str] = set()
        duplicate_names: set[str] = set()
        for spec in input_data.catalog:
            if spec.name in seen_names:
                duplicate_names.add(spec.name)
            else:
                seen_names.add(spec.name)
        if duplicate_names:
            duplicates = ", ".join(sorted(duplicate_names))
            raise ValueError(f"duplicate tool names in governance catalog: {duplicates}")
        draft = ResolvedToolSetDraft(
            tools={spec.name: ResolvedToolRecord(spec=spec) for spec in input_data.catalog}
        )
        for reducer in self._reducers:
            draft = reducer.apply(input_data, draft)
        visible = tuple(name for name, record in draft.tools.items() if record.visible_to_llm)
        callable_tools = tuple(name for name, record in draft.tools.items() if record.callable)
        searchable = tuple(name for name, record in draft.tools.items() if record.searchable)
        denied = tuple(name for name, record in draft.tools.items() if not record.callable)
        return ResolvedToolSet(
            all_resolved_tools=draft.tools,
            visible_tools_for_llm=visible,
            callable_tools=callable_tools,
            denied_tools=denied,
            searchable_tools=searchable,
            decision_trace=draft.decision_trace,
        )


def resolve_registry_tool_governance(
    registry: ToolRegistry,
    *,
    skill_invocation: SkillInvocationState | None,
    allowed_tools_policy: AllowedToolsPolicy | None = None,
    discovered_tools: set[str] | tuple[str, ...] | list[str] | None = None,
    subagent_depth: int = 0,
    headless: bool = False,
    governance: ToolGovernance | None = None,
    allowed_tool_owners: frozenset[str] | set[str] | None = None,
    tool_surface: ToolSurface | None = None,
) -> ResolvedToolSet:
    normalized_discovered = normalize_registry_tool_names(
        registry,
        discovered_tools or (),
        allowed_tool_owners=allowed_tool_owners,
    )
    # 技能声明的 allowed_tools 必须同时受本专家包作用域约束：作用域外专家包或
    # 不可用连接器的工具不得被技能解锁。此归一化结果同时喂给治理策略与
    # ``skill_allowed_tools``，保证「能看见」与「能解锁」口径一致。
    normalized_skill_tools = (
        normalize_registry_tool_names(
            registry,
            skill_invocation.allowed_tools_override,
            allowed_tool_owners=allowed_tool_owners,
        )
        if skill_invocation is not None and skill_invocation.allowed_tools_override is not None
        else None
    )
    return (governance or ToolGovernance()).resolve(
        GovernanceInput(
            catalog=registry_tool_specs(registry),
            actor_identity="subagent" if subagent_depth > 0 else "main",
            runtime_mode=RuntimeMode(headless_mode=headless),
            allowed_tools_policy=allowed_tools_policy
            or (
                AllowedToolsPolicy(
                    allow_all=False,
                    allowed_names=tuple(sorted(normalized_skill_tools)),
                )
                if normalized_skill_tools is not None
                else AllowedToolsPolicy()
            ),
            active_skill_name=(
                skill_invocation.skill_name if skill_invocation is not None else None
            ),
            discovered_tools=frozenset(normalized_discovered),
            skill_allowed_tools=frozenset(normalized_skill_tools or ()),
            tool_surface=tool_surface,
            allowed_tool_owners=(
                frozenset(allowed_tool_owners) if allowed_tool_owners is not None else None
            ),
        )
    )


def registry_tool_specs(registry: ToolRegistry) -> list[ToolSpec]:
    specs: list[ToolSpec] = []
    for name in registry.names():
        tool = registry.get(name)
        if tool is None:
            continue
        specs.append(tool_to_spec(tool))
    return specs


def tool_to_spec(tool: Tool) -> ToolSpec:
    tool_class = getattr(tool, "tool_class", "write")
    visibility_scope: VisibilityScope = "all"
    raw_visibility_scope = getattr(tool, "visibility_scope", None)
    if raw_visibility_scope in {"all", "main_only", "subagent_only"}:
        visibility_scope = raw_visibility_scope
    elif bool(getattr(tool, "parent_only", False)):
        visibility_scope = "main_only"
    executor_kind = "mcp_remote" if hasattr(tool, "server_config") or ":" in tool.name else "local"
    return ToolSpec(
        name=tool.name,
        description=getattr(tool, "description", "") or "",
        input_schema=getattr(tool, "parameters", {}) or {},
        execution_traits=ToolExecutionTraits(
            concurrency_safe=bool(getattr(tool, "is_concurrency_safe", False)),
            timeout_seconds=getattr(tool, "timeout_seconds", None),
            requires_discovery=bool(getattr(tool, "deferred", False)),
        ),
        permission_traits=ToolPermissionTraits(
            tool_class=tool_class,
            visibility_scope=visibility_scope,
            approval_eligible=bool(getattr(tool, "approval_eligible", True)),
            read_only_allowed=bool(getattr(tool, "read_only_allowed", tool_class != "write")),
            parent_only=bool(getattr(tool, "parent_only", False)),
            requires_approval=bool(getattr(tool, "requires_approval", False)),
            requires_interactive_user=bool(getattr(tool, "requires_interactive_user", False)),
            server_read_only=(
                getattr(cfg, "server_read_only", False)
                if (cfg := getattr(tool, "server_config", None)) is not None
                else False
            ),
            skill_gated=bool(getattr(tool, "skill_gated", False)),
            owner=getattr(tool, "expert_name", None),
        ),
        executor_kind=executor_kind,
    )


def normalize_registry_tool_names(
    registry: ToolRegistry,
    raw_names: set[str] | tuple[str, ...] | list[str],
    *,
    allowed_tool_owners: frozenset[str] | set[str] | None = None,
) -> set[str]:
    registered = registry.names()
    lower_map: dict[str, str] = {n.lower(): n for n in registered}

    normalized: set[str] = set()
    dropped: list[str] = []
    out_of_scope: list[str] = []

    def _in_scope(tool: Tool) -> bool:
        return owner_allowed(getattr(tool, "expert_name", None), allowed_tool_owners)

    for raw_name in raw_names:
        tool = registry.get(raw_name)
        if tool is not None:
            # 技能不得解锁未激活专家包的工具（越权提升）
            if not _in_scope(tool):
                out_of_scope.append(tool.name)
                continue
            normalized.add(tool.name)
            continue
        # 大小写不敏感回退
        canonical = lower_map.get(raw_name.lower())
        if canonical is not None:
            _canonical_tool = registry.get(canonical)
            if _canonical_tool is not None and not _in_scope(_canonical_tool):
                out_of_scope.append(canonical)
                continue
            normalized.add(canonical)
            logger.info(
                "normalize_registry_tool_names: case-insensitive match %r → %r",
                raw_name,
                canonical,
            )
            continue
        dropped.append(raw_name)

    if dropped:
        logger.warning(
            "normalize_registry_tool_names: dropped unregistered names: %s",
            ", ".join(dropped),
        )
    if out_of_scope:
        logger.warning(
            "normalize_registry_tool_names: dropped tools of inactive experts: %s",
            ", ".join(out_of_scope),
        )
    return normalized


def normalize_skill_allowed_tools(
    registry: ToolRegistry,
    raw_names: list[str] | None,
    *,
    allowed_tool_owners: frozenset[str] | set[str] | None,
) -> list[str] | None:
    """None 表示未声明限制；[] 表示显式空白名单，二者不可合并。"""
    if raw_names is None:
        return None
    return sorted(
        normalize_registry_tool_names(
            registry,
            raw_names,
            allowed_tool_owners=allowed_tool_owners,
        )
    )
