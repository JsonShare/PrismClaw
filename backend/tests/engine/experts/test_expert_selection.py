from __future__ import annotations

import logging
from pathlib import Path

import pytest
from tests.engine.session_store import FakeRedisSessionStore

from prismclaw.assembly.experts.load_wiring import assemble_expert_load_result
from prismclaw.engine.execution.skills.selection import replace_session_skill_selection
from prismclaw.engine.experts.codes import ExpertError, ExpertErrorCode
from prismclaw.engine.experts.loading.load_result import ExpertPackage
from prismclaw.engine.experts.manifest import ExpertManifest
from prismclaw.engine.experts.registry.expert_registry import (
    ExpertRegistry,
    ExpertRegistryIssue,
)
from prismclaw.engine.experts.scope import build_session_scope
from prismclaw.engine.experts.selection import (
    ExpertState,
    get_session_expert_state,
    select_session_expert,
)
from prismclaw.engine.subagent.team_registry import load_team_manifest
from prismclaw.engine.trajectory.bus import SessionBus
from prismclaw.engine.trajectory.bus_events import (
    ExpertCancelled,
    ExpertStateChanged,
    ExpertUnavailable,
)
from prismclaw.infra.config.capability_policy import CapabilityPolicyRegistry
from prismclaw.infra.environment_catalog import EnvironmentCatalog
from prismclaw.schema.agent.session import SessionEvent, SessionEventType, SessionHeader
from prismclaw.schema.services.skills import SkillManifest
from prismclaw.schema.session.event_logger import SessionEventLogger
from prismclaw.schema.session.types import SessionTree
from prismclaw.schema.storage.storage_types import SessionStore

EXPERTS_ROOT = Path(__file__).resolve().parents[3] / ".prismclaw" / "experts"


def _expert(
    tmp_path: Path, name: str, *, expert_type: str = "agent", source: str = "experts"
) -> ExpertPackage:
    root = tmp_path / source / name
    root.mkdir(parents=True, exist_ok=True)
    return ExpertPackage(
        name=name,
        source=source,
        path=str(root),
        root_path=root,
        manifest=ExpertManifest.model_validate(
            {"name": name, "expertType": expert_type, "agentName": f"{name}-lead"}
        ),
    )


def _registries(
    tmp_path: Path,
    experts: list[ExpertPackage],
    *,
    unavailable_ids: list[str] | None = None,
    state_yaml: str = "version: 1\n",
) -> tuple[ExpertRegistry, CapabilityPolicyRegistry]:
    state_path = tmp_path / "capability_policy.yaml"
    state_path.write_text(state_yaml, encoding="utf-8")
    builtin = ExpertRegistry(
        experts,
        issues=[
            ExpertRegistryIssue(
                code="manifest_parse",
                expert_id=expert_id,
                message=f"{expert_id} failed to load",
            )
            for expert_id in (unavailable_ids or [])
        ],
    )
    return builtin, CapabilityPolicyRegistry(state_path, catalog=builtin)


async def _store(header: SessionHeader, *, with_history: bool = False) -> FakeRedisSessionStore:
    store = FakeRedisSessionStore()
    events = [
        SessionEvent(
            seq=0,
            type=SessionEventType.SESSION_CREATED,
            session_id=header.id,
            data={"type": "session_created", "header": header.model_dump()},
        )
    ]
    if with_history:
        events.append(
            SessionEventLogger().user_message(
                header.id,
                "Keep this message",
                entry_id="message-1",
            )
        )
    await store.commit_events(events)
    return store


async def _load_tree(store: SessionStore, session_id: str) -> SessionTree:
    tree = await store.load(session_id)
    assert tree is not None
    return tree


async def test_historical_legal_team_session_keeps_same_owner_and_registration(
    tmp_path: Path,
) -> None:
    loaded = await assemble_expert_load_result(directories=[EXPERTS_ROOT])
    legal_team = next(expert for expert in loaded.enabled if expert.name == "legal-team")
    registry = ExpertRegistry(loaded.enabled)
    _, states = _registries(tmp_path, loaded.enabled)
    header = SessionHeader(
        id="historical-team-session",
        workspace_id="workspace-1",
        agent_id="agent-1",
        expert_id="legal-team",
        expert_activation_source="user",
    )
    store = await _store(header, with_history=True)

    state = await get_session_expert_state(
        header.id,
        session_store=store,
        expert_registry=registry,
        capability_policy_registry=states,
    )
    scope = build_session_scope(
        header,
        EnvironmentCatalog(
            expert_registry=registry,
            capability_policy_registry=states,
        ).snapshot(),
    )

    assert state["expert_id"] == "legal-team"
    assert state["unavailable_reason"] is None
    assert scope.kind == "expert"
    assert scope.owner == "legal-team"
    assert scope.lead_agent == "legal-team-lead"
    manifest = load_team_manifest(legal_team)
    assert manifest.team_info is not None
    assert len(manifest.team_info.member_agents) == 12
    assert (await _load_tree(store, header.id)).header.expert_id == "legal-team"


async def test_legacy_clinical_session_reselect_clears_old_package_skills(
    tmp_path: Path,
) -> None:
    """等效旧会话集成测试：不迁移历史，只在用户主动改选后替换技能。

    真实旧五包无法在当前干净目录重现，因此固定一个旧 ID 头与历史消息。
    这里不声称覆盖了真实历史用户数据或浏览器操作。
    """
    loaded = await assemble_expert_load_result(directories=[EXPERTS_ROOT])
    registry = ExpertRegistry(
        loaded.enabled,
        issues=[
            ExpertRegistryIssue(
                code="manifest_parse",
                expert_id="clinical-med",
                message="legacy package intentionally retired",
            )
        ],
    )
    _, policy = _registries(tmp_path, loaded.enabled)
    legacy_skills = [
        "clinical-med:clinical-case-review",
        "translation-med:medical-translation",
        "record-med:panoramic-record-html",
    ]
    header = SessionHeader(
        id="legacy-clinical-session",
        workspace_id="workspace-1",
        agent_id="agent-1",
        expert_id="clinical-med",
        expert_activation_source="user",
        selected_skill_ids=legacy_skills,
    )
    store = await _store(header, with_history=True)
    before = await _load_tree(store, header.id)
    before_history = (before.entries, before.order, before.leaf_id)

    legacy_state = await get_session_expert_state(
        header.id,
        session_store=store,
        expert_registry=registry,
        capability_policy_registry=policy,
    )
    assert legacy_state["expert_id"] == "clinical-med"
    assert legacy_state["unavailable_reason"] == "EXPERT_UNAVAILABLE"
    assert (await _load_tree(store, header.id)).header == header

    selected = await select_session_expert(
        header.id,
        "record-med",
        session_store=store,
        expert_registry=registry,
        capability_policy_registry=policy,
    )
    # 后端不隐式改技能；旧技能仍由前端 pruneSkillsForExpert 清理。
    assert selected["unavailable_reason"] == "EXTERNAL_SKILLS_CONFLICT"

    kept_skills = ["record-med:panoramic-record-html"]
    await replace_session_skill_selection(
        header.id,
        kept_skills,
        session_store=store,
        expert_registry=registry,
        capability_policy_registry=policy,
    )
    updated_header = (await _load_tree(store, header.id)).header
    catalog = EnvironmentCatalog(
        expert_registry=registry,
        capability_policy_registry=policy,
    ).snapshot()
    scope = build_session_scope(
        updated_header,
        catalog,
        selected_skill_ids=kept_skills,
    )
    assert scope.kind == "expert"
    assert scope.owner == "record-med"
    assert scope.tool_owners == {"record-med"}
    assert scope.reject is None

    cancelled = await select_session_expert(
        header.id,
        None,
        session_store=store,
        expert_registry=registry,
        capability_policy_registry=policy,
    )
    # 取消专家不是清空用户显式技能组合；该既有契约不得被误改。
    assert cancelled["selected_skill_ids"] == kept_skills
    assert cancelled["unavailable_reason"] is None
    after = await _load_tree(store, header.id)
    # 专家与技能选择只追加 request_header 事件，不改写消息树或历史正文。
    assert (after.entries, after.order, after.leaf_id) == before_history
    assert "Keep this message" in str(
        [entry.model_dump() for entry in after.entries.values()]
    )
    request_headers = [
        event
        for event in await store.get_events(header.id)
        if event.type == SessionEventType.REQUEST_HEADER
    ]
    assert len(request_headers) == 3
    assert request_headers[-1].data["header"]["expert_id"] is None
    assert request_headers[-2].data["header"]["selected_skill_ids"] == kept_skills


async def test_historical_external_skill_selection_is_explicitly_unavailable(
    tmp_path: Path,
) -> None:
    writer = _expert(tmp_path, "writer")
    writer.skills = [SkillManifest(name="draft")]
    other = _expert(tmp_path, "other")
    other.skills = [SkillManifest(name="review")]
    builtin, states = _registries(tmp_path, [writer, other])
    header = SessionHeader(
        id="historical-session",
        workspace_id="workspace-1",
        agent_id="agent-1",
        expert_id="writer",
        expert_activation_source="user",
        selected_skill_ids=["other:review"],
    )
    store = await _store(header, with_history=True)

    state = await get_session_expert_state(
        header.id,
        session_store=store,
        expert_registry=builtin,
        capability_policy_registry=states,
    )

    assert state["expert_id"] == "writer"
    assert state["unavailable_reason"] == "EXTERNAL_SKILLS_CONFLICT"
    assert (await _load_tree(store, header.id)).header.expert_id == "writer"


@pytest.mark.parametrize("same_selection", [True, False])
async def test_selecting_expert_returns_current_skill_scope_rejection(
    tmp_path: Path, *, same_selection: bool
) -> None:
    writer = _expert(tmp_path, "writer")
    writer.skills = [SkillManifest(name="draft")]
    other = _expert(tmp_path, "other")
    other.skills = [SkillManifest(name="review")]
    registry, states = _registries(tmp_path, [writer, other])
    header = SessionHeader(
        id="session-1",
        workspace_id="workspace-1",
        agent_id="agent-1",
        expert_id="writer" if same_selection else None,
        expert_runtime_identity="writer" if same_selection else None,
        last_user_prompt_expert_selection="writer" if same_selection else None,
        expert_activation_source="user" if same_selection else None,
        selected_skill_ids=["other:review"],
    )
    store = await _store(header)

    result = await select_session_expert(
        header.id,
        "writer",
        session_store=store,
        expert_registry=registry,
        capability_policy_registry=states,
    )

    assert result["expert_id"] == "writer"
    assert result["selected_skill_ids"] == ["other:review"]
    assert result["unavailable_reason"] == "EXTERNAL_SKILLS_CONFLICT"


@pytest.mark.parametrize(
    ("state_yaml", "expert_id", "expected"),
    [
        (
            "version: 1\noverrides:\n  expert:\n    writer:\n      enabled: false\n",
            "writer",
            ExpertErrorCode.MODULE_DISABLED.value,
        ),
        ("version: 1\n", "nowhere", ExpertErrorCode.EXPERT_UNAVAILABLE.value),
        ("version: 1\n", None, None),
    ],
)
async def test_session_expert_state_reports_unavailability(
    tmp_path: Path,
    state_yaml: str,
    expert_id: str | None,
    expected: str | None,
) -> None:
    """查询路径必须与 run 入口判定一致：禁用/不存在都要显式报出来。"""
    builtin, states = _registries(tmp_path, [_expert(tmp_path, "writer")], state_yaml=state_yaml)
    header = SessionHeader(
        id="session-1",
        workspace_id="workspace-1",
        agent_id="agent-1",
        expert_id=expert_id,
        expert_activation_source="user" if expert_id else None,
    )
    store = await _store(header)

    state = await get_session_expert_state(
        header.id,
        session_store=store,
        expert_registry=builtin,
        capability_policy_registry=states,
    )

    assert state["unavailable_reason"] == expected


def _state(
    expert_id: str | None,
    *,
    source: str | None = "user",
    unavailable_reason: str | None = None,
) -> ExpertState:
    return {
        "expert_id": expert_id,
        "source": source,
        "selected_skill_ids": ["search", "draft"],
        "unavailable_reason": unavailable_reason,
    }


async def test_user_expert_lifecycle_preserves_session(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    experts = [
        _expert(tmp_path, "writer"),
        _expert(tmp_path, "researcher"),
        _expert(tmp_path, "legal-team", expert_type="team"),
    ]
    builtin, states = _registries(tmp_path, experts)
    header = SessionHeader(
        id="session-1",
        workspace_id="workspace-1",
        agent_id="agent-1",
        title="Keep this title",
        model_override="model-1",
        selected_skill_ids=["search", "draft"],
    )
    store = await _store(header, with_history=True)
    before = await store.load(header.id)
    assert before is not None
    base_header = before.header.model_dump()
    base_history = (before.entries, before.order, before.leaf_id)
    states_before = (tmp_path / "capability_policy.yaml").read_bytes()
    bus = SessionBus()
    state_events: list[ExpertStateChanged] = []
    cancelled_events: list[ExpertCancelled] = []
    bus.subscribe(ExpertStateChanged, state_events.append)
    bus.subscribe(ExpertCancelled, cancelled_events.append)

    with bus.bind(), caplog.at_level(
        logging.INFO, logger="prismclaw.engine.experts.selection"
    ):
        assert await get_session_expert_state(
            header.id,
            session_store=store,
            expert_registry=builtin,
            capability_policy_registry=states,
        ) == _state(None, source=None)

        selected = await select_session_expert(
            header.id,
            "writer@experts",
            session_store=store,
            expert_registry=builtin,
            capability_policy_registry=states,
        )
        assert selected == _state("writer")
        persisted = await store.load(header.id)
        assert persisted is not None
        assert persisted.header.expert_runtime_identity == "writer"
        assert persisted.header.last_user_prompt_expert_selection == "writer"

        switched = await select_session_expert(
            header.id,
            "legal-team",
            session_store=store,
            expert_registry=builtin,
            capability_policy_registry=states,
        )
        assert switched == _state("legal-team")

        cancelled = await select_session_expert(
            header.id,
            None,
            session_store=store,
            expert_registry=builtin,
            capability_policy_registry=states,
        )
        assert cancelled == _state(None)
        cleared = await store.load(header.id)
        assert cleared is not None
        assert cleared.header.expert_id is None
        assert cleared.header.expert_runtime_identity is None
        assert cleared.header.last_user_prompt_expert_selection == "legal-team"

        reselected = await select_session_expert(
            header.id,
            "researcher",
            session_store=store,
            expert_registry=builtin,
            capability_policy_registry=states,
        )
        assert reselected == _state("researcher")
        assert (
            await get_session_expert_state(
                header.id,
                session_store=store,
                expert_registry=builtin,
                capability_policy_registry=states,
            )
            == reselected
        )

    final = await store.load(header.id)
    assert final is not None
    assert final.header.expert_activation_source == "user"
    assert final.header.last_user_prompt_expert_selection == "researcher"
    assert (final.entries, final.order, final.leaf_id) == base_history
    expert_fields = {
        "expert_id",
        "expert_runtime_identity",
        "last_user_prompt_expert_selection",
        "expert_activation_source",
    }
    assert {
        key: value for key, value in final.header.model_dump().items() if key not in expert_fields
    } == {key: value for key, value in base_header.items() if key not in expert_fields}
    assert (tmp_path / "capability_policy.yaml").read_bytes() == states_before
    assert [event.expert_id for event in state_events] == [
        "writer",
        "legal-team",
        None,
        "researcher",
    ]
    assert [event.state for event in state_events] == ["active", "active", "none", "active"]
    assert [event.expert_type for event in state_events] == ["agent", "team", None, "agent"]
    assert [event.source for event in state_events] == ["user"] * 4
    assert [event.revision for event in state_events] == [3, 4, 5, 6]
    assert [event.reason for event in state_events] == [
        "expert_selection",
        "expert_selection",
        "expert_cancellation",
        "expert_selection",
    ]
    assert [event.turn for event in state_events] == [1] * 4
    assert len(cancelled_events) == 1
    assert cancelled_events[0].model_dump() == {
        "session_id": "session-1",
        "expert_id": "legal-team",
        "source": "user",
        "reason": "expert_cancellation",
        "turn": 1,
    }

    audits = [
        record.__dict__["audit"]
        for record in caplog.records
        if record.getMessage() in {"expert_switch", "expert_cancelled"}
    ]
    assert audits == [
        {
            "session_id": "session-1",
            "expert_id": "writer",
            "source": "user",
            "reason": "expert_selection",
            "turn": 1,
            "from": None,
            "to": "writer",
        },
        {
            "session_id": "session-1",
            "expert_id": "legal-team",
            "source": "user",
            "reason": "expert_selection",
            "turn": 1,
            "from": "writer",
            "to": "legal-team",
        },
        {
            "session_id": "session-1",
            "expert_id": "legal-team",
            "source": "user",
            "reason": "expert_cancellation",
            "turn": 1,
        },
        {
            "session_id": "session-1",
            "expert_id": "researcher",
            "source": "user",
            "reason": "expert_selection",
            "turn": 1,
            "from": None,
            "to": "researcher",
        },
    ]
    assert all("switch_count" not in audit for audit in audits)

    header_events = [
        event
        for event in await store.get_events(header.id)
        if event.type == SessionEventType.REQUEST_HEADER
    ]
    assert len(header_events) == 4
    assert all("selected_skill_ids" not in event.data["header"] for event in header_events)
    assert all("agent_id" not in event.data["header"] for event in header_events)


async def test_same_user_selection_does_not_commit_or_emit_again(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    writer = _expert(tmp_path, "writer")
    builtin, states = _registries(tmp_path, [writer])
    header = SessionHeader(
        id="session-1",
        workspace_id="workspace-1",
        agent_id="agent-1",
        expert_id="writer",
        expert_runtime_identity="writer",
        last_user_prompt_expert_selection="writer",
        expert_activation_source="user",
        selected_skill_ids=["search", "draft"],
    )
    store = await _store(header)
    bus = SessionBus()
    state_events: list[ExpertStateChanged] = []
    bus.subscribe(ExpertStateChanged, state_events.append)

    with bus.bind(), caplog.at_level(
        logging.INFO, logger="prismclaw.engine.experts.selection"
    ):
        result = await select_session_expert(
            header.id,
            "writer",
            session_store=store,
            expert_registry=builtin,
            capability_policy_registry=states,
        )

    assert result == _state("writer")
    assert state_events == []
    assert [record for record in caplog.records if record.getMessage() == "expert_switch"] == []
    assert [
        event
        for event in await store.get_events(header.id)
        if event.type == SessionEventType.REQUEST_HEADER
    ] == []


async def test_user_cancellation_of_model_expert_records_user_source(tmp_path: Path) -> None:
    writer = _expert(tmp_path, "writer")
    builtin, states = _registries(tmp_path, [writer])
    header = SessionHeader(
        id="session-1",
        workspace_id="workspace-1",
        agent_id="agent-1",
        expert_id="writer",
        expert_activation_source="model",
        selected_skill_ids=["search", "draft"],
    )
    store = await _store(header)

    result = await select_session_expert(
        header.id,
        None,
        session_store=store,
        expert_registry=builtin,
        capability_policy_registry=states,
    )

    assert result == _state(None)
    persisted = await store.load(header.id)
    assert persisted is not None
    assert persisted.header.expert_activation_source == "user"


async def test_repeated_cancellation_does_not_commit_or_emit_again(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    writer = _expert(tmp_path, "writer")
    builtin, states = _registries(tmp_path, [writer])
    header = SessionHeader(
        id="session-1",
        workspace_id="workspace-1",
        agent_id="agent-1",
        last_user_prompt_expert_selection="writer",
        expert_activation_source="user",
        expert_recommend_opt_out=True,
        expert_recommend_skip_count=0,
        selected_skill_ids=["search", "draft"],
    )
    store = await _store(header)
    bus = SessionBus()
    state_events: list[ExpertStateChanged] = []
    cancelled_events: list[ExpertCancelled] = []
    bus.subscribe(ExpertStateChanged, state_events.append)
    bus.subscribe(ExpertCancelled, cancelled_events.append)

    with bus.bind(), caplog.at_level(
        logging.INFO, logger="prismclaw.engine.experts.selection"
    ):
        result = await select_session_expert(
            header.id,
            None,
            session_store=store,
            expert_registry=builtin,
            capability_policy_registry=states,
        )

    assert result == _state(None)
    assert state_events == []
    assert cancelled_events == []
    assert [record for record in caplog.records if record.getMessage() == "expert_cancelled"] == []
    assert [
        event
        for event in await store.get_events(header.id)
        if event.type == SessionEventType.REQUEST_HEADER
    ] == []


async def test_user_selection_rejects_ambiguous_id_and_accepts_full_id(
    tmp_path: Path,
) -> None:
    deployed = _expert(tmp_path, "writer")
    alternate = _expert(tmp_path, "writer", source="builtin")
    builtin, states = _registries(tmp_path, [deployed, alternate])
    header = SessionHeader(
        id="session-1",
        workspace_id="workspace-1",
        agent_id="agent-1",
    )
    store = await _store(header)

    with pytest.raises(ExpertError) as raised:
        await select_session_expert(
            header.id,
            "writer",
            session_store=store,
            expert_registry=builtin,
            capability_policy_registry=states,
        )

    assert raised.value.code == ExpertErrorCode.EXPERT_ID_AMBIGUOUS
    assert raised.value.detail == {
        "expert_id": "writer",
        "sources": ["builtin", "experts"],
    }
    assert (await _load_tree(store, header.id)).header == header

    selected = await select_session_expert(
        header.id,
        "writer@builtin",
        session_store=store,
        expert_registry=builtin,
        capability_policy_registry=states,
    )

    assert selected["expert_id"] == "writer"
    persisted = await store.load(header.id)
    assert persisted is not None


@pytest.mark.parametrize(
    ("expert_id", "expected_code"),
    [
        ("missing", ExpertErrorCode.EXPERT_NOT_FOUND),
        ("broken", ExpertErrorCode.EXPERT_UNAVAILABLE),
    ],
)
async def test_user_selection_distinguishes_unknown_and_unavailable_without_writing(
    tmp_path: Path, expert_id: str, expected_code: ExpertErrorCode
) -> None:
    writer = _expert(tmp_path, "writer")
    builtin, states = _registries(
        tmp_path,
        [writer],
        unavailable_ids=["broken"],
    )
    header = SessionHeader(
        id="session-1",
        workspace_id="workspace-1",
        agent_id="agent-1",
        title="Keep this title",
        selected_skill_ids=["research:search"],
    )
    store = await _store(header)

    with pytest.raises(ExpertError) as raised:
        await select_session_expert(
            header.id,
            expert_id,
            session_store=store,
            expert_registry=builtin,
            capability_policy_registry=states,
        )

    assert raised.value.code == expected_code
    assert raised.value.detail == {"expert_id": expert_id}
    assert (await _load_tree(store, header.id)).header == header
    assert [
        event
        for event in await store.get_events(header.id)
        if event.type == SessionEventType.REQUEST_HEADER
    ] == []


async def test_unavailable_user_selection_emits_event_and_audit_without_state_change(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    writer = _expert(tmp_path, "writer")
    builtin, states = _registries(
        tmp_path,
        [writer],
        unavailable_ids=["broken"],
    )
    header = SessionHeader(
        id="session-1",
        workspace_id="workspace-1",
        agent_id="agent-1",
        expert_id="writer",
        expert_activation_source="model",
        selected_skill_ids=["search", "draft"],
    )
    store = await _store(header)
    bus = SessionBus()
    unavailable_events: list[ExpertUnavailable] = []
    state_events: list[ExpertStateChanged] = []
    bus.subscribe(ExpertUnavailable, unavailable_events.append)
    bus.subscribe(ExpertStateChanged, state_events.append)

    with bus.bind(), caplog.at_level(
        logging.INFO, logger="prismclaw.engine.experts.selection"
    ), pytest.raises(ExpertError) as raised:
        await select_session_expert(
            header.id,
            "broken",
            session_store=store,
            expert_registry=builtin,
            capability_policy_registry=states,
        )

    assert raised.value.code == ExpertErrorCode.EXPERT_UNAVAILABLE
    assert (await _load_tree(store, header.id)).header == header
    assert state_events == []
    assert [event.model_dump() for event in unavailable_events] == [
        {
            "session_id": "session-1",
            "expert_id": "broken",
            "code": ExpertErrorCode.EXPERT_UNAVAILABLE,
            "source": "user",
            "reason": "expert_selection",
            "turn": 1,
        }
    ]
    audits = [record for record in caplog.records if record.getMessage() == "expert_unavailable"]
    assert len(audits) == 1
    assert audits[0].__dict__["audit"] == {
        "session_id": "session-1",
        "expert_id": "broken",
        "source": "user",
        "reason": "expert_selection",
        "turn": 1,
    }


@pytest.mark.parametrize("expert_id", ["writer", "legal-team"])
async def test_user_selection_rejects_disabled_agent_and_team_without_writing(
    tmp_path: Path, expert_id: str
) -> None:
    experts = [
        _expert(tmp_path, "writer"),
        _expert(tmp_path, "legal-team", expert_type="team"),
    ]
    builtin, states = _registries(
        tmp_path,
        experts,
        state_yaml=(
            "version: 1\n"
            "overrides:\n"
            "  expert:\n"
            "    writer: false\n"
            "  team:\n"
            "    legal-team: false\n"
        ),
    )
    header = SessionHeader(
        id="session-1",
        workspace_id="workspace-1",
        agent_id="agent-1",
        expert_id="previous",
        expert_activation_source="model",
        selected_skill_ids=["research:search"],
    )
    store = await _store(header)

    with pytest.raises(ExpertError) as raised:
        await select_session_expert(
            header.id,
            expert_id,
            session_store=store,
            expert_registry=builtin,
            capability_policy_registry=states,
        )

    assert raised.value.code == ExpertErrorCode.MODULE_DISABLED
    assert raised.value.detail == {"expert_id": expert_id}
    assert (await _load_tree(store, header.id)).header == header
    assert [
        event
        for event in await store.get_events(header.id)
        if event.type == SessionEventType.REQUEST_HEADER
    ] == []
