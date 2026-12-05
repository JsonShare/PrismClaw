from __future__ import annotations

from typing import Literal

import pytest

from prismclaw.engine.execution.tools.expert_mode import (
    DEFERRED_TEAM_TOOLS,
    EXPERT_MODE_TOOLS,
    TEAM_LEAD_TOOLS,
)
from prismclaw.engine.experts.codes import ExpertError, ExpertErrorCode
from prismclaw.engine.experts.scope import ToolSurface
from prismclaw.engine.toolkit.registry.governance import (
    GovernanceInput,
    ResolvedToolSet,
    ToolGovernance,
)
from prismclaw.engine.toolkit.registry.specs import (
    ToolExecutionTraits,
    ToolPermissionTraits,
    ToolSpec,
)

_BASE_TOOL_NAMES = frozenset(
    {
        "read",
        "write",
        "edit",
        "glob",
        "grep",
        "bash",
        "todo_write",
        "present_files",
        "ask_user_question",
        "activate_skill",
        "skill_search",
        "tool_search",
        "memory",
    }
)


def _spec(
    name: str,
    *,
    deferred: bool = False,
    visibility_scope: Literal["all", "main_only", "subagent_only"] = "all",
) -> ToolSpec:
    return ToolSpec(
        name=name,
        description=f"{name} description",
        input_schema={"type": "object", "properties": {}},
        execution_traits=ToolExecutionTraits(requires_discovery=deferred),
        permission_traits=ToolPermissionTraits(visibility_scope=visibility_scope),
        executor_kind="mcp_remote" if ":" in name else "local",
    )


def _surface(*, team: bool = False, restricted: bool = True) -> ToolSurface:
    active = EXPERT_MODE_TOOLS | TEAM_LEAD_TOOLS if team else EXPERT_MODE_TOOLS
    return ToolSurface(
        active=active,
        deferred=active | DEFERRED_TEAM_TOOLS if team else active,
        member=EXPERT_MODE_TOOLS,
        restricted=restricted,
    )


def _resolve(
    catalog: list[ToolSpec],
    *,
    surface: ToolSurface,
    actor_identity: Literal["main", "subagent"] = "main",
    discovered_tools: frozenset[str] = frozenset(),
) -> ResolvedToolSet:
    return ToolGovernance().resolve(
        GovernanceInput(
            catalog=catalog,
            actor_identity=actor_identity,
            discovered_tools=discovered_tools,
            tool_surface=surface,
        )
    )


def test_four_tool_surface_sets_match_the_spec_exactly() -> None:
    assert EXPERT_MODE_TOOLS == _BASE_TOOL_NAMES
    assert len(EXPERT_MODE_TOOLS) == 13
    assert frozenset({"sub_agent", "subagent_control"}) == TEAM_LEAD_TOOLS
    assert frozenset({"team_create", "team_delete"}) == DEFERRED_TEAM_TOOLS


def test_expert_session_matches_the_expert_surface_including_memory() -> None:
    """记忆是基础能力：专家会话与主链路拿到同一份工具面。

    这条曾经断言相反的事实（memory 必须被 ExpertToolSurfaceReducer 剥掉），
    因为当时记忆被视为主链路专属。现已改为全开放——专家会话同样注入
    <memory_index>，不给工具就等于给一份读不到的清单。
    """
    outside_surface = "goal"
    catalog = [
        _spec(name, visibility_scope="main_only" if name == "memory" else "all")
        for name in sorted(EXPERT_MODE_TOOLS | {outside_surface})
    ]

    resolved = _resolve(catalog, surface=_surface())

    assert set(resolved.visible_tools_for_llm) == EXPERT_MODE_TOOLS
    assert set(resolved.callable_tools) == EXPERT_MODE_TOOLS
    assert set(resolved.searchable_tools) == EXPERT_MODE_TOOLS
    memory = resolved.all_resolved_tools["memory"]
    assert memory.visible_to_llm
    assert memory.callable
    assert resolved.all_resolved_tools[outside_surface].visible_to_llm is False
    assert any(
        trace.reducer == "ExpertToolSurfaceReducer"
        and trace.tool_name == outside_surface
        and trace.reason == "tool_not_in_expert_surface"
        for trace in resolved.decision_trace
    )


def test_mcp_tool_is_callable_searchable_and_traced_as_skipped() -> None:
    mcp_name = "legal-core.search:lookup"
    resolved = _resolve(
        [_spec("read"), _spec("tool_search"), _spec(mcp_name)],
        surface=_surface(),
    )

    mcp = resolved.all_resolved_tools[mcp_name]
    assert mcp.visible_to_llm
    assert mcp.callable
    assert mcp.searchable
    assert "tool_search" in resolved.callable_tools
    assert mcp_name in resolved.searchable_tools
    assert any(
        trace.reducer == "ExpertToolSurfaceReducer"
        and trace.tool_name == mcp_name
        and trace.reason == "mcp_tool_skipped"
        for trace in resolved.decision_trace
    )


def test_team_lead_deferred_unlock_and_member_surfaces() -> None:
    team_active = EXPERT_MODE_TOOLS | TEAM_LEAD_TOOLS
    team_deferred = team_active | DEFERRED_TEAM_TOOLS
    catalog = [
        _spec(name, visibility_scope="main_only" if name == "memory" else "all")
        for name in sorted(team_deferred)
    ]

    lead = _resolve(catalog, surface=_surface(team=True))
    assert set(lead.visible_tools_for_llm) == team_active
    assert set(lead.callable_tools) == team_active
    assert len(lead.callable_tools) == 15
    assert set(lead.searchable_tools) == team_deferred
    assert len(lead.searchable_tools) == 17

    unlocked = _resolve(
        catalog,
        surface=_surface(team=True),
        discovered_tools=DEFERRED_TEAM_TOOLS,
    )
    assert set(unlocked.visible_tools_for_llm) == team_deferred
    assert set(unlocked.callable_tools) == team_deferred
    assert len(unlocked.callable_tools) == 17

    member = _resolve(catalog, surface=_surface(team=True), actor_identity="subagent")
    # memory 在白名单里但 visibility_scope="main_only"：子代理拿不到它。
    member_surface = EXPERT_MODE_TOOLS - {"memory"}
    assert set(member.visible_tools_for_llm) == member_surface
    assert set(member.callable_tools) == member_surface
    assert set(member.searchable_tools) == member_surface
    assert len(member.callable_tools) == 12


def test_empty_whitelist_intersection_is_rejected_fail_closed() -> None:
    # 两个都不在专家面内：goal 属主链路专用，sub_agent 只对团队 lead 开放。
    catalog = [_spec("goal"), _spec("sub_agent")]

    with pytest.raises(ExpertError) as exc_info:
        _resolve(catalog, surface=_surface())

    assert exc_info.value.code == ExpertErrorCode.EXPERT_TOOL_SURFACE_EMPTY
    assert exc_info.value.detail == {
        "actor_identity": "main",
        "registered_builtin": ["goal", "sub_agent"],
    }
