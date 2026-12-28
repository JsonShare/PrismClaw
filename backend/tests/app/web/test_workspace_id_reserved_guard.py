"""files 路由 workspace_id 保留名/casefold 守卫（复验 MAJOR）回归。

锁定的不变量：

  1. files 各路由（write_text/delete/mkdir/move/upload_project）对保留名及其
     大小写变体（sessions/SESSIONS/Sessions/Biz_Domain/biz_domain/.work/点前缀）
     一律 400，且守卫收口在任何落盘之前——user_root 系统目录的哨兵文件一个
     字节没动、无新增项（此前 200 直写 ``user_root/sessions``、200 直删系统
     目录文件）；
  2. ``workspace_id=default`` 的 files 操作正常——default 是合法工作区，
     收口点守卫不拒 default（与 workspace CRUD 面拒 default 的口径差异是
     刻意语义，见 ``workspace_ids.clean_workspace_id`` docstring）；
  3. ``GET /workspaces/outbox?workspace_id=保留名`` → 400（复验 MINOR：不再
     静默回落 default 误扫默认工作区）；``default``/``all`` 正常，聚合模式
     仍不把系统目录当工作区扫入（枚举兼容语义不变）；
  4. chat 面（WS 消息不过 HTTP 收口点）：保留名守卫单源在
     ``workspace_ids.clean_workspace_id``——``_sanitize_workspace_id``/
     ``command_adapter`` 直调该函数，保留名及大小写变体（含 ``Default``）
     直接抛 ``InvalidWorkspaceIdError``，chat_runner 捕获后回用户可见错误，
     堵住 ``workspace_id=sessions`` 把 agent 工具工作区指进系统目录的缺口。
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import Response

from prismclaw.app.auth.auth import get_current_user
from prismclaw.app.web.chat._chat_helpers import _sanitize_workspace_id
from prismclaw.app.web.routers import workspace as ws_router
from prismclaw.app.web.routers.files import files_router
from prismclaw.app.web.routers.workspace import workspace_router
from prismclaw.infra import workspace_paths
from prismclaw.infra.workspace_ids import (
    InvalidWorkspaceIdError,
    clean_workspace_id,
)
from prismclaw.runtime.facade.toolkit import upload_pipeline

USER = "tester"

# 保留名 + 大小写变体 + 点前缀段（点前缀正则白名单已禁，收口点纵深防御再拒）
RESERVED_IDS = (
    "sessions",
    "SESSIONS",
    "Sessions",
    "Biz_Domain",
    "biz_domain",
    ".work",
    ".hidden",
)

_FILES_WRITE_ROUTES = ("write_text", "delete", "mkdir", "move", "upload_project")


@pytest.fixture()
def user_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(
        workspace_paths, "resolve_user_root", lambda uid, **_kw: tmp_path / f"web_{uid}"
    )
    monkeypatch.setattr(ws_router, "resolve_user_root", lambda uid: tmp_path / f"web_{uid}")
    root = tmp_path / f"web_{USER}"
    (root / "default").mkdir(parents=True)
    for d in ("sessions", "biz_domain", ".work"):
        (root / d).mkdir()
        (root / d / "keep.txt").write_text("x", encoding="utf-8")
    return root


@pytest.fixture()
def client() -> TestClient:
    app = FastAPI()
    app.include_router(files_router, prefix="/api")
    app.include_router(workspace_router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: USER
    # 与 app/state/web_state.py 装配的 upload_fns 同构（只带上传链路用到的键）
    app.state.web_deps = SimpleNamespace(
        upload_fns={
            "LocalSink": upload_pipeline.LocalSink,
            "upload_files": upload_pipeline.upload_files,
        }
    )
    return TestClient(app, raise_server_exceptions=False)


def _snapshot(user_root: Path) -> dict[str, object]:
    """user_root 全量快照：顶层条目 + 系统目录内容（含文件内容指纹）。"""
    snap: dict[str, object] = {"_top": sorted(p.name for p in user_root.iterdir())}
    for d in ("sessions", "biz_domain", ".work"):
        snap[d] = sorted(
            f"{p.name}:{p.read_text(encoding='utf-8')}" for p in (user_root / d).iterdir()
        )
    return snap


def _call_files_write_route(client: TestClient, route: str, wid: str) -> Response:
    params = {"workspace_id": wid}
    if route == "write_text":
        return client.post(
            "/api/files/write_text", params=params, json={"path": "pwn.txt", "content": "pwn"}
        )
    if route == "delete":
        return client.post(
            "/api/files/delete", params=params, json={"path": "keep.txt", "recursive": True}
        )
    if route == "mkdir":
        return client.post("/api/files/mkdir", params=params, json={"path": "pwn_dir"})
    if route == "move":
        return client.post(
            "/api/files/move", params=params, json={"src": "keep.txt", "dst": "pwn.txt"}
        )
    if route == "upload_project":
        return client.post(
            "/api/files/upload_project",
            params=params,
            files=[("files", ("pwn.txt", b"pwn", "application/octet-stream"))],
        )
    raise AssertionError(f"unknown route: {route}")


# ── 1. files 写路由 × 保留名/大小写变体 → 400 且系统目录未动 ─────────────


@pytest.mark.parametrize("route", _FILES_WRITE_ROUTES)
@pytest.mark.parametrize("wid", RESERVED_IDS)
def test_files_write_routes_reject_reserved_workspace_ids(
    client: TestClient,
    user_root: Path,
    route: str,
    wid: str,
) -> None:
    before = _snapshot(user_root)

    resp = _call_files_write_route(client, route, wid)

    assert resp.status_code == 400
    # 守卫收口在任何落盘之前：哨兵一个字节没动、顶层无新增项
    assert _snapshot(user_root) == before


# ── 2. default（及自定义 id）files 操作正常 ────────────────────────────


def test_files_default_workspace_still_writable(client: TestClient, user_root: Path) -> None:
    """default 是合法工作区：收口点守卫不拒 default（口径差异刻意）。"""
    resp = client.post(
        "/api/files/write_text",
        params={"workspace_id": "default"},
        json={"path": "ok.txt", "content": "hi"},
    )
    assert resp.status_code == 200
    assert (user_root / "default" / "ok.txt").read_text(encoding="utf-8") == "hi"

    assert (
        client.post(
            "/api/files/mkdir", params={"workspace_id": "default"}, json={"path": "sub"}
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/files/delete", params={"workspace_id": "default"}, json={"path": "ok.txt"}
        ).status_code
        == 200
    )
    assert not (user_root / "default" / "ok.txt").exists()


def test_files_custom_workspace_still_writable(client: TestClient, user_root: Path) -> None:
    resp = client.post(
        "/api/files/write_text",
        params={"workspace_id": "proj"},
        json={"path": "a.txt", "content": "x"},
    )
    assert resp.status_code == 200
    assert (user_root / "proj" / "a.txt").read_text(encoding="utf-8") == "x"


# ── 3. outbox 单目标保留名 → 400（MINOR：不再回落 default）─────────────


@pytest.mark.parametrize("wid", RESERVED_IDS)
def test_outbox_reserved_workspace_id_rejected(client: TestClient, wid: str) -> None:
    resp = client.get("/api/workspaces/outbox", params={"workspace_id": wid})
    assert resp.status_code == 400


def test_outbox_default_and_all_still_work(client: TestClient, user_root: Path) -> None:
    assert (
        client.get("/api/workspaces/outbox", params={"workspace_id": "default"}).status_code == 200
    )
    assert client.get("/api/workspaces/outbox", params={"workspace_id": "all"}).status_code == 200

    # 聚合模式（兼容语义 a）：系统目录不当工作区扫入
    (user_root / "sessions" / "s1" / "outbox").mkdir(parents=True)
    (user_root / "sessions" / "s1" / "outbox" / "sys.txt").write_text("s", encoding="utf-8")
    body = client.get("/api/workspaces/outbox", params={"workspace_id": "all"}).json()
    assert body["items"] == []


# ── 4. chat 面：守卫单源在 clean_workspace_id（WS 面不过 HTTP 收口点）─────

# 保留名 + 大小写变体 + 点前缀 + default 大小写变体（统一拒绝，不归一映射）
_CHAT_RESERVED_IDS = (
    "sessions",
    "SESSIONS",
    "Sessions",
    "Biz_Domain",
    "biz_domain",
    ".work",
    ".hidden",
    "Default",
    "DEFAULT",
)


@pytest.mark.parametrize("wid", _CHAT_RESERVED_IDS)
def test_clean_workspace_id_rejects_reserved_ids(wid: str) -> None:
    """chat 面直调 ``clean_workspace_id``：保留名及大小写变体直接抛异常。

    ``_sanitize_workspace_id``（chat_runner）与 ``command_adapter`` 都直调
    本函数而不经过 HTTP 收口点——守卫必须下沉到函数级才闭环 WS 面缺口。
    """
    with pytest.raises(InvalidWorkspaceIdError):
        clean_workspace_id(wid)


def test_clean_workspace_id_default_and_custom_ids_pass() -> None:
    """精确小写 ``default`` 继续放行；普通 id 原样返回（不被 casefold）。"""
    assert clean_workspace_id("default") == "default"
    assert clean_workspace_id(None) == "default"
    assert clean_workspace_id("") == "default"
    assert clean_workspace_id("  ") == "default"
    assert clean_workspace_id("MyWs") == "MyWs"


@pytest.mark.parametrize("wid", ("sessions", "Sessions", "Biz_Domain", "Default"))
def test_sanitize_workspace_id_propagates_reserved_ids(wid: str) -> None:
    """``_sanitize_workspace_id`` 兜底行为锁定：**直接传播**、不吞不回落。

    chat_runner 两处调用（chat_runner.py）均捕获 ``InvalidWorkspaceIdError``
    回用户可见 ``SERVER_ERROR`` 后 return——用户看到报错而非崩溃，也不会
    静默回落到别的工作区（回落目标不会是系统目录）。
    """
    with pytest.raises(InvalidWorkspaceIdError):
        _sanitize_workspace_id(wid)


def test_sanitize_workspace_id_passes_default_and_custom() -> None:
    assert _sanitize_workspace_id(None) == "default"
    assert _sanitize_workspace_id("default") == "default"
    assert _sanitize_workspace_id("MyWs") == "MyWs"
