from __future__ import annotations

import copy
from collections.abc import Iterable
from dataclasses import replace
from pathlib import Path

from prismclaw.assembly.experts.load_wiring import assemble_expert_load_result
from prismclaw.engine.execution.capabilities.catalog import RuntimeCatalog, SkillCatalogEntry
from prismclaw.engine.execution.capabilities.view import derive_skill_view
from prismclaw.engine.experts.scope import Scope
from prismclaw.engine.toolkit.registry.tool_runtime import ToolContext
from prismclaw.infra.config.capability_policy import (
    CapabilityPolicyEntry,
    CapabilityPolicySnapshot,
)
from prismclaw.schema.services.skills import SkillManifest

BACKEND_ROOT = Path(__file__).resolve().parents[4]
EXPERTS_ROOT = BACKEND_ROOT / ".prismclaw" / "experts"
BASE_SKILLS_ROOT = BACKEND_ROOT / ".prismclaw" / "skills"


def _entry(
    name: str,
    owner: str | None = None,
) -> SkillCatalogEntry:
    manifest = SkillManifest(name=name)
    return SkillCatalogEntry(
        name=name,
        description=name,
        location=f"/{name}/SKILL.md",
        instructions="",
        manifest=manifest,
        expert_name=owner,
    )


def _policy(*disabled: str) -> CapabilityPolicySnapshot:
    states = {
        ("skill", module_id): CapabilityPolicyEntry(
            kind="skill",
            module_id=module_id,
            enabled=False,
            reason="disabled by test",
            source="override",
        )
        for module_id in disabled
    }
    return CapabilityPolicySnapshot(version=1, states=states)


def _names(entries: Iterable[SkillCatalogEntry], scope: Scope) -> set[str]:
    view = derive_skill_view(scope, entries, policy=_policy())
    return set(view.surface.by_name)


def test_none_scope_has_only_base() -> None:
    entries = [_entry("base"), _entry("package", "ai-law")]

    assert _names(entries, Scope(kind="none")) == {"base"}


def test_expert_scope_has_base_plus_package() -> None:
    entries = [_entry("base"), _entry("review", "ai-law")]
    scope = Scope(kind="expert", owner="ai-law", tool_owners=frozenset({"ai-law"}))

    assert _names(entries, scope) == {"base", "review"}


def test_other_package_skill_absent() -> None:
    entries = [_entry("base"), _entry("review", "contract-law")]
    scope = Scope(kind="expert", owner="ai-law", tool_owners=frozenset({"ai-law"}))

    assert _names(entries, scope) == {"base"}


def test_selected_package_visible_without_expert() -> None:
    entries = [_entry("base"), _entry("review", "ai-law")]
    scope = Scope(kind="none", tool_owners=frozenset({"ai-law"}))

    assert _names(entries, scope) == {"base", "review"}


def test_policy_disabled_skill_absent_from_surface() -> None:
    entries = [_entry("base"), _entry("review", "ai-law")]
    scope = Scope(kind="expert", owner="ai-law", tool_owners=frozenset({"ai-law"}))

    view = derive_skill_view(
        scope,
        entries,
        policy=_policy("base", "ai-law:review"),
    )

    assert not view.surface.by_name


def test_visibility_comes_only_from_scope() -> None:
    """可见性只由专家作用域决定；用户侧与模型侧读同一份 surface。"""
    entries = [_entry("inside", "ai-law"), _entry("outside", "other")]
    scope = Scope(kind="expert", owner="ai-law", tool_owners=frozenset({"ai-law"}))

    view = derive_skill_view(scope, entries, policy=_policy())

    assert "inside" in view.surface.by_name
    assert "outside" not in view.surface.by_name


def test_base_wins_on_name_conflict() -> None:
    base = _entry("shared")
    package = _entry("shared", "ai-law")
    scope = Scope(kind="expert", owner="ai-law", tool_owners=frozenset({"ai-law"}))

    view = derive_skill_view(scope, [package, base], policy=_policy())

    assert view.surface.by_name["shared"] is base.manifest
    assert view.surface.by_owner[None] == ("shared",)
    assert "ai-law" not in view.surface.by_owner


def test_cross_package_name_conflict_requires_qualified_identity() -> None:
    alpha = _entry("shared", "alpha")
    beta = _entry("shared", "beta")
    unique = _entry("alpha-only", "alpha")
    scope = Scope(kind="none", tool_owners=frozenset({"alpha", "beta"}))

    view = derive_skill_view(scope, [beta, unique, alpha], policy=_policy())

    assert "shared" not in view.surface.by_name
    assert "shared" not in view.surface.by_owner.get("alpha", ())
    assert "shared" not in view.surface.by_owner.get("beta", ())
    assert view.surface.by_qualified_id["alpha:shared"] is alpha.manifest
    assert view.surface.by_qualified_id["beta:shared"] is beta.manifest
    assert view.surface.by_name["alpha-only"] is unique.manifest


def test_allowlist_only_narrows_current_expert_package() -> None:
    entries = [
        _entry("lead-only", "ai-law"),
        _entry("other-own-skill", "ai-law"),
        _entry("selected-skill", "contract-law"),
    ]
    scope = Scope(
        kind="expert",
        owner="ai-law",
        allowlist=frozenset({"lead-only"}),
        tool_owners=frozenset({"ai-law", "contract-law"}),
    )

    assert _names(entries, scope) == {"lead-only", "selected-skill"}


def test_rejected_scope_has_empty_surface() -> None:
    entries = [_entry("base"), _entry("review", "ai-law")]
    scope = Scope(kind="rejected", owner="ai-law", tool_owners=frozenset({"ai-law"}))

    view = derive_skill_view(scope, entries, policy=_policy())

    assert not view.surface.by_name
    assert not view.surface.by_owner


def test_member_scope_view_differs_from_lead() -> None:
    entries = [
        _entry("base"),
        _entry("lead-only", "ai-law"),
        _entry("member-available", "ai-law"),
    ]
    lead_scope = Scope(
        kind="expert",
        owner="ai-law",
        expert_type="team",
        allowlist=frozenset({"lead-only"}),
        tool_owners=frozenset({"ai-law"}),
    )
    context = ToolContext(
        workspace_id="w",
        workspace_path=Path("/tmp"),
        session_scope=lead_scope,
        capability_catalog=RuntimeCatalog(skill_entries=tuple(entries)),
        capability_policy=_policy(),
    )

    lead_view = context.skill_view()
    assert context.session_scope is not None
    context.session_scope = replace(context.session_scope, member=True)
    member_view = context.skill_view()
    child_context = copy.deepcopy(context)

    assert child_context.capability_policy is context.capability_policy
    assert set(lead_view.surface.by_name) == {"base", "lead-only"}
    assert set(member_view.surface.by_name) == {"base", "lead-only", "member-available"}


async def test_none_scope_exposes_real_global_skill_set() -> None:
    """真实目录装配：未选专家时可见面恰为全局基础技能全集。

    fixture 化的 ``_entry`` 只能验证过滤逻辑；这里同时喂入全局与包内技能，
    才能验证「包内技能在未选专家时不可见」，且不写死任何数量。
    """
    result = await assemble_expert_load_result(
        directories=[EXPERTS_ROOT], extra_skill_dirs=[BASE_SKILLS_ROOT]
    )

    assert result.errors == []
    assert result.global_skills

    def to_entry(manifest: SkillManifest, owner: str | None) -> SkillCatalogEntry:
        return SkillCatalogEntry(
            name=manifest.name,
            description=manifest.description,
            location=manifest.file_path,
            instructions="",
            manifest=manifest,
            expert_name=owner,
        )

    entries = [to_entry(skill, None) for skill in result.global_skills]
    entries.extend(
        to_entry(skill, package.name)
        for package in result.enabled
        for skill in package.skills
    )
    assert len(entries) > len(result.global_skills)

    view = derive_skill_view(Scope(kind="none"), entries, policy=_policy())

    assert set(view.surface.by_name) == {skill.name for skill in result.global_skills}
