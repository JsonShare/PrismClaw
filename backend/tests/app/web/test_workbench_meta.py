"""工作台元数据信封端点测试（设计稿 §4.2/§4.3/§4.5/§9）。

覆盖：
- ``PUT /api/workspaces/{id}/workbench-meta`` 校验矩阵 #1–#11 逐条；
- ``GET /api/workspaces/{id}/workbench-meta`` 四态（ok/missing/corrupt/future）；
- ``GET /api/workbench-meta`` 过滤/分页/投影/损坏不隐藏/future 只读/排序；
- 未知信封字段保留、``workspaces.json`` 无新增字段、按域 data 上限覆盖。
"""

from __future__ import annotations

import json
import shutil
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from prismclaw.app.auth.auth import get_current_user
from prismclaw.app.web.routers import workspace as ws_router
from prismclaw.app.web.routers.workspace import workspace_router
from prismclaw.infra import workspace_paths
from prismclaw.infra.workbench_store import workbench_write_lock as real_workbench_lock
from prismclaw.infra.workspace_paths import WORKBENCH_META_FILENAME
from prismclaw.schema.content.workbench import (
    ENVELOPE_ARCHIVED,
    ENVELOPE_CORRUPT_JSON,
    ENVELOPE_DATA_MAX_BYTES,
    ENVELOPE_DATA_TOO_LARGE,
    ENVELOPE_DATA_VERSION_CONFLICT,
    ENVELOPE_DOMAIN_CONFLICT,
    ENVELOPE_DOMAIN_INVALID,
    ENVELOPE_DOMAIN_MANAGED,
    ENVELOPE_FUTURE_VERSION,
    ENVELOPE_ID_MISMATCH,
    ENVELOPE_INVALID,
    ENVELOPE_SCHEMA_VERSION,
    WORKSPACE_ID_INVALID,
    WORKSPACE_NOT_FOUND,
)

USER = "tester"
WID = "article-1a2b3c4d"


def _env(wid: str = WID, **overrides: object) -> dict[str, object]:
    env: dict[str, object] = {
        "schemaVersion": ENVELOPE_SCHEMA_VERSION,
        "id": wid,
        "domain": "personal",
        "name": "标题",
        "status": "active",
        "owner": "",
        "createdAt": "2026-01-01T00:00:00",
        "updatedAt": "2026-01-01T00:00:00",
        "archivedAt": None,
        "data": {"schemaVersion": 1, "templateId": "classic", "density": "standard"},
    }
    env.update(overrides)
    return env


@pytest.fixture()
def user_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(
        workspace_paths, "resolve_user_root", lambda uid, **_kw: tmp_path / f"web_{uid}"
    )
    monkeypatch.setattr(ws_router, "resolve_user_root", lambda uid: tmp_path / f"web_{uid}")
    root = tmp_path / f"web_{USER}"
    (root / "default").mkdir(parents=True)
    (root / WID).mkdir()
    return root


@pytest.fixture()
def app() -> FastAPI:
    app = FastAPI()
    app.state.web_deps = SimpleNamespace(web_settings=SimpleNamespace(jwt_secret="test-secret"))
    app.include_router(workspace_router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: USER
    return app


@pytest.fixture()
def client(app: FastAPI, user_root: Path) -> TestClient:
    return TestClient(app, raise_server_exceptions=False)


def _put(client: TestClient, wid: str, payload: object) -> object:
    return client.put(f"/api/workspaces/{wid}/workbench-meta", json=payload)


def _write_raw(ws_dir: Path, content: str) -> None:
    ws_dir.mkdir(parents=True, exist_ok=True)
    (ws_dir / WORKBENCH_META_FILENAME).write_text(content, encoding="utf-8")


def _error_code(response: object) -> str:
    detail = response.json()["detail"]  # type: ignore[attr-defined]
    return detail["code"]


# ---------------------------------------------------------------------------
# PUT 校验矩阵
# ---------------------------------------------------------------------------


def test_put_requires_auth(app: FastAPI, user_root: Path) -> None:
    app.dependency_overrides.pop(get_current_user)
    client = TestClient(app, raise_server_exceptions=False)
    response = client.put(f"/api/workspaces/{WID}/workbench-meta", json=_env())
    assert response.status_code == 401


@pytest.mark.parametrize("wid", ["sessions", "SESSIONS", "biz_domain", ".work", "default"])
def test_put_rejects_reserved_workspace_id(client: TestClient, wid: str) -> None:
    response = _put(client, wid, _env(wid=wid))
    assert response.status_code == 400
    assert _error_code(response) == WORKSPACE_ID_INVALID


def test_put_rejects_invalid_workspace_id(client: TestClient) -> None:
    response = _put(client, "bad id!", _env(wid="bad id!"))
    assert response.status_code == 400
    assert _error_code(response) == WORKSPACE_ID_INVALID


def test_put_missing_workspace_dir(client: TestClient) -> None:
    response = _put(client, "article-ffffffff", _env(wid="article-ffffffff"))
    assert response.status_code == 404
    assert _error_code(response) == WORKSPACE_NOT_FOUND


def test_put_rejects_non_json_body(client: TestClient) -> None:
    response = client.put(
        f"/api/workspaces/{WID}/workbench-meta",
        content=b"{not json",
        headers={"content-type": "application/json"},
    )
    assert response.status_code == 400
    assert _error_code(response) == ENVELOPE_INVALID


def test_put_rejects_non_object_body(client: TestClient) -> None:
    response = _put(client, WID, ["not", "object"])
    assert response.status_code == 400
    assert _error_code(response) == ENVELOPE_INVALID


def test_put_rejects_id_mismatch(client: TestClient) -> None:
    response = _put(client, WID, _env(wid="article-99999999"))
    assert response.status_code == 400
    assert _error_code(response) == ENVELOPE_ID_MISMATCH


def test_put_rejects_invalid_domain(client: TestClient) -> None:
    response = _put(client, WID, _env(domain="Personal"))
    assert response.status_code == 400
    assert _error_code(response) == ENVELOPE_DOMAIN_INVALID


@pytest.mark.parametrize(
    "overrides",
    [
        {"name": "   "},
        {"name": "a" * 201},
        {"name": "a\nb"},
        {"status": "deleted"},
        {"data": "not-object"},
        {"data": {"schemaVersion": "1"}},
    ],
)
def test_put_rejects_invalid_envelope(client: TestClient, overrides: dict[str, object]) -> None:
    response = _put(client, WID, _env(**overrides))
    assert response.status_code == 400
    assert _error_code(response) == ENVELOPE_INVALID


def test_put_rejects_data_too_large(client: TestClient) -> None:
    response = _put(
        client, WID, _env(data={"schemaVersion": 1, "blob": "x" * ENVELOPE_DATA_MAX_BYTES})
    )
    assert response.status_code == 400
    assert _error_code(response) == ENVELOPE_DATA_TOO_LARGE


def test_put_rejects_future_request_version(client: TestClient) -> None:
    response = _put(client, WID, _env(schemaVersion=ENVELOPE_SCHEMA_VERSION + 1))
    assert response.status_code == 409
    assert _error_code(response) == ENVELOPE_FUTURE_VERSION


def test_put_rejects_when_existing_is_future(client: TestClient, user_root: Path) -> None:
    _write_raw(
        user_root / WID,
        json.dumps(_env(schemaVersion=ENVELOPE_SCHEMA_VERSION + 1), ensure_ascii=False),
    )
    response = _put(client, WID, _env())
    assert response.status_code == 409
    assert _error_code(response) == ENVELOPE_FUTURE_VERSION


def test_put_rejects_domain_conflict(client: TestClient, user_root: Path) -> None:
    _write_raw(user_root / WID, json.dumps(_env(domain="legal"), ensure_ascii=False))
    response = _put(client, WID, _env(domain="personal"))
    assert response.status_code == 409
    assert _error_code(response) == ENVELOPE_DOMAIN_CONFLICT


def test_put_rejects_data_version_downgrade(client: TestClient, user_root: Path) -> None:
    _write_raw(
        user_root / WID,
        json.dumps(_env(data={"schemaVersion": 2}), ensure_ascii=False),
    )
    response = _put(client, WID, _env(data={"schemaVersion": 1}))
    assert response.status_code == 409
    assert _error_code(response) == ENVELOPE_DATA_VERSION_CONFLICT


def test_put_rejects_unarchive(client: TestClient, user_root: Path) -> None:
    _write_raw(user_root / WID, json.dumps(_env(status="archived"), ensure_ascii=False))
    response = _put(client, WID, _env(status="active"))
    assert response.status_code == 409
    assert _error_code(response) == ENVELOPE_ARCHIVED


def test_put_overwrites_corrupt_envelope(client: TestClient, user_root: Path) -> None:
    _write_raw(user_root / WID, "{broken")
    response = _put(client, WID, _env())
    assert response.status_code == 200
    assert response.json()["id"] == WID
    assert json.loads((user_root / WID / WORKBENCH_META_FILENAME).read_text("utf-8"))["id"] == WID


# ---------------------------------------------------------------------------
# PUT 写入语义
# ---------------------------------------------------------------------------


def test_put_writes_envelope_and_refreshes_timestamps(client: TestClient, user_root: Path) -> None:
    payload = _env(createdAt="", updatedAt="", **{"x-extra": {"keep": True}})
    response = _put(client, WID, payload)
    assert response.status_code == 200
    body = response.json()
    assert body["schemaVersion"] == ENVELOPE_SCHEMA_VERSION
    assert body["createdAt"] != ""
    assert body["updatedAt"] == body["createdAt"]
    assert body["x-extra"] == {"keep": True}

    on_disk = json.loads((user_root / WID / WORKBENCH_META_FILENAME).read_text("utf-8"))
    assert on_disk["x-extra"] == {"keep": True}
    assert on_disk["updatedAt"] == body["updatedAt"]


def test_put_keeps_existing_created_at(client: TestClient) -> None:
    response = _put(client, WID, _env(createdAt="2025-05-05T05:05:05"))
    assert response.status_code == 200
    assert response.json()["createdAt"] == "2025-05-05T05:05:05"


def test_put_does_not_touch_workspaces_json(client: TestClient, user_root: Path) -> None:
    meta_file = user_root / "workspaces.json"
    meta_file.write_text(
        json.dumps({WID: {"name": "展示名", "created_at_ms": 1, "sandbox_tier": "standard"}}),
        encoding="utf-8",
    )
    before = meta_file.read_text(encoding="utf-8")
    assert _put(client, WID, _env()).status_code == 200
    assert meta_file.read_text(encoding="utf-8") == before


def test_put_uses_domain_data_max_bytes_override(app: FastAPI, client: TestClient) -> None:
    manifest = SimpleNamespace(key="personal", workbench_data_max_bytes=64)
    bundle = SimpleNamespace(get_manifest=lambda: manifest)
    app.state.domain_bundles = [bundle]
    response = _put(client, WID, _env(data={"schemaVersion": 1, "blob": "x" * 200}))
    assert response.status_code == 400
    assert _error_code(response) == ENVELOPE_DATA_TOO_LARGE


def _mount_domain_api(app: FastAPI, domain: str) -> None:
    """按生产形态挂一条域路由（等价 LegalBundle 经 register_route 挂 /api/legal/*）。

    通道归属闸只依赖路由路径约定，用最小占位路由即可确定性验证，无需拉起整个域包。
    """
    app.add_api_route(
        f"/api/{domain}/case/{{case_id}}",
        lambda: None,
        methods=["GET"],
    )


def test_put_rejects_core_channel_for_domain_with_own_api(app: FastAPI, client: TestClient) -> None:
    # 零配置约定：应用挂载了 /api/legal/* → legal 信封归域后端深管，
    # 通用 PUT 必须 409 且不落盘（不需要任何 yaml / manifest 开关）。
    _mount_domain_api(app, "legal")
    response = _put(client, WID, _env(domain="legal"))
    assert response.status_code == 409
    assert _error_code(response) == ENVELOPE_DOMAIN_MANAGED
    # 拒绝发生在写锁 / 落盘之前：随后 GET 仍为 missing。
    assert client.get(f"/api/workspaces/{WID}/workbench-meta").json()["status"] == "missing"


def test_put_allows_core_channel_for_domain_without_own_api(
    app: FastAPI, client: TestClient
) -> None:
    # personal 无自己的 /api/personal/*（挂载的是别的域路由）：核心通道照常放行。
    _mount_domain_api(app, "medical")
    assert _put(client, WID, _env(domain="personal")).status_code == 200


def test_put_inlock_recheck_rejects_when_dir_deleted_in_race(
    client: TestClient, user_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """M1 竞态：PUT 通过锁外路径校验后，DELETE 在其锁临界区前删了目录。

    用一个「进入真实工作区锁后先 rmtree 再放行请求体」的包装锁确定性复现交错，
    不依赖线程时序：PUT 必须在锁内复查目录并 404，且不得用 mkdir 复活目录。
    """
    ws_dir = user_root / WID

    @contextmanager
    def racing_lock(path: Path):  # noqa: ANN202
        with real_workbench_lock(path):
            shutil.rmtree(ws_dir)  # 等价 DELETE 的 rmtree 临界区先于 PUT 写完成
            yield

    monkeypatch.setattr(ws_router, "workbench_write_lock", racing_lock)

    response = _put(client, WID, _env())
    assert response.status_code == 404
    assert _error_code(response) == WORKSPACE_NOT_FOUND
    assert not ws_dir.exists()


def test_put_cannot_rebind_corrupt_managed_envelope(
    app: FastAPI, client: TestClient, user_root: Path
) -> None:
    """N2：corrupt 信封（JSON 可解析但 schema 坏）的 domain 只在 raw 里，

    锁外按请求 domain=personal 放行了通道闸，但锁内必须依据 raw.domain=legal
    与已挂载的 /api/legal/* 路由再次拒绝，防止通用通道把损坏的托管域信封跨域重绑。
    """
    _mount_domain_api(app, "legal")
    _write_raw(user_root / WID, json.dumps({"id": WID, "domain": "legal"}))

    response = _put(client, WID, _env(domain="personal"))
    assert response.status_code == 409
    assert _error_code(response) == ENVELOPE_DOMAIN_MANAGED


# ---------------------------------------------------------------------------
# GET 单条四态
# ---------------------------------------------------------------------------


def test_get_missing(client: TestClient) -> None:
    response = client.get(f"/api/workspaces/{WID}/workbench-meta")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "missing"
    assert body["envelope"] is None
    assert body["readOnly"] is False


def test_get_ok(client: TestClient, user_root: Path) -> None:
    _write_raw(user_root / WID, json.dumps(_env(), ensure_ascii=False))
    body = client.get(f"/api/workspaces/{WID}/workbench-meta").json()
    assert body["status"] == "ok"
    assert body["envelope"]["id"] == WID
    assert body["readOnly"] is False


def test_get_corrupt(client: TestClient, user_root: Path) -> None:
    _write_raw(user_root / WID, "{broken")
    body = client.get(f"/api/workspaces/{WID}/workbench-meta").json()
    assert body["status"] == "corrupt"
    assert body["errorCode"] == ENVELOPE_CORRUPT_JSON
    assert body["raw"] is None


def test_get_future_is_read_only_and_not_migrated(client: TestClient, user_root: Path) -> None:
    raw = _env(schemaVersion=ENVELOPE_SCHEMA_VERSION + 1)
    _write_raw(user_root / WID, json.dumps(raw, ensure_ascii=False))
    body = client.get(f"/api/workspaces/{WID}/workbench-meta").json()
    assert body["status"] == "future"
    assert body["readOnly"] is True
    assert body["envelope"] is None
    assert body["raw"]["schemaVersion"] == ENVELOPE_SCHEMA_VERSION + 1
    on_disk = json.loads((user_root / WID / WORKBENCH_META_FILENAME).read_text("utf-8"))
    assert on_disk == raw


def test_get_missing_workspace_dir(client: TestClient) -> None:
    response = client.get("/api/workspaces/article-ffffffff/workbench-meta")
    assert response.status_code == 404
    assert _error_code(response) == WORKSPACE_NOT_FOUND


# ---------------------------------------------------------------------------
# GET 列表
# ---------------------------------------------------------------------------


def _seed_list(user_root: Path) -> None:
    _write_raw(
        user_root / "article-11111111",
        json.dumps(
            _env(
                "article-11111111",
                name="旧文章",
                updatedAt="2026-01-01T00:00:00",
                data={"schemaVersion": 1, "templateId": "classic", "nested": {"a": 1}},
            ),
            ensure_ascii=False,
        ),
    )
    _write_raw(
        user_root / "article-22222222",
        json.dumps(
            _env(
                "article-22222222",
                name="新文章",
                updatedAt="2026-02-01T00:00:00",
                data={"schemaVersion": 1, "templateId": "modern"},
            ),
            ensure_ascii=False,
        ),
    )
    _write_raw(
        user_root / "case-33333333",
        json.dumps(
            _env(
                "case-33333333",
                domain="legal",
                name="案件",
                status="archived",
                updatedAt="2026-03-01T00:00:00",
            ),
            ensure_ascii=False,
        ),
    )
    _write_raw(
        user_root / "article-44444444",
        json.dumps(
            _env(
                "article-44444444",
                schemaVersion=ENVELOPE_SCHEMA_VERSION + 1,
                name="未来文章",
                updatedAt="2026-04-01T00:00:00",
            ),
            ensure_ascii=False,
        ),
    )
    _write_raw(user_root / "broken-55555555", "{")


def test_list_all_sorted_and_unified_schema(client: TestClient, user_root: Path) -> None:
    _seed_list(user_root)
    body = client.get("/api/workbench-meta").json()
    assert body["total"] == 5
    assert body["limit"] == 200
    assert body["offset"] == 0
    ids = [item["id"] for item in body["items"]]
    # updatedAt 降序；corrupt 无 updatedAt 排最后
    assert ids == [
        "article-44444444",
        "case-33333333",
        "article-22222222",
        "article-11111111",
        "broken-55555555",
    ]
    corrupt = body["items"][-1]
    assert corrupt["corrupt"] is True
    assert corrupt["domain"] is None
    assert corrupt["data"] is None
    assert corrupt["errorCode"] == ENVELOPE_CORRUPT_JSON
    future = body["items"][0]
    assert future["readOnly"] is True
    assert future["name"] == "未来文章"


def test_list_filters_domain_and_status(client: TestClient, user_root: Path) -> None:
    _seed_list(user_root)
    personal = client.get("/api/workbench-meta", params={"domain": "personal"}).json()
    assert [i["id"] for i in personal["items"]] == [
        "article-44444444",
        "article-22222222",
        "article-11111111",
    ]
    archived = client.get("/api/workbench-meta", params={"status": "archived"}).json()
    assert [i["id"] for i in archived["items"]] == ["case-33333333"]


def test_list_pagination(client: TestClient, user_root: Path) -> None:
    _seed_list(user_root)
    page = client.get("/api/workbench-meta", params={"limit": 2, "offset": 1}).json()
    assert page["total"] == 5
    assert page["limit"] == 2
    assert page["offset"] == 1
    assert [i["id"] for i in page["items"]] == ["case-33333333", "article-22222222"]


def test_list_include_data_projection(client: TestClient, user_root: Path) -> None:
    _seed_list(user_root)
    default = client.get("/api/workbench-meta", params={"domain": "personal"}).json()
    old = next(i for i in default["items"] if i["id"] == "article-11111111")
    assert old["data"] == {"schemaVersion": 1, "templateId": "classic"}

    full = client.get(
        "/api/workbench-meta", params={"domain": "personal", "includeData": "true"}
    ).json()
    old_full = next(i for i in full["items"] if i["id"] == "article-11111111")
    assert old_full["data"]["nested"] == {"a": 1}


# ---------------------------------------------------------------------------
# 补充：严格类型 / 继承 / 只读 / 鉴权 / 边界
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("version", ["2", 2.0, True])
def test_put_rejects_non_int_schema_version(client: TestClient, version: object) -> None:
    response = _put(client, WID, _env(schemaVersion=version))
    assert response.status_code == 400
    assert _error_code(response) == ENVELOPE_INVALID


def test_put_rejects_null_data_schema_version(client: TestClient) -> None:
    response = _put(client, WID, _env(data={"schemaVersion": None}))
    assert response.status_code == 400
    assert _error_code(response) == ENVELOPE_INVALID


def test_put_inherits_existing_created_at(client: TestClient, user_root: Path) -> None:
    _write_raw(
        user_root / WID,
        json.dumps(_env(createdAt="2025-05-05T05:05:05"), ensure_ascii=False),
    )
    response = _put(client, WID, _env(createdAt=""))
    assert response.status_code == 200
    assert response.json()["createdAt"] == "2025-05-05T05:05:05"


def test_put_allows_data_version_upgrade(client: TestClient, user_root: Path) -> None:
    _write_raw(user_root / WID, json.dumps(_env(data={"schemaVersion": 1}), ensure_ascii=False))
    response = _put(client, WID, _env(data={"schemaVersion": 2}))
    assert response.status_code == 200
    assert response.json()["data"]["schemaVersion"] == 2


def test_put_allows_archived_to_archived(client: TestClient, user_root: Path) -> None:
    _write_raw(user_root / WID, json.dumps(_env(status="archived"), ensure_ascii=False))
    response = _put(client, WID, _env(status="archived"))
    assert response.status_code == 200
    assert response.json()["status"] == "archived"


def test_get_ok_does_not_duplicate_raw(client: TestClient, user_root: Path) -> None:
    _write_raw(user_root / WID, json.dumps(_env(), ensure_ascii=False))
    body = client.get(f"/api/workspaces/{WID}/workbench-meta").json()
    assert body["raw"] is None


def test_get_future_returns_raw_not_envelope(client: TestClient, user_root: Path) -> None:
    raw = _env(schemaVersion=ENVELOPE_SCHEMA_VERSION + 1)
    _write_raw(user_root / WID, json.dumps(raw, ensure_ascii=False))
    body = client.get(f"/api/workspaces/{WID}/workbench-meta").json()
    # future 原始内容不满足当前信封模型：走 raw 字段，envelope 必须为 None（前后端契约对齐）。
    assert body["envelope"] is None
    assert body["raw"] == raw
    assert body["readOnly"] is True


def test_get_corrupt_invalid_utf8(client: TestClient, user_root: Path) -> None:
    (user_root / WID / WORKBENCH_META_FILENAME).write_bytes(b"\xff\xfe\x00")
    body = client.get(f"/api/workspaces/{WID}/workbench-meta").json()
    assert body["status"] == "corrupt"
    assert body["errorCode"] == ENVELOPE_CORRUPT_JSON


def test_get_requires_auth(app: FastAPI, user_root: Path) -> None:
    app.dependency_overrides.pop(get_current_user)
    client = TestClient(app, raise_server_exceptions=False)
    assert client.get(f"/api/workspaces/{WID}/workbench-meta").status_code == 401
    assert client.get("/api/workbench-meta").status_code == 401


@pytest.mark.parametrize("wid", ["sessions", "default", ".work", "bad id!"])
def test_get_rejects_reserved_or_invalid_workspace_id(client: TestClient, wid: str) -> None:
    response = client.get(f"/api/workspaces/{wid}/workbench-meta")
    assert response.status_code == 400
    assert _error_code(response) == WORKSPACE_ID_INVALID


def test_get_preserves_unknown_fields(client: TestClient, user_root: Path) -> None:
    _write_raw(
        user_root / WID,
        json.dumps(_env(**{"x-extra": {"keep": True}}), ensure_ascii=False),
    )
    body = client.get(f"/api/workspaces/{WID}/workbench-meta").json()
    assert body["envelope"]["x-extra"] == {"keep": True}


def test_list_status_filter_excludes_corrupt(client: TestClient, user_root: Path) -> None:
    _seed_list(user_root)
    body = client.get("/api/workbench-meta", params={"status": "active"}).json()
    assert all(not item["corrupt"] for item in body["items"])
    assert body["total"] == 3


def test_list_unified_schema_keys(client: TestClient, user_root: Path) -> None:
    _seed_list(user_root)
    body = client.get("/api/workbench-meta").json()
    expected = {
        "id",
        "domain",
        "name",
        "status",
        "createdAt",
        "updatedAt",
        "archivedAt",
        "data",
        "corrupt",
        "readOnly",
        "error",
        "errorCode",
    }
    for item in body["items"]:
        assert set(item) == expected


@pytest.mark.parametrize(
    "params",
    [{"limit": 0}, {"limit": 1001}, {"offset": -1}],
)
def test_list_rejects_out_of_range_pagination(client: TestClient, params: dict[str, int]) -> None:
    assert client.get("/api/workbench-meta", params=params).status_code == 422


def test_list_offset_beyond_total_returns_empty(client: TestClient, user_root: Path) -> None:
    _seed_list(user_root)
    body = client.get("/api/workbench-meta", params={"offset": 99}).json()
    assert body["items"] == []
    assert body["total"] == 5


def test_list_explicit_include_data_false_projects(client: TestClient, user_root: Path) -> None:
    _seed_list(user_root)
    body = client.get(
        "/api/workbench-meta", params={"domain": "personal", "includeData": "false"}
    ).json()
    old = next(i for i in body["items"] if i["id"] == "article-11111111")
    assert old["data"] == {"schemaVersion": 1, "templateId": "classic"}


def test_list_does_not_touch_workspaces_json_or_migrate_future(
    client: TestClient, user_root: Path
) -> None:
    _seed_list(user_root)
    meta_file = user_root / "workspaces.json"
    assert not meta_file.exists()
    future_path = user_root / "article-44444444" / WORKBENCH_META_FILENAME
    before = future_path.read_text(encoding="utf-8")
    assert client.get("/api/workbench-meta").status_code == 200
    assert not meta_file.exists()
    assert future_path.read_text(encoding="utf-8") == before


def test_domain_data_max_bytes_fallbacks(app: FastAPI, client: TestClient) -> None:
    """无 bundles / manifest 无字段 / 非 int / bool / ≤0 / get_manifest 抛异常 → 回落默认。"""
    payload = _env(data={"schemaVersion": 1, "blob": "x" * 200})
    assert _put(client, WID, payload).status_code == 200

    def _bundle(manifest: object) -> SimpleNamespace:
        return SimpleNamespace(get_manifest=lambda: manifest)

    def _boom() -> object:
        raise RuntimeError("boom")

    cases: list[object] = [
        [],
        [_bundle(SimpleNamespace(key="personal"))],
        [_bundle(SimpleNamespace(key="personal", workbench_data_max_bytes="64"))],
        [_bundle(SimpleNamespace(key="personal", workbench_data_max_bytes=True))],
        [_bundle(SimpleNamespace(key="personal", workbench_data_max_bytes=0))],
        [SimpleNamespace(get_manifest=_boom)],
        [SimpleNamespace()],
    ]
    for bundles in cases:
        app.state.domain_bundles = bundles
        assert _put(client, WID, payload).status_code == 200


def test_updated_sort_key_handles_timezone_and_invalid() -> None:
    assert ws_router._updated_sort_key("2026-01-01T00:00:00Z") == ws_router._updated_sort_key(
        "2026-01-01T08:00:00+08:00"
    )
    assert ws_router._updated_sort_key(None) == float("-inf")
    assert ws_router._updated_sort_key("") == float("-inf")
    assert ws_router._updated_sort_key("not-a-date") == float("-inf")
