from prismclaw.engine.execution.capabilities.catalog import (
    RuntimeCatalog,
    SkillCatalogEntry,
)
from prismclaw.engine.execution.capabilities.view import derive_skill_view
from prismclaw.engine.execution.state.streaming import _route_skill_hints
from prismclaw.engine.experts.scope import Scope
from prismclaw.infra.config.capability_policy import CapabilityPolicySnapshot
from prismclaw.schema.services.skills import SkillManifest


def _entry(
    name: str,
    owner: str,
) -> SkillCatalogEntry:
    return SkillCatalogEntry(
        name=name,
        description=f"{name} description",
        location=f"/{owner}/{name}/SKILL.md",
        instructions="",
        manifest=SkillManifest(name=name),
        expert_name=owner,
    )


def test_streaming_hints_exclude_unenabled_package() -> None:
    entries = [
        _entry("shared-alpha", "ai-law"),
        _entry("shared-beta", "ai-law"),
        _entry("shared-secret", "contract-law"),
    ]
    catalog = RuntimeCatalog(skill_entries=tuple(entries))
    view = derive_skill_view(
        Scope(kind="expert", owner="ai-law", tool_owners=frozenset({"ai-law"})),
        catalog.list_skill_entries(),
        policy=CapabilityPolicySnapshot(version=1, states={}),
    )

    hints = _route_skill_hints(
        user_message="shared",
        capability_catalog=catalog,
        view=view,
        workspace_path="/tmp",
    )

    rendered = "\n".join(hints)
    assert "shared-alpha" in rendered
    assert "shared-beta" in rendered
    assert "shared-secret" not in rendered
