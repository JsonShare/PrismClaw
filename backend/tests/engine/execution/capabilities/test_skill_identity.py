from __future__ import annotations

import inspect
from pathlib import Path

import pytest

from prismclaw.engine.execution.capabilities import catalog as catalog_module
from prismclaw.engine.execution.capabilities.assembly import assemble_capability_catalog
from prismclaw.engine.execution.capabilities.catalog import RuntimeCatalog, SkillCatalogEntry
from prismclaw.engine.execution.capabilities.extension_manager import ExtensionManager
from prismclaw.engine.execution.capabilities.view import SkillView, derive_skill_view
from prismclaw.engine.execution.skills.runtime import SkillRuntime
from prismclaw.engine.execution.skills.scope_activation import resolve_in_scope
from prismclaw.engine.experts.loading.load_result import ExpertPackage, PackageLoadResult
from prismclaw.engine.experts.scope import Scope
from prismclaw.infra.config.capability_policy import CapabilityPolicySnapshot
from prismclaw.schema.agent.capability import ExpertCommandCapability
from prismclaw.schema.agent.domains import SkillSource
from prismclaw.schema.services.skills import SkillInvocation, SkillManifest, qualified_id


def _package(
    name: str,
    *,
    skills: list[SkillManifest],
    commands: list[ExpertCommandCapability] | None = None,
) -> ExpertPackage:
    return ExpertPackage(
        name=name,
        source="experts",
        path=f"/experts/{name}",
        skills=skills,
        commands=commands or [],
    )


class _Provider:
    def __init__(self, manifests: list[SkillManifest]) -> None:
        self._manifests = manifests

    def list_skills(self, workspace_path: str | None = None) -> list[SkillManifest]:
        return list(self._manifests)


def _entry(
    name: str,
    owner: str | None = None,
    *,
    body: str = "BODY",
    preload_skills: list[str] | None = None,
) -> SkillCatalogEntry:
    return SkillCatalogEntry(
        name=name,
        description=f"description of {name}",
        location=f"/{owner or 'base'}/{name}/SKILL.md",
        instructions=f"instructions for {owner or 'base'}:{name}",
        manifest=SkillManifest(
            name=name,
            body=body,
            file_path=f"/{owner or 'base'}/{name}/SKILL.md",
            preload_skills=preload_skills or [],
        ),
        expert_name=owner,
    )


def _view(entries: list[SkillCatalogEntry], scope: Scope) -> SkillView:
    return derive_skill_view(
        scope,
        entries,
        policy=CapabilityPolicySnapshot(version=1, states={}),
    )


def test_qualified_id_is_the_only_policy_key_rule() -> None:
    assert qualified_id(None, "shared") == "shared"
    assert qualified_id("ai-law", "shared") == "ai-law:shared"
    assert qualified_id("ai-law", "ai-law:shared") == "ai-law:ai-law:shared"


def test_exact_name_and_scope_reject_suffix_activation() -> None:
    entry = _entry("morph-ppt", "office")
    catalog = RuntimeCatalog(skill_entries=(entry,))
    view = _view([entry], Scope(kind="none", tool_owners=frozenset({"office"})))

    resolution = catalog.resolve_skill_reference("morph-ppt")
    selected, exact_error = resolve_in_scope(view, "morph-ppt")
    missing, missing_error = resolve_in_scope(view, "ppt")

    assert resolution.kind == "resolved"
    assert resolution.entry is entry
    assert selected is entry.manifest
    assert exact_error == ""
    assert missing is None
    assert missing_error == "skill_not_in_scope:ppt"


def test_resolution_is_single_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    entry = _entry("morph-ppt", "ppt")
    catalog = RuntimeCatalog(skill_entries=(entry,))
    original_resolve = catalog_module.resolve_skill_name
    calls: list[tuple[str, tuple[str, ...]]] = []

    def resolve_once(name: str, entries: list[SkillCatalogEntry]) -> str | None:
        calls.append((name, tuple(item.name for item in entries)))
        return original_resolve(name, entries)

    monkeypatch.setattr(catalog_module, "resolve_skill_name", resolve_once)

    resolution = catalog.resolve_skill_reference("ppt")

    assert resolution.kind == "not_found"
    assert resolution.entry is None
    assert calls == [("ppt", ("morph-ppt",))]
    for method in (
        RuntimeCatalog.resolve_skill_reference,
        RuntimeCatalog.get_skill_entry,
        RuntimeCatalog.resolve_skill_manifest,
        SkillRuntime.resolve_skill,
    ):
        assert "expert_prefer" not in inspect.signature(method).parameters


def test_duplicate_bare_name_without_scope_is_not_resolved_by_catalog_order() -> None:
    catalog = RuntimeCatalog(
        skill_entries=(_entry("shared", "alpha"), _entry("shared", "beta"))
    )

    with pytest.raises(LookupError, match="ambiguous across experts"):
        catalog.resolve_skill_reference("shared")


def test_workflow_preload_uses_the_current_skill_view(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    parent = _entry(
        "workflow",
        "alpha",
        body="WORKFLOW BODY",
        preload_skills=["shared", "outside"],
    )
    base = _entry("shared", body="BASE SHARED BODY")
    package = _entry("shared", "alpha", body="PACKAGE SHARED BODY")
    outside = _entry("outside", "beta", body="OUTSIDE BODY")
    entries = [parent, package, outside, base]
    catalog = RuntimeCatalog(skill_entries=tuple(entries))
    view = _view(
        entries,
        Scope(kind="expert", owner="alpha", tool_owners=frozenset({"alpha"})),
    )
    runtime = SkillRuntime(capability_catalog=catalog)
    monkeypatch.setattr(
        "prismclaw.engine.execution.skills.runtime._load_expert_profile",
        lambda _owner: "",
    )

    plan = runtime.build_skill_execution(
        SkillInvocation(skill_name="workflow", task_context="", source="model"),
        workspace_path=Path("/tmp"),
        resolved_entry=parent,
        skill_view=view,
    )
    rendered = "\n".join(str(message.get("content", "")) for message in plan.append_messages)

    assert "BASE SHARED BODY" in rendered
    assert "PACKAGE SHARED BODY" not in rendered
    assert "OUTSIDE BODY" not in rendered


def test_user_activation_preloads_children_in_scope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    parent = _entry(
        "user-workflow",
        body="USER WORKFLOW",
        preload_skills=["user-child"],
    )
    child = _entry(
        "user-child",
        body="USER CHILD BODY",
    )
    view = _view([parent, child], Scope(kind="none"))
    runtime = SkillRuntime(capability_catalog=RuntimeCatalog(skill_entries=(parent, child)))
    monkeypatch.setattr(
        "prismclaw.engine.execution.skills.runtime._load_expert_profile",
        lambda _owner: "",
    )

    plan = runtime.build_skill_execution(
        SkillInvocation(skill_name="user-workflow", task_context="", source="user"),
        workspace_path=Path("/tmp"),
        resolved_entry=parent,
        skill_view=view,
    )
    rendered = "\n".join(str(message.get("content", "")) for message in plan.append_messages)

    assert "USER CHILD BODY" in rendered


def test_preloads_require_a_skill_view() -> None:
    parent = _entry("workflow", body="WORKFLOW", preload_skills=["child"])
    runtime = SkillRuntime(capability_catalog=RuntimeCatalog(skill_entries=(parent,)))

    with pytest.raises(ValueError, match="skill_view is required"):
        runtime.build_skill_execution(
            SkillInvocation(skill_name="workflow", task_context="", source="model"),
            workspace_path=Path("/tmp"),
            resolved_entry=parent,
        )


def test_registry_keeps_cross_expert_duplicates_with_bare_manifest_names() -> None:
    original_a = SkillManifest(name="shared", pipeline_context={"marker": "alpha"})
    original_b = SkillManifest(
        name="shared",
        loaded_from="already-set",
        pipeline_context={"marker": "beta"},
    )
    manager = ExtensionManager()
    manager.register_loaded_expert(_package("alpha", skills=[original_a]))
    manager.register_loaded_expert(_package("beta", skills=[original_b]))

    assert set(manager.registry.skills) == {"alpha:shared", "beta:shared"}
    descriptors = manager.iter_skill_descriptors()
    assert len(descriptors) == 2
    assert all(descriptor.manifest.name == "shared" for descriptor in descriptors)
    assert all(not hasattr(descriptor, "canonical_id") for descriptor in descriptors)

    by_owner = {descriptor.expert_name: descriptor for descriptor in descriptors}
    assert by_owner["alpha"].manifest.source is SkillSource.EXPERT
    assert by_owner["alpha"].manifest.loaded_from == "alpha"
    assert by_owner["alpha"].pipeline_context == {"marker": "alpha"}
    assert by_owner["alpha"].pipeline_context is not original_a.pipeline_context
    assert by_owner["alpha"].manifest.pipeline_context is not original_a.pipeline_context
    assert by_owner["beta"].manifest.loaded_from == "already-set"


def test_assembly_dedupes_by_owner_and_name_across_all_sources() -> None:
    provider_base = SkillManifest(name="shared", body="PROVIDER BASE")
    global_base = SkillManifest(name="shared", body="GLOBAL BASE")
    expert_a = SkillManifest(name="shared", body="EXPERT A")
    expert_b = SkillManifest(name="shared", body="EXPERT B")
    duplicate_command = ExpertCommandCapability(
        name="shared", description="duplicate", body="COMMAND A"
    )
    unique_command = ExpertCommandCapability(
        name="command-only", description="unique", body="COMMAND ONLY"
    )
    manager = ExtensionManager()
    manager.load_from_load_result(
        PackageLoadResult(
            enabled=[
                _package(
                    "alpha",
                    skills=[expert_a],
                    commands=[duplicate_command, unique_command],
                ),
                _package("beta", skills=[expert_b]),
            ],
            global_skills=[global_base],
        )
    )

    catalog = assemble_capability_catalog(
        skill_provider=_Provider([provider_base]),
        extension_manager=manager,
        mcp_skill_manifests_builder=lambda: [
            SkillManifest(name="shared", body="MCP DUPLICATE"),
            SkillManifest(name="server:prompt", body="MCP UNIQUE"),
        ],
    )
    entries = catalog.list_skill_entries()
    identities = [(entry.expert_name, entry.name) for entry in entries]

    assert set(identities) == {
        (None, "shared"),
        ("alpha", "shared"),
        ("beta", "shared"),
        ("alpha", "command-only"),
        (None, "server:prompt"),
    }
    assert len(identities) == len(set(identities)) == 5
    assert [(entry.name, entry.expert_name or "") for entry in entries] == sorted(
        (entry.name, entry.expert_name or "") for entry in entries
    )

    shared = {(entry.expert_name, entry.name): entry for entry in entries}
    assert shared[(None, "shared")].manifest.body == "PROVIDER BASE"
    assert shared[("alpha", "shared")].manifest.body == "EXPERT A"
    assert shared[("beta", "shared")].manifest.body == "EXPERT B"
    assert shared[("alpha", "shared")].origin == SkillSource.EXPERT.value
    assert shared[(None, "server:prompt")].origin == "mcp"


def test_body_and_pipeline_metadata_follow_manifest_identity(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    manifest_a = SkillManifest(
        name="shared",
        body=None,
        file_path=str(tmp_path / "a.md"),
        pipeline_context={"marker": "wrong-a"},
    )
    manifest_b = SkillManifest(
        name="shared",
        body=None,
        file_path=str(tmp_path / "b.md"),
        pipeline_context={"marker": "wrong-b"},
    )
    manager = ExtensionManager()
    manager.register_loaded_expert(_package("alpha", skills=[manifest_a]))
    manager.register_loaded_expert(_package("beta", skills=[manifest_b]))
    descriptor_a = manager.registry.skills["alpha:shared"]
    descriptor_b = manager.registry.skills["beta:shared"]
    descriptor_a.pipeline_context = {"marker": "A"}
    descriptor_b.pipeline_context = {"marker": "B"}
    source_a = descriptor_a.manifest
    source_b = descriptor_b.manifest
    assert source_a is not None and source_b is not None

    parsed_paths: list[str] = []

    def parse(path: str) -> SkillManifest:
        parsed_paths.append(path)
        marker = "raw-a" if path == source_a.file_path else "raw-b"
        return SkillManifest(name="shared", body=marker, file_path=path)

    runtime = SkillRuntime(
        descriptor_registry=manager.registry,
        skill_parser=parse,
    )

    def apply_pipeline(manifest: SkillManifest, ctx: dict[str, object]) -> str:
        return f"{manifest.body}|{ctx['marker']}"

    monkeypatch.setattr(runtime, "_apply_delayed_pipeline", apply_pipeline)

    assert runtime._get_pipeline_context(source_a) == {"marker": "A"}
    assert runtime._get_pipeline_context(source_b) == {"marker": "B"}
    loaded_a = runtime._ensure_body_loaded(source_a)
    assert loaded_a is source_a
    assert loaded_a.body == "raw-a|A"
    assert descriptor_a.manifest is source_a
    assert descriptor_b.manifest is source_b
    assert source_b.body is None

    loaded_b = runtime._ensure_body_loaded(source_b)
    assert loaded_b is source_b
    assert loaded_b.body == "raw-b|B"
    assert descriptor_b.manifest is source_b

    assert runtime._ensure_body_loaded(source_a) is source_a
    assert parsed_paths == [source_a.file_path, source_b.file_path]
