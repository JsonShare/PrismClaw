"""G4：`POST /api/files/upload_project` 的落点契约与绕过回归。

判定基准 = normalize + resolve 后的**最终落点**（安全审查 BLOCKER）：
`path` 的词法首段检查可被 `docs/..`、symlink 等绕过，必须在 resolve 后对
相对工作区根的首段重新判定；文件名同理，且取 `split_rel_path` **输出**的
parts/basename 而非原始名。

锁定的行为选择（与实现一致）：
  * `path` 参数非法、文件名落点命中黑名单、落点为工作区根
    `workbench-data.json` → 整请求 400（调用方给的路径非法，预校验后
    不留半批文件）；
  * 扩展名黑名单（`evil.exe.` 等）→ 沿用 `upload_files` 的 per-file skip
    语义，响应 200 + `skipped=[{code: "blocked_type"}]`。

G5 文件 API 层删改禁令（delete/move/write_text/mkdir）与上传留缝补强的
测试同用本文件的 TestClient 基建，见下方分节。
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from httpx import Response

from prismclaw.app.auth.auth import get_current_user
from prismclaw.app.web.routers.files import (
    _assert_upload_dest_allowed,
    _resolve_upload_dest_root,
    _upload_file_dest,
    files_router,
)
from prismclaw.infra import workspace_paths
from prismclaw.runtime.facade.toolkit import upload_pipeline

USER = "tester"


@pytest.fixture()
def ws_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """默认工作区目录；resolve_user_root 打到 tmp_path（不读 settings、不建目录）。"""
    monkeypatch.setattr(
        workspace_paths, "resolve_user_root", lambda uid, **_kw: tmp_path / f"web_{uid}"
    )
    root = tmp_path / f"web_{USER}" / "default"
    root.mkdir(parents=True)
    return root


@pytest.fixture()
def client() -> TestClient:
    app = FastAPI()
    app.include_router(files_router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: USER
    # 与 app/state/web_state.py 装配的 upload_fns 同构（只带上传链路用到的键）
    app.state.web_deps = SimpleNamespace(
        upload_fns={
            "LocalSink": upload_pipeline.LocalSink,
            "upload_files": upload_pipeline.upload_files,
        }
    )
    return TestClient(app, raise_server_exceptions=False)


def _upload(
    client: TestClient,
    files: list[tuple[str, bytes]],
    *,
    workspace_id: str = "default",
    path: str = "",
) -> Response:
    return client.post(
        "/api/files/upload_project",
        params={"workspace_id": workspace_id, "path": path},
        files=[("files", (name, content, "application/octet-stream")) for name, content in files],
    )


# ── 正用例：落点与响应口径 ─────────────────────────────────────────────


def test_upload_to_docs_lands_under_docs_without_sessions_dir(
    client: TestClient, ws_root: Path
) -> None:
    resp = _upload(client, [("a.pdf", b"%PDF")], path="docs")
    assert resp.status_code == 200
    body = resp.json()
    assert body["files"][0]["path"] == "docs/a.pdf"
    assert body["files"][0]["original_name"] == "a.pdf"
    assert body["session_id"] is None  # 本端点永不建会话
    assert (ws_root / "docs" / "a.pdf").read_bytes() == b"%PDF"
    assert not (ws_root / "sessions").exists()


def test_subdirectory_levels_preserved(client: TestClient, ws_root: Path) -> None:
    resp = _upload(client, [("子目录/文件.txt", b"hi")], path="docs")
    assert resp.status_code == 200
    assert resp.json()["files"][0]["path"] == "docs/子目录/文件.txt"
    assert (ws_root / "docs" / "子目录" / "文件.txt").read_bytes() == b"hi"


def test_empty_path_lands_at_workspace_root(client: TestClient, ws_root: Path) -> None:
    resp = _upload(client, [("notes.txt", b"n")], path="")
    assert resp.status_code == 200
    assert resp.json()["files"][0]["path"] == "notes.txt"
    assert (ws_root / "notes.txt").read_bytes() == b"n"


def test_duplicate_names_not_overwritten(client: TestClient, ws_root: Path) -> None:
    resp = _upload(client, [("same.txt", b"first"), ("same.txt", b"second")], path="docs")
    assert resp.status_code == 200
    assert sorted(f["path"] for f in resp.json()["files"]) == [
        "docs/same (1).txt",
        "docs/same.txt",
    ]
    assert sorted(p.read_bytes() for p in (ws_root / "docs").iterdir()) == [b"first", b"second"]


# ── 落点黑名单（path 参数） ────────────────────────────────────────────


@pytest.mark.parametrize(
    "path",
    ["sessions", ".work", ".refs", "documents", "biz_domain", ".anything", "Sessions"],
)
def test_forbidden_dest_root_rejected(client: TestClient, ws_root: Path, path: str) -> None:
    resp = _upload(client, [("a.txt", b"x")], path=path)
    assert resp.status_code == 400
    assert not any(ws_root.iterdir())


@pytest.mark.parametrize("path", ["docs/..", "docs/../sessions", "a/../sessions"])
def test_traversal_path_rejected_not_folded(client: TestClient, ws_root: Path, path: str) -> None:
    """绕过回归（锁 BLOCKER）：`..` 折叠后可达系统目录/根，必须 400 不折叠放行。"""
    resp = _upload(client, [("a.txt", b"x")], path=path)
    assert resp.status_code == 400
    assert not (ws_root / "a.txt").exists()
    assert not (ws_root / "sessions").exists()


# ── 绕过回归（文件名，path=""） ────────────────────────────────────────


@pytest.mark.parametrize(
    "filename",
    ["../sessions/x", "./sessions/x", "sessions\\x", "Sessions/x", "sessions/x"],
)
def test_filename_bypass_rejected(client: TestClient, ws_root: Path, filename: str) -> None:
    """绕过回归（锁 BLOCKER）：清洗后首段命中黑名单的文件名 → 整请求 400。"""
    resp = _upload(client, [(filename, b"x")], path="")
    assert resp.status_code == 400
    assert not (ws_root / "sessions").exists()
    assert not any(ws_root.iterdir())


def test_filename_sessions_subdir_under_docs_allowed(
    client: TestClient, ws_root: Path
) -> None:
    """正用例：`path=docs` + 文件名 `sessions/x` → 落 `docs/sessions/x`（非系统目录）。"""
    resp = _upload(client, [("sessions/x.txt", b"x")], path="docs")
    assert resp.status_code == 200
    assert resp.json()["files"][0]["path"] == "docs/sessions/x.txt"
    assert (ws_root / "docs" / "sessions" / "x.txt").exists()


def test_blocked_ext_with_trailing_dot_skipped(client: TestClient, ws_root: Path) -> None:
    """`evil.exe.` 清洗后才是落盘名 `evil.exe`——按清洗后扩展名拒绝（per-file skip）。"""
    resp = _upload(client, [("evil.exe.", b"MZ")], path="docs")
    assert resp.status_code == 200
    body = resp.json()
    assert body["files"] == []
    assert body["skipped"] == [{"name": "evil.exe.", "code": "blocked_type"}]
    assert not (ws_root / "docs" / "evil.exe").exists()
    assert not (ws_root / "docs" / "evil.exe.").exists()


# ── G5 上传侧：工作台元数据保护 ────────────────────────────────────────


def test_workbench_meta_at_root_rejected(client: TestClient, ws_root: Path) -> None:
    resp = _upload(client, [("workbench-data.json", b"{}")], path="")
    assert resp.status_code == 400
    assert not (ws_root / "workbench-data.json").exists()


def test_workbench_meta_as_path_param_rejected(client: TestClient, ws_root: Path) -> None:
    resp = _upload(client, [("a.txt", b"x")], path="workbench-data.json")
    assert resp.status_code == 400


def test_workbench_meta_in_subdir_allowed(client: TestClient, ws_root: Path) -> None:
    """子目录同名文件是普通用户文件，不拦（G5 只保护工作区根那一份）。"""
    resp = _upload(client, [("workbench-data.json", b"{}")], path="docs")
    assert resp.status_code == 200
    assert (ws_root / "docs" / "workbench-data.json").exists()


def test_workbench_meta_shadow_dir_path_rejected(client: TestClient, ws_root: Path) -> None:
    """留缝补强：`path=workbench-data.json/sub` 会在根建同名目录坑死元数据文件 → 400。"""
    resp = _upload(client, [("a.txt", b"x")], path="workbench-data.json/sub")
    assert resp.status_code == 400
    assert not any(ws_root.iterdir())


def test_workbench_meta_shadow_dir_filename_rejected(client: TestClient, ws_root: Path) -> None:
    """留缝补强：文件名 `workbench-data.json/x` 同样在根建同名目录 → 400。"""
    resp = _upload(client, [("workbench-data.json/x.txt", b"x")], path="")
    assert resp.status_code == 400
    assert not (ws_root / "workbench-data.json").exists()


def test_upload_dest_conflict_with_existing_file_returns_400(
    client: TestClient, ws_root: Path
) -> None:
    """中间路径成分是已存在文件：mkdir 冲突 → 400（此前未捕获 OSError → 500）。"""
    (ws_root / "doc2").write_text("i am a file", encoding="utf-8")
    resp = _upload(client, [("a.txt", b"x")], path="doc2/sub")
    assert resp.status_code == 400
    assert (ws_root / "doc2").is_file()  # 原文件不受影响


# ── G5 文件 API 层：根级元数据删改禁令（delete/move/write_text/mkdir） ──


def test_delete_root_workbench_meta_rejected(client: TestClient, ws_root: Path) -> None:
    meta = ws_root / "workbench-data.json"
    meta.write_text("{}", encoding="utf-8")
    resp = client.post("/api/files/delete", json={"path": "workbench-data.json"})
    assert resp.status_code == 400
    assert resp.json()["detail"] == "workbench-data.json is system metadata"
    assert meta.exists()


def test_delete_subdir_workbench_meta_allowed(client: TestClient, ws_root: Path) -> None:
    """子目录同名文件是普通用户文件，删改不拦。"""
    target = ws_root / "docs" / "workbench-data.json"
    target.parent.mkdir()
    target.write_text("{}", encoding="utf-8")
    resp = client.post("/api/files/delete", json={"path": "docs/workbench-data.json"})
    assert resp.status_code == 200
    assert not target.exists()


def test_write_text_root_workbench_meta_rejected(client: TestClient, ws_root: Path) -> None:
    meta = ws_root / "workbench-data.json"
    meta.write_text('{"keep": 1}', encoding="utf-8")
    resp = client.post(
        "/api/files/write_text", json={"path": "workbench-data.json", "content": "x"}
    )
    assert resp.status_code == 400
    assert meta.read_text(encoding="utf-8") == '{"keep": 1}'


def test_write_text_subdir_workbench_meta_allowed(client: TestClient, ws_root: Path) -> None:
    resp = client.post(
        "/api/files/write_text", json={"path": "docs/workbench-data.json", "content": "x"}
    )
    assert resp.status_code == 200
    assert (ws_root / "docs" / "workbench-data.json").read_text(encoding="utf-8") == "x"


def test_write_text_traversal_to_root_workbench_meta_rejected(
    client: TestClient, ws_root: Path
) -> None:
    """`docs/../workbench-data.json` 词法首段是 docs，折叠后恰为根级元数据 → 按折叠后拦截。"""
    resp = client.post(
        "/api/files/write_text", json={"path": "docs/../workbench-data.json", "content": "x"}
    )
    assert resp.status_code == 400
    assert not (ws_root / "workbench-data.json").exists()


def test_move_src_root_workbench_meta_rejected(client: TestClient, ws_root: Path) -> None:
    meta = ws_root / "workbench-data.json"
    meta.write_text("{}", encoding="utf-8")
    resp = client.post(
        "/api/files/move", json={"src": "workbench-data.json", "dst": "docs/renamed.json"}
    )
    assert resp.status_code == 400
    assert meta.exists()


def test_move_dst_root_workbench_meta_rejected(client: TestClient, ws_root: Path) -> None:
    src = ws_root / "note.txt"
    src.write_text("n", encoding="utf-8")
    resp = client.post("/api/files/move", json={"src": "note.txt", "dst": "workbench-data.json"})
    assert resp.status_code == 400
    assert src.exists()
    assert not (ws_root / "workbench-data.json").exists()


def test_move_subdir_workbench_meta_allowed(client: TestClient, ws_root: Path) -> None:
    src = ws_root / "docs" / "workbench-data.json"
    src.parent.mkdir()
    src.write_text("{}", encoding="utf-8")
    resp = client.post(
        "/api/files/move", json={"src": "docs/workbench-data.json", "dst": "docs/renamed.json"}
    )
    assert resp.status_code == 200
    assert (ws_root / "docs" / "renamed.json").exists()


def test_write_text_shadow_dir_under_root_workbench_meta_rejected(
    client: TestClient, ws_root: Path
) -> None:
    """`workbench-data.json/<sub>` 写入会在根建同名目录坑死元数据文件 → 一并拦。"""
    resp = client.post(
        "/api/files/write_text", json={"path": "workbench-data.json/sub/x.txt", "content": "x"}
    )
    assert resp.status_code == 400
    assert not (ws_root / "workbench-data.json").exists()


def test_mkdir_root_workbench_meta_rejected(client: TestClient, ws_root: Path) -> None:
    """mkdir 同名目录会把元数据文件坑成不可写 → 同禁令。"""
    resp = client.post("/api/files/mkdir", json={"path": "workbench-data.json"})
    assert resp.status_code == 400
    assert not (ws_root / "workbench-data.json").exists()


# ── 词法穿越（_resolve_within_root 对不存在候选的折叠校验，G 终审）─────


def test_write_text_dotdot_escape_rejected(client: TestClient, ws_root: Path) -> None:
    """`../escape.txt` 越出工作区根 → 400：不存在候选也必须折叠后校验，
    未折叠词法路径直接 relative_to 是纯前缀比较，会放行越界写。"""
    resp = client.post("/api/files/write_text", json={"path": "../escape.txt", "content": "x"})
    assert resp.status_code == 400
    assert not (ws_root.parent / "escape.txt").exists()


def test_write_text_internal_dotdot_folded_allowed(client: TestClient, ws_root: Path) -> None:
    """`docs/../x.txt` 折叠到工作区根内 → 允许（折叠语义，不是拒绝一切 `..`）。"""
    resp = client.post("/api/files/write_text", json={"path": "docs/../x.txt", "content": "x"})
    assert resp.status_code == 200
    assert (ws_root / "x.txt").read_text(encoding="utf-8") == "x"


def test_write_text_symlinked_dir_new_file_escape_rejected(
    client: TestClient, ws_root: Path
) -> None:
    """`link/new.txt`（link 指向根外）借新建文件越界写 → 400（symlink 双保险）。"""
    outside = ws_root.parent / "outside_dir"
    outside.mkdir()
    (ws_root / "link").symlink_to(outside)
    resp = client.post("/api/files/write_text", json={"path": "link/new.txt", "content": "x"})
    assert resp.status_code == 400
    assert not (outside / "new.txt").exists()


# ── 工作区存在性 ──────────────────────────────────────────────────────


def test_missing_workspace_404_and_not_created(client: TestClient, ws_root: Path) -> None:
    resp = _upload(client, [("a.txt", b"x")], workspace_id="nope")
    assert resp.status_code == 404
    assert not (ws_root.parent / "nope").exists()  # 不建目录


# ── 纯函数层（绕过用例不依赖 multipart 编码） ───────────────────────────


def test_pure_dotdot_rejected_even_when_folded_target_is_legal(ws_root: Path) -> None:
    """`docs/..` 折叠后是工作区根（合法落点），仍必须 400：不接受折叠放行。"""
    with pytest.raises(HTTPException) as exc:
        _resolve_upload_dest_root(ws_root.resolve(), "docs/..")
    assert exc.value.status_code == 400


def test_pure_filename_backslash_bypass_rejected(ws_root: Path) -> None:
    with pytest.raises(HTTPException) as exc:
        _upload_file_dest(ws_root, ws_root.resolve(), "sessions\\x")
    assert exc.value.status_code == 400


def test_pure_symlink_drift_into_sessions_rejected(ws_root: Path) -> None:
    """词法首段 `link` 合法，但 symlink 解析后落点漂到 sessions——resolve 双保险拦下。"""
    (ws_root / "sessions").mkdir()
    (ws_root / "link").symlink_to(ws_root / "sessions")
    with pytest.raises(HTTPException) as exc:
        _resolve_upload_dest_root(ws_root.resolve(), "link")
    assert exc.value.status_code == 400


def test_pure_symlinked_file_name_drift_rejected(ws_root: Path) -> None:
    """文件名经 symlink 漂到系统目录同样按最终落点判定。"""
    (ws_root / "sessions").mkdir()
    (ws_root / "docs").mkdir()
    (ws_root / "docs" / "hop").symlink_to(ws_root / "sessions")
    with pytest.raises(HTTPException) as exc:
        _upload_file_dest(ws_root / "docs", ws_root.resolve(), "hop/x")
    assert exc.value.status_code == 400


def test_pure_workbench_meta_single_segment_rejected(ws_root: Path) -> None:
    with pytest.raises(HTTPException) as exc:
        _upload_file_dest(ws_root, ws_root.resolve(), "workbench-data.json")
    assert exc.value.status_code == 400


def test_pure_workbench_meta_subdir_allowed(ws_root: Path) -> None:
    dest = _upload_file_dest(ws_root / "docs", ws_root.resolve(), "workbench-data.json")
    assert dest == ws_root / "docs" / "workbench-data.json"


def test_pure_nested_workbench_meta_name_allowed(ws_root: Path) -> None:
    """多段落点里的同名文件不受 G5 保护（只有工作区根单段那一份受保护）。"""
    _assert_upload_dest_allowed(ws_root.resolve(), ws_root / "docs" / "workbench-data.json")
