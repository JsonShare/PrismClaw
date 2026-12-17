"""文档审阅与讨论单提交工具的真实治理链测试。"""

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
from prismclaw.schema.services.skills import SkillIdentity, SkillInvocationState


def _registry() -> ToolRegistry:
    registry = ToolRegistry()
    register_builtin_tools(registry, resolver=object())
    return registry


def _surface() -> ToolSurface:
    return ToolSurface(
        active=EXPERT_MODE_TOOLS,
        deferred=EXPERT_MODE_TOOLS,
        member=EXPERT_MODE_TOOLS,
        restricted=True,
    )


def _invocation(allowed: list[str]) -> SkillInvocationState:
    return SkillInvocationState(
        skill_name="commercial-review-workflow",
        allowed_tools_override=allowed,
        is_active=True,
        identities=[SkillIdentity(name="commercial-review-workflow", expert_name="contract-review")],
    )


def test_review_tool_requires_skill_whitelist_even_on_expert_surface() -> None:
    registry = _registry()
    hidden = resolve_registry_tool_governance(
        registry, skill_invocation=None, tool_surface=_surface()
    )
    assert "submit_document_review" not in hidden.visible_tools_for_llm
    assert "submit_document_review" not in hidden.callable_tools
    assert "submit_document_review" not in hidden.searchable_tools

    unlocked = resolve_registry_tool_governance(
        registry,
        skill_invocation=_invocation(["submit_document_review"]),
        tool_surface=_surface(),
    )
    assert "submit_document_review" in unlocked.visible_tools_for_llm
    assert "submit_document_review" in unlocked.callable_tools
    assert "submit_document_review" in unlocked.searchable_tools


def test_review_tool_is_hidden_from_subagents() -> None:
    resolved = resolve_registry_tool_governance(
        _registry(),
        skill_invocation=_invocation(["submit_document_review"]),
        tool_surface=_surface(),
        subagent_depth=1,
    )
    assert "submit_document_review" not in resolved.visible_tools_for_llm
    assert "submit_document_review" not in resolved.callable_tools
    assert "submit_document_review" not in resolved.searchable_tools


def test_legal_team_member_policy_hides_review_submit() -> None:
    from prismclaw.engine.experts.loading.load_result import ExpertPackage
    from prismclaw.engine.experts.manifest.manifest import read_package_manifest
    from prismclaw.engine.experts.scope import (
        apply_member_tool_policy,
        build_dispatch_scope,
        tool_surface_for_expert,
    )

    root = Path(__file__).parents[3] / ".prismclaw/experts/contract-dispute-team"
    package = ExpertPackage(
        name="contract-dispute-team",
        source="test",
        path=str(root),
        root_path=root,
        manifest=read_package_manifest(root),
    )
    surface = tool_surface_for_expert(package)
    assert "submit_document_review" in surface.active
    assert "submit_document_review" not in surface.member

    member_scope = apply_member_tool_policy(_scope(package, member=False))
    resolved_member = resolve_registry_tool_governance(
        _registry(),
        skill_invocation=None,
        tool_surface=member_scope.tool_surface,
        subagent_depth=1,
    )
    assert "submit_document_review" not in resolved_member.callable_tools

    dispatch_scope = build_dispatch_scope(
        owner="contract-dispute-team",
        expert_type="team",
        disabled_member_tools=package.manifest.member_disabled_tools,
    )
    resolved_dispatch = resolve_registry_tool_governance(
        _registry(), skill_invocation=None, tool_surface=dispatch_scope.tool_surface,
        subagent_depth=1,
    )
    assert "submit_document_review" not in resolved_dispatch.callable_tools


def _scope(package, *, member: bool):
    from prismclaw.engine.experts.scope import Scope, tool_surface_for_expert

    return Scope(
        kind="expert",
        owner=package.name,
        expert_type="team",
        tool_surface=tool_surface_for_expert(package),
        expert=package,
        member=member,
    )


def test_discussion_sheet_remains_narrow_opt_in() -> None:
    skill = (
        Path(__file__).parents[3]
        / ".prismclaw/experts/case-analysis-med/skills/clinical-case-review/SKILL.md"
    ).read_text(encoding="utf-8")
    frontmatter, body = skill.split("---", 2)[1:]
    assert "delivery_contract:" not in frontmatter
    assert "allowed_tools:" not in frontmatter
    assert "仅当用户明确要求" in body
    assert "submit_discussion_sheet" in body


def test_review_tool_is_not_universal_or_core_visible() -> None:
    assert "submit_document_review" not in _UNIVERSAL_TOOLS
    assert "submit_document_review" not in _CORE_VISIBLE_TOOLS
    assert "submit_discussion_sheet" not in _UNIVERSAL_TOOLS
    assert "submit_discussion_sheet" not in _CORE_VISIBLE_TOOLS
