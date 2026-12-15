"""P0 回归：交付型技能的唯一结论入口必须在受限专家工具面可见、可调、可搜索。

历史故障：唯一工具注册在 builtin 但不在 EXPERT_MODE_TOOLS 白名单里，
ExpertToolSurfaceReducer 会把它 deny 成不可见/不可调用/不可搜索，
导致合同审查必然零产物。此测试走真实 ToolRegistry + 真实治理链。
"""

from __future__ import annotations

from pathlib import Path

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
    for name in ("submit_review_findings", "submit_discussion_sheet"):
        assert name in resolved.visible_tools_for_llm
        assert name in resolved.callable_tools
        assert name in resolved.searchable_tools


def test_discussion_sheet_is_hidden_from_subagent_evidence_path() -> None:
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
        subagent_depth=1,
    )

    assert "submit_discussion_sheet" not in resolved.visible_tools_for_llm
    assert "submit_discussion_sheet" not in resolved.callable_tools
    assert "submit_discussion_sheet" not in resolved.searchable_tools
    assert "submit_review_findings" in resolved.callable_tools


def test_legal_team_member_policy_hides_review_submit_from_real_governance() -> None:
    from pathlib import Path

    from prismclaw.engine.experts.manifest.manifest import read_package_manifest
    from prismclaw.engine.experts.scope import (
        apply_member_tool_policy,
        build_dispatch_scope,
        tool_surface_for_expert,
    )
    from prismclaw.engine.experts.loading.load_result import ExpertPackage

    root = (
        Path(__file__).parents[3]
        / ".prismclaw/experts/legal-team"
    )
    package = ExpertPackage(
        name="legal-team",
        source="test",
        path=str(root),
        root_path=root,
        manifest=read_package_manifest(root),
    )
    registry = ToolRegistry()
    register_builtin_tools(registry, resolver=object())
    surface = tool_surface_for_expert(package)
    assert "submit_review_findings" in surface.active
    assert "submit_review_findings" not in surface.member

    member_scope = apply_member_tool_policy(
        resolve_scope_for_test(package, member=False)
    )
    resolved_member = resolve_registry_tool_governance(
        registry,
        skill_invocation=None,
        tool_surface=member_scope.tool_surface,
        subagent_depth=1,
    )
    assert "submit_review_findings" not in resolved_member.visible_tools_for_llm
    assert "submit_review_findings" not in resolved_member.callable_tools
    assert "submit_review_findings" not in resolved_member.searchable_tools

    dispatch_scope = build_dispatch_scope(
        owner="legal-team",
        expert_type="team",
        disabled_member_tools=package.manifest.member_disabled_tools,
    )
    resolved_dispatch = resolve_registry_tool_governance(
        registry,
        skill_invocation=None,
        tool_surface=dispatch_scope.tool_surface,
        subagent_depth=1,
    )
    assert "submit_review_findings" not in resolved_dispatch.callable_tools

    resolved_lead = resolve_registry_tool_governance(
        registry,
        skill_invocation=None,
        tool_surface=surface,
    )
    assert "submit_review_findings" in resolved_lead.callable_tools


def resolve_scope_for_test(package, *, member: bool):
    # 直接构造最小 Scope，避免为了工具面测试伪造完整会话 catalog。
    from prismclaw.engine.experts.scope import Scope, tool_surface_for_expert

    return Scope(
        kind="expert",
        owner=package.name,
        expert_type="team",
        tool_surface=tool_surface_for_expert(package),
        expert=package,
        member=member,
    )


def test_unrestricted_surface_also_keeps_submit_tool() -> None:
    registry = ToolRegistry()
    register_builtin_tools(registry, resolver=object())
    resolved = resolve_registry_tool_governance(
        registry,
        skill_invocation=None,
        tool_surface=None,
    )
    assert "submit_discussion_sheet" in resolved.callable_tools


def test_clinical_case_skill_keeps_discussion_sheet_as_narrow_opt_in() -> None:
    skill = (
        Path(__file__).parents[3]
        / ".prismclaw/experts/case-analysis-med/skills/clinical-case-review/SKILL.md"
    ).read_text(encoding="utf-8")
    frontmatter, body = skill.split("---", 2)[1:]

    assert "delivery_contract:" not in frontmatter
    assert "allowed_tools:" not in frontmatter
    assert "仅当用户明确要求" in body
    assert "submit_discussion_sheet" in body
    assert "普通病例分析" in body


def test_submit_schema_requires_source_ref_and_has_no_legacy_selector() -> None:
    from prismclaw.engine.toolkit.office.submit_review_findings import (
        SubmitReviewFindingsTool,
    )

    parameters = SubmitReviewFindingsTool.parameters
    assert parameters["required"] == ["source_ref", "findings", "review"]
    assert set(parameters["properties"]) == {"source_ref", "findings", "review"}
    assert parameters["additionalProperties"] is False


def test_core_visible_and_universal_sets_include_review_submit_tool() -> None:
    assert "submit_review_findings" in _CORE_VISIBLE_TOOLS
    assert "submit_review_findings" in _UNIVERSAL_TOOLS
    assert _UNIVERSAL_TOOLS <= _CORE_VISIBLE_TOOLS
    # 讨论单是病例技能的窄能力，不提升为所有技能的通用/核心工具。
    assert "submit_discussion_sheet" not in _UNIVERSAL_TOOLS
    assert "submit_discussion_sheet" not in _CORE_VISIBLE_TOOLS
