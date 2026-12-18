"""输入期专家推荐（POST /api/experts/suggest + ExpertSuggestService）测试。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from prismclaw.app.auth.auth import get_current_user
from prismclaw.app.web import routes as web_routes
from prismclaw.app.web.routers import experts as experts_router
from prismclaw.engine.experts.loading.load_result import ExpertPackage
from prismclaw.engine.experts.manifest import ExpertManifest
from prismclaw.engine.experts.registry.expert_registry import ExpertRegistry
from prismclaw.engine.services.expert_suggest import (
    MAX_CANDIDATES,
    MAX_OUTPUT_TOKENS,
    MAX_TEXT_CHARS,
    ExpertSuggestService,
    SuggestCatalogEntry,
    build_system_prompt,
    parse_expert_ids,
)

# ── 测试桩 ──────────────────────────────────────────────────────────────


class _StubLLM:
    """记录请求并返回固定文本的 LLM 客户端桩。"""

    def __init__(
        self,
        text: str = "",
        *,
        raises: Exception | None = None,
        delay: float = 0.0,
    ) -> None:
        self.text = text
        self.calls: list[SimpleNamespace] = []
        self._raises = raises
        self._delay = delay

    async def complete(
        self,
        *,
        request: object,
        temperature: float | None = None,
        **_: object,
    ) -> SimpleNamespace:
        self.calls.append(SimpleNamespace(request=request, temperature=temperature))
        if self._delay:
            await asyncio.sleep(self._delay)
        if self._raises is not None:
            raise self._raises
        return SimpleNamespace(text=self.text)


def _entries(*ids: str) -> list[SuggestCatalogEntry]:
    return [
        SuggestCatalogEntry(
            id=expert_id,
            name=f"{expert_id} 中文名",
            category="测试分组",
            profession=f"{expert_id} 专家",
            description=f"{expert_id} 的完整中文描述",
        )
        for expert_id in ids
    ]


def _expert_package(tmp_path: Path, name: str, *, broken_manifest: bool = False) -> ExpertPackage:
    root = tmp_path / "experts" / name
    (root / ".plugin").mkdir(parents=True)
    (root / "agents").mkdir()
    display_name = {"en": name, "zh": f"{name} 展示名"}
    raw_manifest = {
        "name": name,
        "version": "1.0.0",
        "description": f"{name} package description",
        "expertType": "agent",
        "agentName": f"{name}-lead",
        "displayName": display_name,
        "profession": {"en": f"{name}-profession", "zh": f"{name} 专业头衔"},
        "displayDescription": {
            "en": f"{name} english description",
            "zh": f"{name} 用于输入期推荐的中文说明",
        },
        "avatar": "avatars/lead.png",
        "categoryId": "test",
        "categoryName": "测试分组",
        "tags": ["test", "demo", "expert"],
        "quickPrompts": [
            {"en": "Start", "zh": "开始"},
            {"en": "Continue", "zh": "继续"},
            {"en": "Wrap up", "zh": "收尾"},
        ],
    }
    if not broken_manifest:
        (root / ".plugin" / "plugin.json").write_text(json.dumps(raw_manifest), encoding="utf-8")
    (root / "agents" / f"{name}-lead.md").write_text(
        f"---\nname: {name}-lead\n---\n{name} persona prompt\n", encoding="utf-8"
    )
    return ExpertPackage(
        name=name,
        source="experts",
        path=str(root),
        root_path=root,
        manifest=ExpertManifest.model_validate(raw_manifest),
        skills=[],
    )


def _build_app(
    tmp_path: Path,
    *,
    names: tuple[str, ...] = ("writer", "reviewer"),
    llm_client: object | None = None,
    broken: tuple[str, ...] = (),
) -> FastAPI:
    experts = [_expert_package(tmp_path, name) for name in names]
    experts.extend(_expert_package(tmp_path, name, broken_manifest=True) for name in broken)
    builtin = ExpertRegistry(experts)
    app = FastAPI()
    app.state.web_deps = SimpleNamespace(
        llm_client=llm_client,
        web_settings=SimpleNamespace(jwt_secret="test-secret"),
        runner_deps=SimpleNamespace(
            expert=SimpleNamespace(expert_registry=builtin),
        ),
    )
    app.include_router(web_routes.web_router)
    return app


@pytest.fixture
def stub_llm() -> _StubLLM:
    return _StubLLM()


def _client(app: FastAPI, *, authenticated: bool = True) -> TestClient:
    if authenticated:
        app.dependency_overrides[get_current_user] = lambda: "tester"
    return TestClient(app)


# ── ExpertSuggestService 单元测试 ───────────────────────────────────────


def test_build_system_prompt_lists_compact_catalog_lines() -> None:
    prompt = build_system_prompt(_entries("contract-review", "labor-dispute"))

    assert "- contract-review | contract-review 中文名 | 测试分组 | contract-review 专家" in prompt
    assert '{"experts": []}' in prompt
    assert "最多 3 个" in prompt


def test_build_system_prompt_carries_task_shape_criteria() -> None:
    """判定依据对齐会话内 expert_discovery：任务表面形态，而非产出重要性。

    不写死业务领域清单（投资金融/招聘/教育等），也不加「目录为准」这类
    不言自明的话——锚点与目录里的真实专家不一致时会误导模型硬凑。
    """
    prompt = build_system_prompt(_entries("contract-review"))

    for phrase in ("专业判断", "深入调研", "特定专业角色", "多角色协同"):
        assert phrase in prompt
    assert "表面形态" in prompt
    assert "不是对产出重要性的评估" in prompt
    for phrase in ("包括但不限于", "投资与金融", "财务与审计", "招聘与人事", "工程与架构"):
        assert phrase not in prompt
    assert "以下方目录为准" not in prompt
    assert "只输出 JSON" in prompt
    assert "不要因为目录里有相近领域就硬凑" in prompt
    assert "逐字取自目录" in prompt
    assert "未命中" in prompt


def test_parse_expert_ids_accepts_plain_and_fenced_json() -> None:
    assert parse_expert_ids('{"experts": ["writer"]}') == ["writer"]
    assert parse_expert_ids('```json\n{"experts": ["writer", "reviewer"]}\n```') == [
        "writer",
        "reviewer",
    ]
    assert parse_expert_ids('结果如下：{"experts": ["a"]}') == ["a"]
    assert parse_expert_ids("not json") == []
    assert parse_expert_ids('{"experts": "writer"}') == []
    assert parse_expert_ids('{"other": ["writer"]}') == []
    assert parse_expert_ids('{"experts": ["writer", 3, null, "  "]}') == ["writer"]


@pytest.mark.asyncio
async def test_suggest_whitelists_dedupes_and_caps_candidates() -> None:
    stub = _StubLLM('{"experts": ["writer", "writer", "ghost", "reviewer", "editor", "extra"]}')
    service = ExpertSuggestService(stub)  # type: ignore[arg-type]

    result = await service.suggest(
        "帮我写一份合同", _entries("writer", "reviewer", "editor", "extra")
    )

    assert result == ["writer", "reviewer", "editor"]
    assert len(result) == MAX_CANDIDATES


@pytest.mark.asyncio
async def test_suggest_sends_directory_prompt_and_truncates_long_input() -> None:
    stub = _StubLLM('{"experts": []}')
    service = ExpertSuggestService(stub)  # type: ignore[arg-type]
    long_text = "合" * (MAX_TEXT_CHARS + 500)

    await service.suggest(long_text, _entries("writer"))

    assert len(stub.calls) == 1
    call = stub.calls[0]
    request = call.request
    assert call.temperature == 0.0
    assert request.max_output_tokens == MAX_OUTPUT_TOKENS
    assert request.context_payload is None
    assert len(request.messages[0]["content"]) == MAX_TEXT_CHARS
    assert "- writer | writer 中文名 | 测试分组 | writer 专家" in request.system


@pytest.mark.asyncio
async def test_suggest_returns_empty_on_invalid_output_error_and_timeout() -> None:
    invalid = ExpertSuggestService(_StubLLM("这不是 JSON"))  # type: ignore[arg-type]
    failing = ExpertSuggestService(_StubLLM(raises=RuntimeError("boom")))  # type: ignore[arg-type]
    slow = ExpertSuggestService(_StubLLM('{"experts": ["writer"]}', delay=1.0), timeout_s=0.01)  # type: ignore[arg-type]

    assert await invalid.suggest("合同审查", _entries("writer")) == []
    assert await failing.suggest("合同审查", _entries("writer")) == []
    assert await slow.suggest("合同审查", _entries("writer")) == []


@pytest.mark.asyncio
async def test_suggest_skips_llm_for_blank_text_or_empty_catalog() -> None:
    stub = _StubLLM('{"experts": ["writer"]}')
    service = ExpertSuggestService(stub)  # type: ignore[arg-type]

    assert await service.suggest("   \n ", _entries("writer")) == []
    assert await service.suggest("帮我写合同", []) == []

    assert stub.calls == []


# ── API 路由测试 ────────────────────────────────────────────────────────


def test_suggest_endpoint_returns_catalog_display_fields(tmp_path: Path) -> None:
    stub = _StubLLM('{"experts": ["reviewer", "writer"]}')
    app = _build_app(tmp_path, llm_client=stub)

    response = _client(app).post("/api/experts/suggest", json={"text": "帮我审查劳动合同"})

    assert response.status_code == 200
    experts = response.json()["experts"]
    assert [item["id"] for item in experts] == ["reviewer", "writer"]
    first = experts[0]
    assert first["displayName"] == {"en": "reviewer", "zh": "reviewer 展示名"}
    assert first["profession"] == {"en": "reviewer-profession", "zh": "reviewer 专业头衔"}
    assert first["avatarUrl"] == "/api/experts/reviewer/avatar"
    assert "members" not in first and "quickPrompts" not in first
    # 目录条目进 prompt：中文名 / 分类 / 专业定位 / 说明都在目录行里
    system = stub.calls[0].request.system
    assert "- reviewer | reviewer 展示名 | 测试分组 | reviewer 专业头衔 |" in system
    assert "reviewer 用于输入期推荐的中文说明" in system


def test_suggest_endpoint_drops_unknown_and_duplicate_ids(tmp_path: Path) -> None:
    stub = _StubLLM('{"experts": ["ghost", "writer", "writer", "not-deployed"]}')
    app = _build_app(tmp_path, llm_client=stub)

    response = _client(app).post("/api/experts/suggest", json={"text": "写个通知"})

    assert response.status_code == 200
    assert [item["id"] for item in response.json()["experts"]] == ["writer"]


def test_suggest_endpoint_fails_open_without_llm_or_text(tmp_path: Path) -> None:
    stub = _StubLLM('{"experts": ["writer"]}')
    no_llm_app = _build_app(tmp_path / "a", llm_client=None)
    stub_app = _build_app(tmp_path / "b", llm_client=stub)

    no_llm = _client(no_llm_app).post("/api/experts/suggest", json={"text": "写一份合同"})
    blank = _client(stub_app).post("/api/experts/suggest", json={"text": "   "})

    assert no_llm.status_code == 200
    assert no_llm.json() == {"experts": []}
    assert blank.status_code == 200
    assert blank.json() == {"experts": []}
    assert stub.calls == []


def test_suggest_endpoint_skips_broken_manifest_packages(tmp_path: Path) -> None:
    stub = _StubLLM('{"experts": ["broken", "writer"]}')
    app = _build_app(tmp_path, llm_client=stub, broken=("broken",))

    response = _client(app).post("/api/experts/suggest", json={"text": "写一份合同"})

    assert response.status_code == 200
    assert [item["id"] for item in response.json()["experts"]] == ["writer"]
    assert "- broken |" not in stub.calls[0].request.system


def test_suggest_endpoint_requires_auth(tmp_path: Path) -> None:
    app = _build_app(tmp_path, llm_client=_StubLLM('{"experts": ["writer"]}'))

    response = _client(app, authenticated=False).post(
        "/api/experts/suggest", json={"text": "写一份合同"}
    )

    assert response.status_code == 401
    # 路由前缀断言：只有 POST /experts/suggest 开放，GET /experts/{id} 不被吞掉
    assert any(
        route.path == "/experts/suggest" and "POST" in route.methods  # type: ignore[attr-defined]
        for route in experts_router.experts_router.routes
    )
