"""P0 回归：交付型技能的唯一结论入口必须在受限专家工具面可见、可调、可搜索。

历史故障：唯一工具注册在 builtin 但不在 EXPERT_MODE_TOOLS 白名单里，
ExpertToolSurfaceReducer 会把它 deny 成不可见/不可调用/不可搜索，
导致合同审查必然零产物。此测试走真实 ToolRegistry + 真实治理链。
"""

from __future__ import annotations

from prismclaw.engine.execution.tools.expert_mode import EXPERT_MODE_TOOLS
from prismclaw.engine.experts.scope import ToolSurface
from prismclaw.engine.toolkit.registry.builtin import register_builtin_tools
from prismclaw.engine.toolkit.registry.governance import (
    _CORE_VISIBLE_TOOLS,
    _UNIVERSAL_TOOLS,
    resolve_registry_tool_governance,
)
from prismclaw.engine.toolkit.registry.registry import ToolRegistry


def test_submit_tool_visible_under_restricted_expert_surface() -> None:
    registry = ToolRegistry()
    register_builtin_tools(registry, resolver=object())
    surface = ToolSurface(
        active=EXPERT_MODE_TOOLS,
        deferred=EXPERT_MODE_TOOLS,
        member=EXPERT_MODE_TOOLS,
        restricted=True,
    )
    resolved = resolve_registry_tool_governance(
        registry,
        skill_invocation=None,
        tool_surface=surface,
    )
    assert "submit_review_findings" in resolved.visible_tools_for_llm
    assert "submit_review_findings" in resolved.callable_tools
    assert "submit_review_findings" in resolved.searchable_tools


def test_unrestricted_surface_also_keeps_submit_tool() -> None:
    registry = ToolRegistry()
    register_builtin_tools(registry, resolver=object())
    resolved = resolve_registry_tool_governance(
        registry,
        skill_invocation=None,
        tool_surface=None,
    )
    assert "submit_review_findings" in resolved.callable_tools


def test_core_visible_and_universal_sets_include_submit_tool() -> None:
    assert "submit_review_findings" in _CORE_VISIBLE_TOOLS
    assert "submit_review_findings" in _UNIVERSAL_TOOLS
    assert _UNIVERSAL_TOOLS <= _CORE_VISIBLE_TOOLS
