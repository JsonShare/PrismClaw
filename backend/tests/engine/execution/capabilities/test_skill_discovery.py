from pathlib import Path

from prismclaw.engine.execution.capabilities.catalog import (
    RuntimeCatalog,
    SkillCatalogEntry,
)
from prismclaw.engine.execution.capabilities.discovery_runtime import (
    SkillDiscoveryRuntime,
)
from prismclaw.engine.execution.capabilities.view import derive_skill_view
from prismclaw.engine.execution.skills.scope_activation import resolve_in_scope
from prismclaw.engine.experts.scope import Scope
from prismclaw.infra.config.capability_policy import CapabilityPolicySnapshot
from prismclaw.schema.services.skills import SkillManifest


def _entry(
    name: str,
    owner: str | None = None,
) -> SkillCatalogEntry:
    return SkillCatalogEntry(
        name=name,
        description=f"{name} description",
        location=f"/{owner or 'base'}/{name}/SKILL.md",
        instructions="",
        manifest=SkillManifest(name=name),
        expert_name=owner,
        expert_description=f"{owner} package",
    )


def test_search_and_fallback_use_only_supplied_surface() -> None:
    entries = [
        _entry("base"),
        _entry("review", "ai-law"),
        _entry("review", "contract-law"),
        _entry("manual", "ai-law"),
    ]
    catalog = RuntimeCatalog(skill_entries=tuple(entries))
    scope = Scope(kind="expert", owner="ai-law", tool_owners=frozenset({"ai-law"}))
    view = derive_skill_view(
        scope,
        catalog.list_skill_entries(),
        policy=CapabilityPolicySnapshot(version=1, states={}),
    )
    runtime = SkillDiscoveryRuntime(capability_catalog=catalog)

    matches = runtime.search(
        "review",
        surface=view.surface,
        workspace_path=Path("/tmp"),
    )
    fallback = runtime.list_all(surface=view.surface, workspace_path=Path("/tmp"))

    assert [match.name for match in matches] == ["review"]
    assert matches[0].expert_name == "ai-law"
    assert matches[0].location == "/ai-law/review/SKILL.md"
    assert {entry.name for entry in fallback} == {"base", "review", "manual"}


def test_search_equals_activatable() -> None:
    entries = [
        _entry(
            f"skill-{index:02d}",
            (None, "ai-law", "contract-law", "ai-law")[index % 4],
        )
        for index in range(20)
    ]
    catalog = RuntimeCatalog(skill_entries=tuple(entries))
    scope = Scope(kind="expert", owner="ai-law", tool_owners=frozenset({"ai-law"}))
    view = derive_skill_view(
        scope,
        catalog.list_skill_entries(),
        policy=CapabilityPolicySnapshot(version=1, states={}),
    )
    runtime = SkillDiscoveryRuntime(capability_catalog=catalog)

    for entry in entries:
        matches = runtime.search(
            entry.name,
            surface=view.surface,
            workspace_path=Path("/tmp"),
            limit=20,
        )
        searchable = any(match.name == entry.name for match in matches)
        manifest, _ = resolve_in_scope(view, entry.name)
        assert searchable == (manifest is not None), entry.name
