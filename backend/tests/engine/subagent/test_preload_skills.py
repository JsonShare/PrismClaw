"""成员 md `skills:`（preload_skills）只从当前 SkillView 预载。"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from prismclaw.assembly.experts.load_wiring import assemble_expert_load_result
from prismclaw.engine.execution.capabilities.catalog import SkillCatalogEntry
from prismclaw.engine.execution.capabilities.view import SkillView, derive_skill_view
from prismclaw.engine.experts.scope import Scope
from prismclaw.engine.subagent.definition.manifest import AgentManifest
from prismclaw.engine.subagent.prompting import resolve_preloaded_skill_context
from prismclaw.schema.services.skills import SkillManifest


class _FakeSkillRuntime:
    def __init__(self, *, loaded_body: str = "LOADED BODY") -> None:
        self.loaded_body = loaded_body
        self.loaded: list[SkillManifest] = []

    def _ensure_body_loaded(self, skill: SkillManifest) -> SkillManifest:
        self.loaded.append(skill)
        return skill.model_copy(update={"body": self.loaded_body})


def _manifest(*names: str) -> AgentManifest:
    return AgentManifest(name="member", description="member agent", skills=list(names))


def _skill(
    name: str,
    body: str | None,
) -> SkillManifest:
    return SkillManifest(
        name=name,
        description=f"desc {name}",
        body=body,
        source="skill",
        file_path=f"/skills/{name}/SKILL.md",
    )


def _entry(skill: SkillManifest, owner: str | None = None) -> SkillCatalogEntry:
    return SkillCatalogEntry(
        name=skill.name,
        description=skill.description,
        location=skill.file_path,
        instructions=skill.body or "",
        manifest=skill,
        expert_name=owner,
    )


def _view(entries: list[SkillCatalogEntry], scope: Scope) -> SkillView:
    return derive_skill_view(
        scope,
        entries,
    )


def _parent(view: SkillView, scope: Scope | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        skill_view=lambda: view,
        session_scope=scope or Scope(kind="none"),
    )


def test_preload_uses_manifest_selected_by_skill_view(tmp_path: Path) -> None:
    expert = _skill("clinical-note-extract", "EXPERT BODY")
    base = _skill("clinical-note-extract", "BASE BODY")
    view = _view(
        [_entry(expert, "medical-clinical"), _entry(base)],
        Scope(
            kind="expert",
            owner="medical-clinical",
            tool_owners=frozenset({"medical-clinical"}),
        ),
    )
    by_name = Mock(wraps=view.surface.by_name)
    view = replace(view, surface=replace(view.surface, by_name=by_name))
    parent = _parent(view)
    runtime = _FakeSkillRuntime()

    result = resolve_preloaded_skill_context(
        parent_ctx=parent,  # type: ignore[arg-type]
        manifest=_manifest("clinical-note-extract"),
        skill_runtime=runtime,
    )

    assert [skill.body for skill in result.manifests] == ["BASE BODY"]
    assert by_name.get.call_args_list == [call("clinical-note-extract")]
    assert all(":" not in str(item) for item in by_name.get.call_args_list)
    assert runtime.loaded == []


def test_preload_prefers_current_package_over_other_selected_package() -> None:
    own = _skill("shared", "OWN PACKAGE BODY")
    other = _skill("shared", "OTHER PACKAGE BODY")
    scope = Scope(
        kind="expert",
        owner="zeta",
        tool_owners=frozenset({"alpha", "zeta"}),
        member=True,
    )
    view = _view([_entry(own, "zeta"), _entry(other, "alpha")], scope)

    result = resolve_preloaded_skill_context(
        parent_ctx=_parent(view, scope),  # type: ignore[arg-type]
        manifest=_manifest("shared"),
        skill_runtime=_FakeSkillRuntime(),
    )

    assert [skill.body for skill in result.manifests] == ["OWN PACKAGE BODY"]


def test_preload_loads_body_for_the_selected_manifest(tmp_path: Path) -> None:
    selected = _skill("shared-tool", None)
    view = _view([_entry(selected)], Scope(kind="none"))
    runtime = _FakeSkillRuntime(loaded_body="LOADED SHARED BODY")

    result = resolve_preloaded_skill_context(
        parent_ctx=_parent(view),  # type: ignore[arg-type]
        manifest=_manifest("shared-tool"),
        skill_runtime=runtime,
    )

    assert [skill.body for skill in result.manifests] == ["LOADED SHARED BODY"]
    assert runtime.loaded == [selected]


def test_preload_inlines_referenced_markdown_from_skill_directory(tmp_path: Path) -> None:
    skill_dir = tmp_path / "skills" / "workflow"
    references = skill_dir / "references"
    references.mkdir(parents=True)
    skill_file = skill_dir / "SKILL.md"
    skill_file.write_text(
        "# Workflow\n\n按 [交接契约](references/handoff.md) 输出。\n",
        encoding="utf-8",
    )
    (references / "handoff.md").write_text(
        "# Handoff Contract\n\n必须包含 confirmed_facts。\n", encoding="utf-8"
    )
    selected = _skill("workflow", skill_file.read_text(encoding="utf-8"))
    selected.file_path = str(skill_file)
    view = _view([_entry(selected)], Scope(kind="none"))

    result = resolve_preloaded_skill_context(
        parent_ctx=_parent(view),  # type: ignore[arg-type]
        manifest=_manifest("workflow"),
        skill_runtime=_FakeSkillRuntime(),
    )

    instructions = result.instructions_block
    assert "必须包含 confirmed_facts" in instructions
    assert "以下参考文档已自动加载" in instructions


def test_preload_accepts_declared_skill_that_is_in_view() -> None:
    declared = _skill("declared", "DECLARED BODY")
    view = _view([_entry(declared)], Scope(kind="none"))

    result = resolve_preloaded_skill_context(
        parent_ctx=_parent(view),  # type: ignore[arg-type]
        manifest=_manifest("declared"),
        skill_runtime=_FakeSkillRuntime(),
    )

    assert [skill.body for skill in result.manifests] == ["DECLARED BODY"]


def test_preload_does_not_fall_back_to_out_of_view_catalog_skill(tmp_path: Path) -> None:
    outside = _skill("outside-tool", "OUTSIDE BODY")
    scope = Scope(
        kind="expert",
        owner="medical-clinical",
        tool_owners=frozenset({"medical-clinical"}),
    )
    view = _view([_entry(outside, "other-package")], scope)
    assert outside.name not in view.surface.by_name

    with pytest.raises(LookupError, match="current SkillView"):
        resolve_preloaded_skill_context(
            parent_ctx=_parent(view, scope),  # type: ignore[arg-type]
            manifest=_manifest("outside-tool"),
            skill_runtime=_FakeSkillRuntime(),
        )


def test_preload_owner_skill_filtered_by_scope_still_raises(tmp_path: Path) -> None:
    """技能仍在全量 catalog，只是被 allowlist 过滤时不得当作已删除跳过。"""
    filtered = _skill("filtered-tool", "FILTERED BODY")
    scope = Scope(
        kind="expert",
        owner="medical-clinical",
        allowlist=frozenset({"lead-only"}),
        tool_owners=frozenset({"medical-clinical"}),
    )
    view = _view([_entry(filtered, "medical-clinical")], scope)
    assert "medical-clinical:filtered-tool" not in view.surface.by_qualified_id

    with pytest.raises(LookupError, match="current SkillView"):
        resolve_preloaded_skill_context(
            parent_ctx=_parent(view, scope),  # type: ignore[arg-type]
            manifest=_manifest("filtered-tool"),
            skill_runtime=_FakeSkillRuntime(),
        )


@pytest.mark.asyncio
async def test_shipped_team_lead_and_member_preloads_use_distinct_views() -> None:
    # 取真实出货团队包：lead 与成员的 preload 集合必须不同（v4 后 contract-dispute-team
    # 的 lead 预加载为空，改用 labor-dispute-team 钉住「lead 白名单视图 ≠ 成员全包视图」）。
    experts_root = Path(__file__).resolve().parents[3] / ".prismclaw" / "experts"
    package_root = experts_root / "labor-dispute-team"
    loaded = await assemble_expert_load_result(directories=[package_root.parent])
    package = next(expert for expert in loaded.enabled if expert.name == "labor-dispute-team")
    assert not [error for error in loaded.errors if error.expert == "labor-dispute-team"]
    entries = [_entry(skill, "labor-dispute-team") for skill in package.skills]
    lead = next(agent for agent in package.agents if agent.name == "labor-team-lead")
    member = next(agent for agent in package.agents if agent.name == "claim-counsel")
    assert lead.preload_skills and member.preload_skills
    assert set(member.preload_skills) != set(lead.preload_skills)
    lead_scope = Scope(
        kind="expert",
        owner="labor-dispute-team",
        allowlist=frozenset(lead.preload_skills),
        tool_owners=frozenset({"labor-dispute-team"}),
    )

    lead_view = _view(entries, lead_scope)
    assert set(lead_view.surface.by_owner["labor-dispute-team"]) == set(lead.preload_skills)

    member_view = _view(entries, replace(lead_scope, member=True))
    result = resolve_preloaded_skill_context(
        parent_ctx=_parent(member_view),  # type: ignore[arg-type]
        manifest=member,
        skill_runtime=_FakeSkillRuntime(),
    )

    assert [skill.name for skill in result.manifests] == member.preload_skills
