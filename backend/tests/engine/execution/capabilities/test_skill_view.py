from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace
from pathlib import Path

from prismclaw.assembly.experts.load_wiring import assemble_expert_load_result
from prismclaw.engine.execution.capabilities.catalog import RuntimeCatalog, SkillCatalogEntry
from prismclaw.engine.execution.capabilities.view import derive_skill_view
from prismclaw.engine.experts.scope import Scope
from prismclaw.engine.toolkit.registry.tool_runtime import ToolContext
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


def _names(entries: Iterable[SkillCatalogEntry], scope: Scope) -> set[str]:
    view = derive_skill_view(scope, entries)
    return set(view.surface.by_name)


def test_none_scope_has_only_base() -> None:
    entries = [_entry("base"), _entry("package", "legal-document")]

    assert _names(entries, Scope(kind="none")) == {"base"}


def test_expert_scope_has_base_plus_package() -> None:
    entries = [_entry("base"), _entry("review", "legal-document")]
    scope = Scope(kind="expert", owner="legal-document", tool_owners=frozenset({"legal-document"}))

    assert _names(entries, scope) == {"base", "review"}


def test_other_package_skill_absent() -> None:
    entries = [_entry("base"), _entry("review", "contract-review")]
    scope = Scope(kind="expert", owner="legal-document", tool_owners=frozenset({"legal-document"}))

    assert _names(entries, scope) == {"base"}


def test_selected_package_visible_without_expert() -> None:
    entries = [_entry("base"), _entry("review", "legal-document")]
    scope = Scope(kind="none", tool_owners=frozenset({"legal-document"}))

    assert _names(entries, scope) == {"base", "review"}


def test_visibility_comes_only_from_scope() -> None:
    """可见性只由专家作用域决定；用户侧与模型侧读同一份 surface。"""
    entries = [_entry("inside", "legal-document"), _entry("outside", "other")]
    scope = Scope(kind="expert", owner="legal-document", tool_owners=frozenset({"legal-document"}))

    view = derive_skill_view(scope, entries)

    assert "inside" in view.surface.by_name
    assert "outside" not in view.surface.by_name


def test_base_wins_on_name_conflict() -> None:
    base = _entry("shared")
    package = _entry("shared", "legal-document")
    scope = Scope(kind="expert", owner="legal-document", tool_owners=frozenset({"legal-document"}))

    view = derive_skill_view(scope, [package, base])

    assert view.surface.by_name["shared"] is base.manifest
    assert view.surface.by_owner[None] == ("shared",)
    # 被基础技能遮蔽的专家技能仍可按 qualified id 激活，因此仍计入 owner 清单。
    assert view.surface.by_owner["legal-document"] == ("shared",)
    assert view.surface.by_qualified_id["legal-document:shared"] is package.manifest


def test_cross_package_name_conflict_requires_qualified_identity() -> None:
    alpha = _entry("shared", "alpha")
    beta = _entry("shared", "beta")
    unique = _entry("alpha-only", "alpha")
    scope = Scope(kind="none", tool_owners=frozenset({"alpha", "beta"}))

    view = derive_skill_view(scope, [beta, unique, alpha])

    assert "shared" not in view.surface.by_name
    assert view.surface.by_owner["alpha"] == ("alpha-only", "shared")
    assert view.surface.by_owner["beta"] == ("shared",)
    assert view.surface.by_qualified_id["alpha:shared"] is alpha.manifest
    assert view.surface.by_qualified_id["beta:shared"] is beta.manifest
    assert view.surface.by_name["alpha-only"] is unique.manifest


def test_allowlist_only_narrows_current_expert_package() -> None:
    entries = [
        _entry("lead-only", "legal-document"),
        _entry("other-own-skill", "legal-document"),
        _entry("selected-skill", "contract-review"),
    ]
    scope = Scope(
        kind="expert",
        owner="legal-document",
        allowlist=frozenset({"lead-only"}),
        tool_owners=frozenset({"legal-document", "contract-review"}),
    )

    assert _names(entries, scope) == {"lead-only", "selected-skill"}


def test_rejected_scope_has_empty_surface() -> None:
    entries = [_entry("base"), _entry("review", "legal-document")]
    scope = Scope(kind="rejected", owner="legal-document", tool_owners=frozenset({"legal-document"}))

    view = derive_skill_view(scope, entries)

    assert not view.surface.by_name
    assert not view.surface.by_owner


def test_member_scope_view_differs_from_lead() -> None:
    entries = [
        _entry("base"),
        _entry("lead-only", "legal-document"),
        _entry("member-available", "legal-document"),
    ]
    lead_scope = Scope(
        kind="expert",
        owner="legal-document",
        expert_type="team",
        allowlist=frozenset({"lead-only"}),
        tool_owners=frozenset({"legal-document"}),
    )
    context = ToolContext(
        workspace_id="w",
        workspace_path=Path("/tmp"),
        session_scope=lead_scope,
        capability_catalog=RuntimeCatalog(skill_entries=tuple(entries)),
    )

    lead_view = context.skill_view()
    assert context.session_scope is not None
    context.session_scope = replace(context.session_scope, member=True)
    member_view = context.skill_view()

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
        to_entry(skill, package.name) for package in result.enabled for skill in package.skills
    )
    assert len(entries) > len(result.global_skills)

    view = derive_skill_view(Scope(kind="none"), entries)

    assert set(view.surface.by_name) == {skill.name for skill in result.global_skills}
