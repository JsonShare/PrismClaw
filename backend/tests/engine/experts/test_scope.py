from __future__ import annotations

import json
from dataclasses import fields, replace
from pathlib import Path

from prismclaw.engine.execution.query.context_preparation import StaticContextBuilder
from prismclaw.engine.experts import scope as scope_module
from prismclaw.engine.experts.loading.load_result import ExpertPackage
from prismclaw.engine.experts.manifest import ExpertManifest
from prismclaw.engine.experts.registry.expert_registry import ExpertRegistry
from prismclaw.engine.experts.scope import EMPTY_SURFACE, Scope, build_session_scope
from prismclaw.engine.subagent.definition.manifest import AgentManifest
from prismclaw.engine.subagent.team_registry import load_team_manifest
from prismclaw.infra.config.capability_policy import CapabilityPolicyRegistry
from prismclaw.infra.environment_catalog import EnvironmentCatalog
from prismclaw.schema.agent.session import SessionHeader
from prismclaw.schema.services.skills import SkillManifest


def test_scope_single_dataclass() -> None:
    assert Scope.__bases__ == (object,)
    assert Scope.__dataclass_params__.frozen is True
    assert {field.name for field in fields(Scope)} == {
        "kind",
        "owner",
        "expert_type",
        "lead_agent",
        "allowlist",
        "tool_surface",
        "tool_owners",
        "member",
        "reject",
        "expert",
        "persona_source",
    }
    assert set(Scope.__slots__) == {field.name for field in fields(Scope)}
    assert Scope(kind="none").tool_surface is EMPTY_SURFACE
    for legacy_name in (
        "_ScopeBase",
        "_GrantedScope",
        "NoExpertScope",
        "ActiveScope",
        "RejectedScope",
        "tool_surface_of",
        "_EMPTY_SURFACE",
    ):
        assert not hasattr(scope_module, legacy_name)


async def test_expert_scope_preserves_persona_and_team_manifest_loading(
    tmp_path: Path,
) -> None:
    root = tmp_path / "legal-team"
    (root / ".plugin").mkdir(parents=True)
    (root / "agents").mkdir()
    display_name = {"en": "Legal Team", "zh": "法律团队"}
    raw = {
        "name": "legal-team",
        "version": "1.0.0",
        "description": "A team used to verify scope fact assembly.",
        "expertType": "team",
        "agentName": "legal-lead",
        "agents": ["legal-lead"],
        "skills": [],
        "displayName": display_name,
        "profession": display_name,
        "displayDescription": "法" * 40,
        "avatar": "avatar.png",
        "categoryId": "08-Test",
        "categoryName": "测试分组",
        "tags": ["team", "legal", "test"],
        "quickPrompts": [
            {"en": "Start", "zh": "开始"},
            {"en": "Second prompt", "zh": "第二个提示"},
            {"en": "Third prompt", "zh": "第三个提示"},
        ],
        "plugin": "legal-team",
        "teamInfo": {"leadAgent": "legal-lead", "memberAgents": []},
        "members": [
            {
                "id": "legal-lead",
                "name": display_name,
                "displayName": display_name,
                "profession": display_name,
                "avatar": "avatar.png",
                "role": "lead",
            }
        ],
    }
    (root / ".plugin" / "plugin.json").write_text(
        json.dumps(raw, ensure_ascii=False), encoding="utf-8"
    )
    persona_source = root / "agents" / "legal-lead.md"
    persona_source.write_text(
        "---\nname: legal-lead\ndescription: Legal lead\n---\nLead persona",
        encoding="utf-8",
    )
    expert = ExpertPackage(
        name="legal-team",
        source="experts",
        path=str(root),
        root_path=root,
        manifest=ExpertManifest.model_validate(raw),
        agents=[
            AgentManifest(
                name="legal-lead",
                description="Legal lead",
                preload_skills=["contract-review"],
            )
        ],
    )
    registry = ExpertRegistry([expert])
    state_path = tmp_path / "capability_policy.yaml"
    state_path.write_text("version: 1\n", encoding="utf-8")
    catalog = EnvironmentCatalog(
        expert_registry=registry,
        capability_policy_registry=CapabilityPolicyRegistry(state_path, catalog=registry),
    ).snapshot()

    scope = build_session_scope(
        SessionHeader(
            id="session",
            workspace_id="workspace",
            agent_id="agent",
            expert_id="legal-team",
            expert_activation_source="user",
        ),
        catalog,
    )

    assert scope.kind == "expert"
    assert scope.owner == "legal-team"
    assert scope.expert_type == "team"
    assert scope.lead_agent == "legal-lead"
    assert scope.allowlist == frozenset({"contract-review"})
    assert scope.expert is expert
    assert scope.persona_source == persona_source
    assert await StaticContextBuilder._read_expert_agent_markdown(scope) == "Lead persona"
    assert load_team_manifest(scope.expert).name == "legal-team"

    member = replace(scope, member=True)
    assert scope.member is False
    assert member.member is True
    assert member.expert is expert
    assert member.tool_surface is scope.tool_surface


def _skill_selection_catalog(tmp_path: Path) -> EnvironmentCatalog:
    registry = ExpertRegistry([
        ExpertPackage(
            name="writer",
            source="experts",
            path="writer",
            skills=[SkillManifest(name="draft")],
        ),
        ExpertPackage(
            name="other",
            source="experts",
            path="other",
            skills=[SkillManifest(name="review")],
        ),
    ])
    state_path = tmp_path / "selection_capability_policy.yaml"
    state_path.write_text("version: 1\n", encoding="utf-8")
    return EnvironmentCatalog(
        expert_registry=registry,
        capability_policy_registry=CapabilityPolicyRegistry(state_path, catalog=registry),
    )


def _skill_selection_header() -> SessionHeader:
    return SessionHeader(
        id="session",
        workspace_id="workspace",
        agent_id="agent",
        selected_skill_ids=["writer:draft"],
    )


def test_new_run_empty_skill_snapshot_overrides_persisted_header(tmp_path: Path) -> None:
    scope = build_session_scope(
        _skill_selection_header(),
        _skill_selection_catalog(tmp_path).snapshot(),
        selected_skill_ids=[],
    )

    assert scope.tool_owners == frozenset()


def test_new_run_skill_snapshot_replaces_persisted_header(tmp_path: Path) -> None:
    scope = build_session_scope(
        _skill_selection_header(),
        _skill_selection_catalog(tmp_path).snapshot(),
        selected_skill_ids=["other:review"],
    )

    assert scope.tool_owners == frozenset({"other"})
