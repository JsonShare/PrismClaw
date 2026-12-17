from prismclaw.engine.execution.capabilities.catalog import (
    RuntimeCatalog,
    SkillCatalogEntry,
)
from prismclaw.engine.execution.capabilities.discovery_runtime import (
    SkillDiscoveryRuntime,
)
from prismclaw.engine.execution.capabilities.view import SkillView, derive_skill_view
from prismclaw.engine.execution.skills.scope_activation import resolve_designated_in_scope
from prismclaw.engine.experts.scope import Scope
from prismclaw.schema.services.skills import SkillManifest, qualified_id


def _entry(
    name: str,
    owner: str | None = None,
    description: str | None = None,
) -> SkillCatalogEntry:
    text = description or f"{name} description"
    return SkillCatalogEntry(
        name=name,
        description=text,
        location=f"/{owner or 'base'}/{name}/SKILL.md",
        instructions="",
        manifest=SkillManifest(name=name, description=text),
        expert_name=owner,
        expert_description=f"{owner} package",
    )


def _multi_owner_view(catalog: RuntimeCatalog, *owners: str) -> SkillView:
    scope = Scope(kind="none", tool_owners=frozenset(owners))
    return derive_skill_view(scope, catalog.list_skill_entries())


def test_search_and_fallback_use_only_supplied_surface() -> None:
    entries = [
        _entry("base"),
        _entry("review", "legal-document"),
        _entry("review", "contract-review"),
        _entry("manual", "legal-document"),
    ]
    catalog = RuntimeCatalog(skill_entries=tuple(entries))
    scope = Scope(kind="expert", owner="legal-document", tool_owners=frozenset({"legal-document"}))
    view = derive_skill_view(
        scope,
        catalog.list_skill_entries(),
    )
    runtime = SkillDiscoveryRuntime(capability_catalog=catalog)

    matches = runtime.search(
        "review",
        surface=view.surface,
    )
    fallback = runtime.list_all(surface=view.surface)

    assert [match.name for match in matches] == ["review"]
    assert matches[0].expert_name == "legal-document"
    assert matches[0].skill_ref == "legal-document:review"
    assert {entry.name for entry in fallback} == {"base", "review", "manual"}


def test_search_equals_activatable() -> None:
    entries = [
        _entry(
            f"skill-{index:02d}",
            (None, "legal-document", "contract-review", "legal-document")[index % 4],
        )
        for index in range(20)
    ]
    catalog = RuntimeCatalog(skill_entries=tuple(entries))
    scope = Scope(kind="expert", owner="legal-document", tool_owners=frozenset({"legal-document"}))
    view = derive_skill_view(
        scope,
        catalog.list_skill_entries(),
    )
    runtime = SkillDiscoveryRuntime(capability_catalog=catalog)

    for entry in entries:
        matches = runtime.search(
            entry.name,
            surface=view.surface,
            limit=20,
        )
        expected_ref = qualified_id(entry.expert_name, entry.name)
        searchable = any(match.skill_ref == expected_ref for match in matches)
        manifest, _ = resolve_designated_in_scope(view, expected_ref)
        assert searchable == (manifest is not None), expected_ref


def test_cross_package_duplicate_names_are_searchable_by_qualified_id() -> None:
    entries = [
        _entry("review", "contract-review", "合同审查 contract review"),
        _entry("review", "equity-dispute", "公司治理 corporate governance"),
    ]
    catalog = RuntimeCatalog(skill_entries=tuple(entries))
    view = _multi_owner_view(catalog, "contract-review", "equity-dispute")
    runtime = SkillDiscoveryRuntime(capability_catalog=catalog)

    matches = runtime.search(
        "review", surface=view.surface, limit=20
    )

    assert {match.skill_ref for match in matches} == {
        "contract-review:review",
        "equity-dispute:review",
    }


def test_exact_qualified_id_ranks_only_its_owner_first() -> None:
    entries = [
        _entry("review", "contract-review", "合同审查 contract review"),
        _entry("review", "equity-dispute", "公司治理 corporate governance"),
    ]
    catalog = RuntimeCatalog(skill_entries=tuple(entries))
    view = _multi_owner_view(catalog, "contract-review", "equity-dispute")
    runtime = SkillDiscoveryRuntime(capability_catalog=catalog)

    matches = runtime.search(
        "equity-dispute:review",
        surface=view.surface,
        limit=2,
    )

    assert [match.skill_ref for match in matches][0] == "equity-dispute:review"


def test_bilingual_fusion_keeps_candidate_ranked_sixth_in_both_languages() -> None:
    entries = [
        _entry(f"zh-{index}", None, "中文词 合同审查")
        for index in range(5)
    ]
    entries.extend(
        _entry(f"en-{index}", None, "pivot table spreadsheet")
        for index in range(5)
    )
    entries.append(_entry("zz-bilingual-target", None, "中文词 pivot table"))
    catalog = RuntimeCatalog(skill_entries=tuple(entries))
    view = derive_skill_view(Scope(kind="none"), catalog.list_skill_entries())
    runtime = SkillDiscoveryRuntime(capability_catalog=catalog)

    matches = runtime.search_bilingual(
        "中文词",
        "pivot table",
        surface=view.surface,
        limit=5,
    )

    assert matches[0].skill_ref == "zz-bilingual-target"


def test_bilingual_fusion_preserves_exact_qualified_id_priority() -> None:
    entries = [
        _entry("review", "aaa-law", "合同审查"),
        _entry("review", "zz-law", "contract review"),
    ]
    catalog = RuntimeCatalog(skill_entries=tuple(entries))
    view = _multi_owner_view(catalog, "aaa-law", "zz-law")
    runtime = SkillDiscoveryRuntime(capability_catalog=catalog)

    matches = runtime.search_bilingual(
        "合同审查",
        "zz-law:review",
        surface=view.surface,
        limit=2,
    )

    assert matches[0].skill_ref == "zz-law:review"


def test_fallback_returns_more_than_legacy_forty_item_cap() -> None:
    entries = [_entry(f"skill-{index:02d}") for index in range(41)]
    catalog = RuntimeCatalog(skill_entries=tuple(entries))
    view = derive_skill_view(Scope(kind="none"), catalog.list_skill_entries())
    runtime = SkillDiscoveryRuntime(capability_catalog=catalog)

    matches = runtime.list_all(surface=view.surface)

    assert len(matches) == 41
