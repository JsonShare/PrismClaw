"""GET /api/rich-preview：会话内取流的内容类型、安全边界与鉴权契约。

测试只装配 rich_preview_router 本身：全量 web_router 会经 chat helpers
引入 redis，而当前环境未安装该包。
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from prismclaw.app.auth.auth import get_current_user
from prismclaw.app.web.routers.rich_preview import rich_preview_router
from prismclaw.infra import workspace_paths

USER = "tester"
WORKSPACE_ID = "default"
SESSION_ID = "web:tester:default:s:abc123"
OTHER_SESSION_ID = "web:tester:default:s:other"


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[TestClient, Path, Path]:
    monkeypatch.setattr(
        workspace_paths,
        "resolve_workspace_dir",
        lambda uid, wid="default": tmp_path / f"web_{uid}" / wid,
    )
    ws = workspace_paths.resolve_workspace_dir(USER, WORKSPACE_ID)
    session = workspace_paths.ensure_session_layout(ws, SESSION_ID)
    (session / "outbox" / "report.md").write_text("# 报告\n正文", encoding="utf-8")
    (session / "outbox" / "page.html").write_text(
        "<h1 style='color:red'>ok</h1><script>alert(1)</script>", encoding="utf-8"
    )
    (session / "outbox" / "table.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    (session / "outbox" / "chart.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (session / "outbox" / "doc.pdf").write_bytes(b"%PDF-1.4\n")
    (session / "inbox" / "note.txt").write_text("inbox note", encoding="utf-8")

    (tmp_path / "outside.txt").write_text("secret-outside", encoding="utf-8")
    app = FastAPI()
    app.include_router(rich_preview_router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: USER
    return TestClient(app), ws, session


def _get(
    client: TestClient,
    path: str,
    *,
    thread_id: str = SESSION_ID,
    workspace_id: str = WORKSPACE_ID,
):
    return client.get(
        "/api/rich-preview",
        params={
            "path": path,
            "threadId": thread_id,
            "workspaceId": workspace_id,
        },
    )


def test_outbox_file_returns_200_with_content_type(env) -> None:
    client, _, _ = env
    r = _get(client, "outbox/report.md")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/markdown")
    assert r.headers["x-content-type-options"] == "nosniff"
    assert "报告" in r.text


def test_content_type_by_extension(env) -> None:
    client, _, _ = env
    assert _get(client, "outbox/chart.png").headers["content-type"].startswith("image/png")
    assert _get(client, "outbox/doc.pdf").headers["content-type"].startswith("application/pdf")
    assert _get(client, "outbox/table.csv").headers["content-type"].startswith("text/csv")


def test_html_gets_strict_csp_and_nosniff(env) -> None:
    client, _, _ = env
    r = _get(client, "outbox/page.html")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/html")
    assert r.headers["content-security-policy"] == (
        "default-src 'none'; style-src 'unsafe-inline'"
    )
    assert r.headers["x-content-type-options"] == "nosniff"


def test_inbox_file_is_allowed(env) -> None:
    client, _, _ = env
    r = _get(client, "inbox/note.txt")
    assert r.status_code == 200
    assert r.text == "inbox note"


def test_physical_session_prefix_with_semantic_id_is_normalized(env) -> None:
    client, _, _ = env
    r = _get(client, f"sessions/{SESSION_ID}/outbox/report.md")
    assert r.status_code == 200
    assert "报告" in r.text


@pytest.mark.parametrize(
    "path",
    [
        "../../outside.txt",
        "outbox/../../../outside.txt",
        "outbox/../../etc/passwd",
        "/etc/passwd",
        "https://evil.example/a.png",
        "file:///etc/passwd",
        "project/report.md",
        "sessions/web-tester-default-s-other/outbox/report.md",
        "outbox/nonexistent/../report.md",
    ],
)
def test_illegal_paths_return_403_without_leaking_host_path(env, path: str) -> None:
    client, _, _ = env
    r = _get(client, path)
    assert r.status_code == 403
    assert "secret-outside" not in r.text
    assert "/etc/passwd" not in r.text


def test_symlink_escape_returns_403(env, tmp_path: Path) -> None:
    client, _, session = env
    link = session / "outbox" / "link.md"
    link.symlink_to(tmp_path / "outside.txt")
    r = _get(client, "outbox/link.md")
    assert r.status_code == 403


def test_file_not_found_returns_404(env) -> None:
    client, _, _ = env
    r = _get(client, "outbox/missing.pdf")
    assert r.status_code == 404
    assert r.json()["detail"] == "File not found"


def test_cross_session_path_returns_403(env, tmp_path: Path) -> None:
    client, ws, _ = env
    other = workspace_paths.ensure_session_layout(ws, OTHER_SESSION_ID)
    (other / "outbox" / "secret.md").write_text("other-session", encoding="utf-8")
    # 文件真实存在，但当前 threadId 是 SESSION_ID：引用另一会话目录必须越界。
    other_dir = workspace_paths.session_dir_name(OTHER_SESSION_ID)
    r = _get(client, f"sessions/{other_dir}/outbox/secret.md")
    assert r.status_code == 403
    assert "other-session" not in r.text


def test_unauthorized_request_is_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        workspace_paths,
        "resolve_workspace_dir",
        lambda uid, wid="default": tmp_path / f"web_{uid}" / wid,
    )
    app = FastAPI()
    # 真实鉴权依赖：无 token 必须 401，且不应触碰会话文件解析。
    app.state.web_deps = SimpleNamespace(
        web_settings=SimpleNamespace(jwt_secret="test-secret")
    )
    app.include_router(rich_preview_router, prefix="/api")
    client = TestClient(app)
    r = client.get(
        "/api/rich-preview",
        params={"path": "outbox/report.md", "threadId": SESSION_ID},
    )
    assert r.status_code == 401
