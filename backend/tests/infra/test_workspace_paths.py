"""工作区目录布局（workspace_paths）的单一事实源回归测试。

覆盖两件事：
  * 对话任务（sessions/<会话目录>）的路径形态；
  * 裸路径是确定性解析：读落 `sessions/<会话目录>/outbox/`，写必须显式前缀。

另含 biz_domain 写禁令的回归（biz_domain 布局已废弃，禁令防残留目录被误写）。
"""

from __future__ import annotations

import pytest

from prismclaw.engine.toolkit.file.workspace import (
    WorkspaceResolver,
)
from prismclaw.infra.workspace_ids import InvalidWorkspaceIdError
from prismclaw.infra.workspace_paths import (
    iter_workspace_dirs,
    normalize_session_rel_path,
    resolve_session_dir,
    resolve_session_inbox_dir,
    resolve_workspace_dir,
    session_dir_name,
)
from prismclaw.schema.config.config import WorkspaceConfig
from prismclaw.schema.shared.exceptions import WorkspaceBoundaryError


@pytest.fixture
def ws_base(tmp_path, monkeypatch):
    """把 workspaces.default 指向临时目录，隔离真实 HOME。"""
    monkeypatch.setenv("PRISMCLAW_WORKSPACE_BASE", str(tmp_path))
    from prismclaw.infra.settings import load_settings

    settings = load_settings()
    monkeypatch.setattr(settings.workspaces, "default", str(tmp_path), raising=False)
    return tmp_path


def test_session_inbox_stay_under_sessions(ws_base):
    target = resolve_session_inbox_dir("alice", "default", "web:alice:default:s:sid1")
    assert target == (resolve_workspace_dir("alice") / "sessions" / "s-sid1" / "inbox")


@pytest.mark.parametrize(
    ("session_id", "expected"),
    [
        ("web:admin:default:s:0dd824f2a3aa00d7", "s-0dd824f2a3aa00d7"),
        ("web:admin:演示:s:5a9e83b7a533e539", "s-5a9e83b7a533e539"),
        ("openapi:admin:default:s:abc", "s-abc"),
        ("web:admin:default:s:parent#sub:abc", "s-parent-sub-abc"),
        ("web:admin:default:s:parent#sub:a#sub:b", "s-parent-sub-a-sub-b"),
        ("web:admin:s:with:colon", "s-with-colon"),
        ("parent#sub:child", "parent-sub-child"),
        ("s-abc123", "s-abc123"),
        ("s-abc123-sub-def", "s-abc123-sub-def"),
    ],
)
def test_session_dir_name_drops_user_workspace_prefix(session_id: str, expected: str) -> None:
    """路径已表达用户/工作区，目录名只保留会话自身标识；物理名幂等。"""
    assert session_dir_name(session_id) == expected


def test_session_dir_name_rejects_traversal() -> None:
    with pytest.raises(ValueError):
        session_dir_name("web:admin:default:s:../x")


def test_normalize_session_rel_path_maps_semantic_id_and_keeps_physical() -> None:
    assert (
        normalize_session_rel_path("sessions/web:admin:default:s:abc/outbox/a.md")
        == "sessions/s-abc/outbox/a.md"
    )
    assert normalize_session_rel_path("sessions/s-abc/outbox/a.md") == "sessions/s-abc/outbox/a.md"
    assert normalize_session_rel_path("project/a.md") == "project/a.md"


def test_resolve_session_dir_uses_compact_name(ws_base):
    path = resolve_session_dir("alice", "演示", "web:alice:演示:s:abc123")
    assert path == resolve_workspace_dir("alice", "演示") / "sessions" / "s-abc123"


@pytest.fixture
def resolver_and_ws(tmp_path):
    ws = tmp_path / "web_alice" / "default"
    (ws / "sessions" / "sid" / "outbox").mkdir(parents=True)
    (ws / "biz_domain" / "medical" / "inbox" / "r1").mkdir(parents=True)
    resolver = WorkspaceResolver(WorkspaceConfig(resolve_path=lambda _wid: ws))
    return resolver, ws


def test_inputs_prefix_is_no_longer_special(resolver_and_ws):
    """`inputs/` 前缀已移除；它现在只是普通裸路径，读落到 session outbox/。"""
    resolver, ws = resolver_and_ws
    session_root = ws / "sessions" / "sid"
    assert (
        resolver.resolve_within(ws, "inputs/a.txt", session_root=session_root)
        == (session_root / "outbox" / "inputs" / "a.txt").resolve()
    )


def test_project_prefix_write_into_biz_domain_is_blocked(resolver_and_ws):
    resolver, ws = resolver_and_ws
    with pytest.raises(WorkspaceBoundaryError, match="biz_domain/"):
        resolver.resolve_within(
            ws,
            "project/biz_domain/medical/inbox/r1/x.txt",
            session_root=ws / "sessions" / "sid",
            for_write=True,
        )


def test_project_prefix_read_of_biz_domain_is_allowed(resolver_and_ws):
    resolver, ws = resolver_and_ws
    resolved = resolver.resolve_within(ws, "project/biz_domain/medical/inbox/r1/x.txt")
    assert resolved == ws / "biz_domain" / "medical" / "inbox" / "r1" / "x.txt"


def test_outbox_prefix_still_maps_to_session_root(resolver_and_ws):
    resolver, ws = resolver_and_ws
    resolved = resolver.resolve_within(
        ws, "outbox/report.md", session_root=ws / "sessions" / "sid", for_write=True
    )
    assert resolved == ws / "sessions" / "sid" / "outbox" / "report.md"


# ---------------------------------------------------------------------------
# workspace_id 校验口径（与 workspace CRUD 同源）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "workspace_id",
    ["sessions", "SESSIONS", "biz_domain", ".work", "Default", "a" * 65, "bad id"],
)
def test_resolve_workspace_dir_rejects_invalid_ids(ws_base, workspace_id: str) -> None:
    """非 default 走 clean_workspace_id：保留名/大小写变体/尾随换行/超长/非法字符全拒。"""
    with pytest.raises(InvalidWorkspaceIdError):
        resolve_workspace_dir("alice", workspace_id)


def test_resolve_workspace_dir_accepts_default_and_custom(ws_base) -> None:
    assert resolve_workspace_dir("alice") == ws_base / "web_alice" / "default"
    assert resolve_workspace_dir("alice", "default") == ws_base / "web_alice" / "default"
    assert resolve_workspace_dir("alice", "article-1a2b3c4d") == (
        ws_base / "web_alice" / "article-1a2b3c4d"
    )


def test_session_dir_name_rejects_trailing_newline() -> None:
    """``_safe_segment`` 用 fullmatch：``$`` 可被尾随换行绕过，必须拒绝。"""
    with pytest.raises(ValueError):
        session_dir_name("abc\n")


def test_iter_workspace_dirs_skips_non_workspace_entries(tmp_path) -> None:
    root = tmp_path / "web_alice"
    # macOS 文件系统大小写不敏感：保留名大小写变体不能同时落盘，只取一个。
    for name in ("default", "Sessions", "biz_domain", ".work", ".hidden", "bad id"):
        (root / name).mkdir(parents=True)
    (root / "article-1a2b3c4d").mkdir()
    (root / "  padded  ").mkdir()
    (root / "plain.txt").write_text("x", encoding="utf-8")

    found = sorted(wid for wid, _p in iter_workspace_dirs(root))
    assert found == ["article-1a2b3c4d"]


def test_iter_workspace_dirs_missing_root_yields_nothing(tmp_path) -> None:
    assert list(iter_workspace_dirs(tmp_path / "nope")) == []
