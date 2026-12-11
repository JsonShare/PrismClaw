from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, call

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from tests.engine.session_store import FakeRedisSessionStore

from prismclaw.app.auth.auth import get_current_user
from prismclaw.app.session_router import SessionRouter
from prismclaw.app.web import routes as web_routes
from prismclaw.app.web.connection import ConnectionRegistry
from prismclaw.app.web.routers import experts as experts_router
from prismclaw.app.web.routers import skills as skills_router
from prismclaw.assembly.experts.load_wiring import assemble_expert_load_result
from prismclaw.engine.execution.capabilities.assembly import assemble_capability_catalog
from prismclaw.engine.execution.capabilities.catalog import SkillCatalogEntry
from prismclaw.engine.execution.capabilities.extension_manager import ExtensionManager
from prismclaw.engine.execution.capabilities.view import derive_skill_view
from prismclaw.engine.experts.loading.load_result import ExpertPackage, PackageLoadResult
from prismclaw.engine.experts.manifest import ExpertManifest
from prismclaw.engine.experts.registry.expert_registry import (
    ExpertRegistry,
    ExpertRegistryIssue,
)
from prismclaw.engine.experts.scope import build_session_scope
from prismclaw.infra.environment_catalog import EnvironmentCatalog
from prismclaw.schema.agent.domains import SkillSource
from prismclaw.schema.agent.session import SessionEvent, SessionEventType, SessionHeader
from prismclaw.schema.services.skills import SkillManifest, qualified_id

SESSION_ID = "web:tester:default:session-1"
BACKEND_ROOT = Path(__file__).resolve().parents[3]
EXPERTS_ROOT = BACKEND_ROOT / ".prismclaw" / "experts"
BASE_SKILLS_ROOT = BACKEND_ROOT / ".prismclaw" / "skills"


def _expert_package(
    tmp_path: Path,
    name: str,
    *,
    expert_type: str = "agent",
    skills: tuple[str, ...] = (),
) -> ExpertPackage:
    root = tmp_path / "experts" / name
    (root / ".plugin").mkdir(parents=True)
    (root / "agents").mkdir()
    display_name = {"en": name, "zh": f"{name} 展示名"}
    members = []
    if expert_type == "team":
        members = [
            {
                "id": f"{name}-lead",
                "displayName": display_name,
                "profession": display_name,
                "avatar": "avatars/lead.png",
                "role": "lead",
            }
        ]
    raw_manifest = {
        "name": name,
        "version": "1.0.0",
        "description": f"{name} package description",
        "license": "Apache-2.0",
        "expertType": expert_type,
        "agentName": f"{name}-lead",
        "displayName": display_name,
        "profession": display_name,
        "displayDescription": (
            "用于验证专家列表与详情展示字段的完整中文描述，覆盖专业能力和输出边界。"
        ),
        "avatar": "avatars/lead.png",
        "categoryId": "test",
        "categoryName": "测试分组",
        "tags": ["test", "demo", "expert"],
        "quickPrompts": [
            {"en": "Start", "zh": "开始"},
            {"en": "Continue", "zh": "继续"},
            {"en": "Wrap up", "zh": "收尾"},
        ],
        "members": members,
    }
    (root / ".plugin" / "plugin.json").write_text(
        json.dumps(raw_manifest), encoding="utf-8"
    )
    (root / "agents" / f"{name}-lead.md").write_text(
        f"---\nname: {name}-lead\n---\n{name} persona prompt\n", encoding="utf-8"
    )
    return ExpertPackage(
        name=name,
        source="experts",
        path=str(root),
        root_path=root,
        manifest=ExpertManifest.model_validate(raw_manifest),
        skills=[
            SkillManifest(
                name=skill,
                name_zh=f"{skill} 中文名",
                description=f"{skill} description",
            )
            for skill in skills
        ],
    )


@pytest.fixture
def api_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[TestClient, FakeRedisSessionStore]:
    writer = _expert_package(tmp_path, "writer", skills=("draft",))
    global_skills = [
        SkillManifest(name="pdf", name_zh="PDF 处理", description="pdf base skill")
    ]
    team = _expert_package(tmp_path, "clinical-team", expert_type="team")
    research = _expert_package(
        tmp_path,
        "research",
        skills=("search", *(f"skill-{index}" for index in range(21))),
    )
    categories = {
        "search": "信息检索",
        "skill-0": "文档生成",
        "skill-1": "信息检索",
        "skill-2": "数据分析",
        "skill-3": "文档生成",
        "skill-4": "事实核查",
        "skill-5": "研究规划",
        "skill-6": "事实核查",
    }
    for skill in research.skills:
        skill.category = categories.get(skill.name)
    research.skills.extend(
        [
            SkillManifest(name="research-playbook", category="研究专家"),
            SkillManifest(name="uncategorized"),
            SkillManifest(name="blank-category", category="   "),
        ]
    )
    experts = [writer, team, research]
    extension_manager = ExtensionManager()
    extension_manager.load_from_load_result(
        PackageLoadResult(enabled=experts, global_skills=global_skills)
    )
    builtin = ExpertRegistry(
        experts,
        global_skills=global_skills,
        issues=[
            ExpertRegistryIssue(
                code="manifest_parse",
                expert_id="broken",
                message="broken failed to load",
            )
        ],
    )
    header = SessionHeader(
        id=SESSION_ID,
        session_key="web:tester:default",
        workspace_id="default",
        agent_id="agent-1",
        selected_skill_ids=["research:search"],
    )
    store = FakeRedisSessionStore()
    asyncio.run(
        store.commit_events(
            [
                SessionEvent(
                    seq=0,
                    type=SessionEventType.SESSION_CREATED,
                    session_id=SESSION_ID,
                    data={"type": "session_created", "header": header.model_dump()},
                )
            ]
        )
    )
    session_router = SessionRouter(store=store)
    monkeypatch.setattr(web_routes, "_store", store)
    monkeypatch.setattr(web_routes, "_session_router", session_router)

    app = FastAPI()
    app.state.web_deps = SimpleNamespace(
        session_store=store,
        session_router=session_router,
        connection_registry=ConnectionRegistry(),
        runner_deps=SimpleNamespace(
            expert=SimpleNamespace(
                extension_manager=extension_manager,
                expert_registry=builtin,
            )
        ),
    )
    app.dependency_overrides[get_current_user] = lambda: "tester"
    app.include_router(web_routes.web_router)
    return TestClient(app), store


def _error_code(response: object) -> str:
    return response.json()["detail"]["code"]  # type: ignore[attr-defined,no-any-return]


def test_expert_list_and_read_only_detail_include_display_fields(
    api_client: tuple[TestClient, FakeRedisSessionStore],
) -> None:
    client, _ = api_client

    listed = client.get("/api/experts")

    assert listed.status_code == 200
    rows = listed.json()
    assert [row["id"] for row in rows] == ["clinical-team", "research", "writer"]
    assert rows[0]["expertType"] == "team"
    assert "name" not in rows[0]
    assert "type" not in rows[0]
    assert rows[0]["displayName"]["zh"] == "clinical-team 展示名"
    assert rows[0]["profession"]["en"] == "clinical-team"
    assert rows[0]["description"]
    assert rows[0]["license"] == "Apache-2.0"
    assert rows[0]["avatarUrl"] == "/api/experts/clinical-team/avatar"
    assert rows[0]["members"][0]["role"] == "lead"
    assert rows[0]["ability_categories"] == []
    assert rows[0]["category_id"] == "test"
    assert rows[0]["category_name"] == "测试分组"
    assert rows[1]["ability_categories"] == [
        "信息检索",
        "文档生成",
        "数据分析",
        "事实核查",
        "研究规划",
    ]
    assert rows[2]["ability_categories"] == []
    assert all(
        isinstance(row["category_id"], str)
        and isinstance(row["category_name"], str)
        and "skills" not in row
        and "skill_count" not in row
        for row in rows
    )
    assert "research-playbook" not in json.dumps(rows[1], ensure_ascii=False)

    detail = client.get("/api/experts/writer")

    assert detail.status_code == 200
    assert detail.json() == rows[2]
    assert "skills" not in detail.json()
    assert "skill_count" not in detail.json()
    assert "prompt" not in detail.json()
    assert "draft" not in json.dumps(detail.json(), ensure_ascii=False)


@pytest.mark.asyncio
async def test_shipped_packages_expose_expected_ability_categories() -> None:
    """真实目录装配验证分类口径：守计算规则，不守某一时刻的数量。

    期望值在测试内独立重算（不调用被测的 ``_ability_categories``），
    这样实现若改动口径会被抓到；而内容增长导致的分类数变化不会误报。
    末尾的 ai-law 断言是领域语义锚点（守分类映射不被污染），不是数量快照。
    """
    # 本测试验证法律包的分类映射；医疗包由医疗域测试独立验收，避免其
    # 并发开发中的清单缺失误阻塞法律回归。
    from tests.engine.experts.test_category_vocabulary import (
        APPROVED_TEAM_IDS,
        FIRST_PARTY_LAW_EXPERTS,
    )

    law_ids = FIRST_PARTY_LAW_EXPERTS | APPROVED_TEAM_IDS
    result = await assemble_expert_load_result(directories=[EXPERTS_ROOT])

    assert not [error for error in result.errors if error.expert in law_ids]
    enabled_ids = {package.name for package in result.enabled}
    assert law_ids <= enabled_ids

    for package in result.enabled:
        if package.name not in law_ids:
            continue
        summary = experts_router._summary(
            package, experts_router._expert_manifest(package)
        )
        expected = list(
            dict.fromkeys(
                category
                for skill in package.skills
                if not skill.name.endswith("-playbook")
                if (category := (skill.category or "").strip())
            )
        )
        assert summary.ability_categories == expected
        assert len(summary.ability_categories) == len(set(summary.ability_categories))
        assert isinstance(summary.category_id, str)
        assert isinstance(summary.category_name, str)

    ai_law = next(package for package in result.enabled if package.name == "ai-law")
    ai_law_summary = experts_router._summary(
        ai_law, experts_router._expert_manifest(ai_law)
    )
    assert ai_law_summary.ability_categories == ["AI 治理"]


@pytest.mark.asyncio
async def test_shipped_medical_capabilities_are_loaded() -> None:
    medical_ids = {
        "record-med", "translation-med", "case-analysis-med",
        "medication-safety-med", "patient-education-med", "medical-evidence-med",
        "literature-review-med", "study-design-med", "biostatistics-med",
        "medical-writing-med", "wellness-med", "psych-counseling",
        "tcm-classics", "compliance-med", "contracts-med", "informatics-med",
        "record-quality-team", "clinical-research-team",
    }
    result = await assemble_expert_load_result(directories=[EXPERTS_ROOT])
    assert not result.errors

    medical_packages = [package for package in result.enabled if package.name in medical_ids]
    assert {package.name for package in medical_packages} == medical_ids


def test_create_session_selects_expert_and_session_detail_returns_state(
    api_client: tuple[TestClient, FakeRedisSessionStore],
) -> None:
    client, _ = api_client

    created = client.post("/api/sessions", json={"expert_id": "writer"})

    assert created.status_code == 200
    session_id = created.json()["session_id"]
    assert created.json()["expert_state"] == {
        "expert_id": "writer",
        "source": "user",
        "selected_skill_ids": [],
        "unavailable_reason": None,
    }
    detail = client.get(f"/api/sessions/{session_id}")
    assert detail.status_code == 200
    assert detail.json()["expert_state"] == created.json()["expert_state"]


def test_switch_and_cancel_expert_return_authoritative_state(
    api_client: tuple[TestClient, FakeRedisSessionStore],
) -> None:
    client, store = api_client

    selected = client.post(
        f"/api/sessions/{SESSION_ID}/expert", json={"expert_id": "clinical-team"}
    )

    assert selected.status_code == 200
    assert selected.json() == {
        "expert_id": "clinical-team",
        "source": "user",
        "selected_skill_ids": ["research:search"],
        "unavailable_reason": "EXTERNAL_SKILLS_CONFLICT",
    }

    cancelled = client.delete(f"/api/sessions/{SESSION_ID}/expert")

    assert cancelled.status_code == 200
    assert cancelled.json() == {
        "expert_id": None,
        "source": "user",
        "selected_skill_ids": ["research:search"],
        "unavailable_reason": None,
    }
    persisted = asyncio.run(store.load(SESSION_ID))
    assert persisted is not None
    assert persisted.header.last_user_prompt_expert_selection == "clinical-team"


def test_successful_select_and_cancel_broadcast_expert_state_changed(
    api_client: tuple[TestClient, FakeRedisSessionStore],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _ = api_client
    broadcast = AsyncMock(return_value=0)
    monkeypatch.setattr(experts_router, "broadcast_to_user", broadcast)

    selected = client.post(
        f"/api/sessions/{SESSION_ID}/expert", json={"expert_id": "writer"}
    )
    cancelled = client.delete(f"/api/sessions/{SESSION_ID}/expert")

    assert selected.status_code == 200
    assert cancelled.status_code == 200
    assert broadcast.await_args_list == [
        call(
            client.app,
            "tester",
            "expert.state_changed",
            {"session_id": SESSION_ID},
        ),
        call(
            client.app,
            "tester",
            "expert.state_changed",
            {"session_id": SESSION_ID},
        ),
    ]


def test_failed_select_and_cancel_do_not_broadcast(
    api_client: tuple[TestClient, FakeRedisSessionStore],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _ = api_client
    broadcast = AsyncMock(return_value=0)
    monkeypatch.setattr(experts_router, "broadcast_to_user", broadcast)

    selected = client.post(
        f"/api/sessions/{SESSION_ID}/expert", json={"expert_id": "missing"}
    )
    cancelled = client.delete("/api/sessions/missing-session/expert")

    assert selected.status_code == 404
    assert _error_code(selected) == "EXPERT_NOT_FOUND"
    assert cancelled.status_code == 404
    broadcast.assert_not_awaited()


def test_expert_avatar_served_from_manifest_path(
    api_client: tuple[TestClient, FakeRedisSessionStore], tmp_path: Path
) -> None:
    """头像唯一入口：按 manifest.avatar 读取包内文件；文件缺失时 404（不猜文件名）。"""
    client, _ = api_client

    assert client.get("/api/experts/writer/avatar").status_code == 404

    avatar = tmp_path / "experts" / "writer" / "avatars" / "lead.png"
    avatar.parent.mkdir(parents=True)
    avatar.write_bytes(b"\x89PNG\r\n\x1a\n")

    served = client.get("/api/experts/writer/avatar")
    assert served.status_code == 200
    assert served.content == b"\x89PNG\r\n\x1a\n"


def test_expert_member_avatar_served_from_manifest_path(
    api_client: tuple[TestClient, FakeRedisSessionStore], tmp_path: Path
) -> None:
    """成员头像按 members[].avatar 取文件；成员不存在或文件缺失时 404。"""
    client, _ = api_client

    listed = client.get("/api/experts").json()
    team = next(item for item in listed if item["id"] == "clinical-team")
    assert team["members"][0]["avatarUrl"].startswith(
        "/api/experts/clinical-team/members/clinical-team-lead/avatar"
    )
    # quickPrompts 直接透传给详情弹窗，固定 3 条
    assert [p["zh"] for p in team["quickPrompts"]] == ["开始", "继续", "收尾"]

    assert (
        client.get("/api/experts/clinical-team/members/clinical-team-lead/avatar").status_code
        == 404
    )
    assert client.get("/api/experts/clinical-team/members/unknown/avatar").status_code == 404
    assert client.get("/api/experts/writer/members/whatever/avatar").status_code == 404

    avatar = tmp_path / "experts" / "clinical-team" / "avatars" / "lead.png"
    avatar.parent.mkdir(parents=True, exist_ok=True)
    avatar.write_bytes(b"\x89PNG\r\n\x1a\n")

    served = client.get("/api/experts/clinical-team/members/clinical-team-lead/avatar")
    assert served.status_code == 200
    assert served.content == b"\x89PNG\r\n\x1a\n"


def test_skill_list_is_grouped_by_package(
    api_client: tuple[TestClient, FakeRedisSessionStore],
) -> None:
    client, _ = api_client

    response = client.get("/api/skills")

    assert response.status_code == 200
    groups = response.json()
    assert [group["expert_name"] for group in groups] == ["research", "writer", "base"]
    research = groups[0]
    assert research["expert_description"] == "research package description"
    skill_ids = [skill["id"] for skill in research["skills"]]
    assert "research:search" in skill_ids
    search = next(skill for skill in research["skills"] if skill["id"] == "research:search")
    assert search["name"] == "search"
    assert search["name_zh"] == "search 中文名"
    assert groups[1]["skills"][0]["id"] == "writer:draft"

    # 基础技能单独成组，使用裸名 ID（不拼接专家前缀）。
    base = groups[2]
    assert [skill["id"] for skill in base["skills"]] == ["pdf"]
    assert base["skills"][0]["name_zh"] == "PDF 处理"


@pytest.mark.asyncio
async def test_skill_list_base_group_contains_all_shipped_global_skills(
    api_client: tuple[TestClient, FakeRedisSessionStore],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result = await assemble_expert_load_result(
        directories=[], extra_skill_dirs=[BASE_SKILLS_ROOT]
    )
    assert result.errors == []
    client, _ = api_client
    extension_manager = client.app.state.web_deps.runner_deps.expert.extension_manager
    extension_manager.load_from_load_result(result)
    web_deps = client.app.state.web_deps
    web_deps.settings_full = SimpleNamespace(
        skills=SimpleNamespace(asset_skills_dir=str(BASE_SKILLS_ROOT))
    )
    web_deps.skill_origin_fns = {
        "classify_skill_origin": lambda *_a, **_kw: SkillSource.BUNDLED,
        "classify_skill_group_path": lambda *_a, **_kw: ["assets"],
        "classify_skill_group_label": lambda *_a, **_kw: "内置",
    }
    web_deps.runner_deps.capability_catalog = assemble_capability_catalog(
        extension_manager=extension_manager
    )

    async def _runner_deps(*_args: object, **_kwargs: object) -> object:
        return web_deps.runner_deps

    web_deps.workspace_runner_deps_fn = _runner_deps
    monkeypatch.setattr(
        skills_router, "_resolve_workspace_root", lambda **_kw: tmp_path
    )

    response = client.get("/api/skills")

    assert response.status_code == 200
    base = next(group for group in response.json() if group["expert_name"] == "base")
    assert {skill["id"] for skill in base["skills"]} == {
        skill.name for skill in result.global_skills
    }

    listed = client.get("/api/skills/list")
    assert listed.status_code == 200
    assert {skill["id"] for skill in listed.json()} == {
        skill.name for skill in result.global_skills
    }
    assert all(skill["expert_name"] is None for skill in listed.json())

    all_skills = client.get("/api/skills/list?scope=all")
    assert all_skills.status_code == 200
    all_ids = {skill["id"] for skill in all_skills.json()}
    assert {skill.name for skill in result.global_skills} <= all_ids
    assert "writer:draft" in all_ids


def test_skill_list_carries_expert_category_and_qualified_identity(
    api_client: tuple[TestClient, FakeRedisSessionStore],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """列表与详情按 qualified id 区分跨包同名技能，并保留专家分组字段。"""
    client, _ = api_client
    builtin = ExpertRegistry(
        [_expert_package(tmp_path, "category-probe", skills=("draft",))],
    )
    entries = [
        SimpleNamespace(
            manifest=SkillManifest(
                name="draft",
                name_zh="草稿",
                description="category-probe draft",
                category="文档处理",
            ),
            expert_name="category-probe",
            expert_description="category-probe package description",
        ),
        SimpleNamespace(
            manifest=SkillManifest(name="draft", description="other-probe draft"),
            expert_name="other-probe",
            expert_description="other-probe package description",
        ),
        SimpleNamespace(
            manifest=SkillManifest(name="draft", description="base draft"),
            expert_name=None,
            expert_description=None,
        ),
    ]

    async def _fake_runtime_skills(
        *_args: object, **_kwargs: object
    ) -> tuple[list[SimpleNamespace], None]:
        return entries, None

    monkeypatch.setattr(skills_router, "_is_asset_skill", lambda *_a, **_kw: True)
    monkeypatch.setattr(skills_router, "_resolve_workspace_root", lambda **_kw: tmp_path)
    monkeypatch.setattr(skills_router, "_list_runtime_skills", _fake_runtime_skills)
    monkeypatch.setattr(skills_router, "_skill_origin", lambda *_a, **_kw: "assets")
    monkeypatch.setattr(skills_router, "_skill_source", lambda *_a, **_kw: "bundled")
    monkeypatch.setattr(
        skills_router,
        "get_web_deps",
        lambda _request: SimpleNamespace(
            settings_full=SimpleNamespace(
                skills=SimpleNamespace(asset_skills_dir=str(tmp_path))
            ),
            skill_origin_fns={
                "classify_skill_group_path": lambda *_a, **_kw: ["assets"],
                "classify_skill_group_label": lambda *_a, **_kw: "内置",
            },
        ),
    )
    monkeypatch.setattr(
        skills_router, "get_expert_registry", lambda _request: builtin
    )

    response = client.get("/api/skills/list")

    assert response.status_code == 200
    items = response.json()
    assert [item["id"] for item in items] == [
        "category-probe:draft",
        "other-probe:draft",
        "draft",
    ]
    assert [item["name"] for item in items] == ["draft", "draft", "draft"]
    assert items[0]["expert_name"] == "category-probe"
    assert items[0]["expert_type"] == "agent"
    assert items[0]["expert_category_id"] == "test"
    assert items[0]["expert_category_name"] == "测试分组"

    details = [
        client.get(f"/api/skills/{skill_id}")
        for skill_id in ("category-probe:draft", "other-probe:draft", "draft")
    ]
    assert [detail.status_code for detail in details] == [200, 200, 200]
    assert [detail.json()["description"] for detail in details] == [
        "category-probe draft",
        "other-probe draft",
        "base draft",
    ]


def test_replace_and_remove_skill_selection(
    api_client: tuple[TestClient, FakeRedisSessionStore],
) -> None:
    client, store = api_client

    replaced = client.put(
        f"/api/sessions/{SESSION_ID}/skills",
        json={
            "selected_skill_ids": [
                "writer:draft",
                "research:search",
                "writer:draft",
            ]
        },
    )

    assert replaced.status_code == 200
    assert replaced.json() == {
        "session_id": SESSION_ID,
        "selected_skill_ids": ["writer:draft", "research:search"],
    }

    removed = client.delete(f"/api/sessions/{SESSION_ID}/skills/research:search")

    assert removed.status_code == 200
    assert removed.json()["selected_skill_ids"] == ["writer:draft"]
    persisted = asyncio.run(store.load(SESSION_ID))
    assert persisted is not None
    assert persisted.header.selected_skill_ids == ["writer:draft"]


def test_skill_selection_scope_and_view_form_selected_package_union(
    api_client: tuple[TestClient, FakeRedisSessionStore],
) -> None:
    client, store = api_client
    expert_deps = client.app.state.web_deps.runner_deps.expert
    registry: ExpertRegistry = expert_deps.expert_registry
    writer = registry.get("writer")
    assert writer is not None
    writer.skills.append(
        SkillManifest(name="review", name_zh="复核", description="review description")
    )

    base_only = client.put(
        f"/api/sessions/{SESSION_ID}/skills",
        json={"selected_skill_ids": ["pdf"]},
    )

    assert base_only.status_code == 200
    assert base_only.json() == {
        "session_id": SESSION_ID,
        "selected_skill_ids": ["pdf"],
    }
    base_persisted = asyncio.run(store.load(SESSION_ID))
    assert base_persisted is not None
    assert base_persisted.header.selected_skill_ids == ["pdf"]
    base_catalog = EnvironmentCatalog(
        expert_registry=registry,
    ).snapshot()
    assert build_session_scope(base_persisted.header, base_catalog).tool_owners == frozenset()

    combined = client.put(
        f"/api/sessions/{SESSION_ID}/skills",
        json={"selected_skill_ids": ["pdf", "writer:draft"]},
    )

    assert combined.status_code == 200
    assert combined.json() == {
        "session_id": SESSION_ID,
        "selected_skill_ids": ["pdf", "writer:draft"],
    }
    persisted = asyncio.run(store.load(SESSION_ID))
    assert persisted is not None
    assert persisted.header.selected_skill_ids == ["pdf", "writer:draft"]
    catalog = EnvironmentCatalog(
        expert_registry=registry,
    ).snapshot()
    scope = build_session_scope(persisted.header, catalog)
    assert scope.tool_owners == frozenset({"writer"})

    entries = [
        SkillCatalogEntry(
            name=descriptor.manifest.name,
            description=descriptor.manifest.description,
            location=descriptor.manifest.file_path,
            instructions=descriptor.manifest.body or "",
            manifest=descriptor.manifest,
            expert_name=None,
        )
        for descriptor in expert_deps.extension_manager.iter_skill_descriptors()
        if descriptor.expert_name is None
    ]
    entries.extend(
        SkillCatalogEntry(
            name=skill.name,
            description=skill.description,
            location=skill.file_path,
            instructions=skill.body or "",
            manifest=skill,
            expert_name=expert.name,
        )
        for expert in registry.list_experts()
        for skill in expert.skills
    )
    skill_view = derive_skill_view(scope, entries)
    effective_ids = {
        qualified_id(owner, name)
        for owner, names in skill_view.surface.by_owner.items()
        for name in names
    }

    assert effective_ids == {"pdf", "writer:draft", "writer:review"}


@pytest.mark.parametrize(
    ("expert_id", "status", "code"),
    [
        ("missing", 404, "EXPERT_NOT_FOUND"),
        ("broken", 409, "EXPERT_UNAVAILABLE"),
    ],
)
def test_expert_selection_and_detail_reject_unavailable_ids(
    api_client: tuple[TestClient, FakeRedisSessionStore],
    expert_id: str,
    status: int,
    code: str,
) -> None:
    client, _ = api_client

    selected = client.post(
        f"/api/sessions/{SESSION_ID}/expert", json={"expert_id": expert_id}
    )
    detail = client.get(f"/api/experts/{expert_id}")

    assert selected.status_code == status
    assert _error_code(selected) == code
    assert selected.json()["detail"]["reason"] == selected.json()["detail"]["message"]
    assert detail.status_code == status
    assert _error_code(detail) == code


def test_skill_selection_rejects_unknown_and_over_limit(
    api_client: tuple[TestClient, FakeRedisSessionStore],
) -> None:
    client, store = api_client

    unknown = client.put(
        f"/api/sessions/{SESSION_ID}/skills",
        json={"selected_skill_ids": ["research:missing"]},
    )
    over_limit = client.put(
        f"/api/sessions/{SESSION_ID}/skills",
        json={"selected_skill_ids": [f"research:skill-{i}" for i in range(21)]},
    )

    assert unknown.status_code == 404
    assert _error_code(unknown) == "EXPERT_NOT_FOUND"
    assert over_limit.status_code == 400
    assert _error_code(over_limit) == "SKILL_SELECTION_LIMIT"
    persisted = asyncio.run(store.load(SESSION_ID))
    assert persisted is not None
    assert persisted.header.selected_skill_ids == ["research:search"]


def _seed_stale_skill_selection(store: FakeRedisSessionStore, skill_ids: list[str]) -> None:
    asyncio.run(
        store.commit_events(
            [
                SessionEvent(
                    seq=0,
                    type=SessionEventType.REQUEST_HEADER,
                    session_id=SESSION_ID,
                    data={
                        "type": "request/header",
                        "header": {"selected_skill_ids": skill_ids},
                        "reason": "test_asset_pruning",
                    },
                )
            ]
        )
    )


def test_put_skill_selection_preserves_stale_ids_but_rejects_new_unknown_ids(
    api_client: tuple[TestClient, FakeRedisSessionStore],
) -> None:
    client, store = api_client
    stale = ["writer:removed", "research:also-removed"]
    _seed_stale_skill_selection(store, stale)

    preserved = client.put(
        f"/api/sessions/{SESSION_ID}/skills",
        json={"selected_skill_ids": [*stale, "pdf"]},
    )

    assert preserved.status_code == 200
    assert preserved.json()["selected_skill_ids"] == [*stale, "pdf"]

    rejected = client.put(
        f"/api/sessions/{SESSION_ID}/skills",
        json={"selected_skill_ids": [*stale, "research:brand-new-unknown"]},
    )

    assert rejected.status_code == 404
    persisted = asyncio.run(store.load(SESSION_ID))
    assert persisted is not None
    assert persisted.header.selected_skill_ids == [*stale, "pdf"]


def test_delete_stale_skill_from_over_limit_legacy_list_is_allowed(
    api_client: tuple[TestClient, FakeRedisSessionStore],
) -> None:
    client, _store = api_client
    stale = [f"writer:removed-{index}" for index in range(22)]
    _seed_stale_skill_selection(_store, stale)

    response = client.delete(f"/api/sessions/{SESSION_ID}/skills/writer:removed-0")

    assert response.status_code == 200
    assert response.json()["selected_skill_ids"] == stale[1:]


def test_over_limit_legacy_list_cannot_be_used_to_add_more_skills(
    api_client: tuple[TestClient, FakeRedisSessionStore],
) -> None:
    client, store = api_client
    stale = [f"writer:removed-{index}" for index in range(22)]
    _seed_stale_skill_selection(store, stale)

    response = client.put(
        f"/api/sessions/{SESSION_ID}/skills",
        json={"selected_skill_ids": [*stale, "pdf"]},
    )

    assert response.status_code == 400
    assert _error_code(response) == "SKILL_SELECTION_LIMIT"


def test_delete_stale_skill_succeeds_while_other_stale_ids_remain(
    api_client: tuple[TestClient, FakeRedisSessionStore],
) -> None:
    client, store = api_client
    _seed_stale_skill_selection(store, ["writer:removed", "research:also-removed"])

    first = client.delete(f"/api/sessions/{SESSION_ID}/skills/writer:removed")

    assert first.status_code == 200
    assert first.json()["selected_skill_ids"] == ["research:also-removed"]

    second = client.delete(f"/api/sessions/{SESSION_ID}/skills/research:also-removed")

    assert second.status_code == 200
    assert second.json()["selected_skill_ids"] == []


def test_delete_skill_uses_qualified_identity_and_bare_base_name(
    api_client: tuple[TestClient, FakeRedisSessionStore],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    client, _store = api_client
    base_dir = tmp_path / "base-shared"
    base_dir.mkdir()
    base_file = base_dir / "SKILL.md"
    base_file.write_text("base", encoding="utf-8")
    expert_entry = SimpleNamespace(
        name="shared",
        manifest=SkillManifest(
            name="shared",
            file_path=str(tmp_path / "expert-shared" / "SKILL.md"),
            source=SkillSource.EXPERT,
        ),
        expert_name="writer",
    )
    base_entry = SimpleNamespace(
        name="shared",
        manifest=SkillManifest(
            name="shared",
            file_path=str(base_file),
            source=SkillSource.PERSONAL,
        ),
        expert_name=None,
    )
    entries = [expert_entry, base_entry]

    async def _fake_runtime_skills(
        *_args: object, **_kwargs: object
    ) -> tuple[list[SimpleNamespace], None]:
        return entries, None

    monkeypatch.setattr(skills_router, "_list_runtime_skills", _fake_runtime_skills)
    monkeypatch.setattr(skills_router, "_resolve_workspace_root", lambda **_kw: tmp_path)
    monkeypatch.setattr(
        skills_router,
        "get_web_deps",
        lambda _request: SimpleNamespace(settings_full=SimpleNamespace()),
    )
    monkeypatch.setattr(
        skills_router,
        "_skill_origin",
        lambda manifest, *_args, **_kwargs: manifest.source,
    )
    monkeypatch.setattr(
        skills_router, "_invalidate_expert_runtime_state", lambda *_args, **_kwargs: None
    )

    expert_response = client.delete("/api/skills/writer:shared")

    assert expert_response.status_code == 403
    assert expert_response.json()["detail"] == "Cannot delete expert-provided skills"
    assert base_file.is_file()

    base_response = client.delete("/api/skills/shared")

    assert base_response.status_code == 200
    assert base_response.json() == {"ok": True}
    assert not base_dir.exists()
