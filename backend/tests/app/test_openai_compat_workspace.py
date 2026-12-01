"""OpenAI 兼容端点的 workspace / session_key 解析。

锁定的不变量：

  1. ``session_key`` 用 ``openapi:`` 前缀，绝不复用 ``web:`` —— 否则十余处
     ``startswith(f"web:{user_id}:")`` 的归属校验会把 API 调用方当 Web 用户放行，
     第三方即可通过 API 读写 Web 会话。
  2. 内存桶按 ``session_key`` 划分，前缀不同即实现渠道级记忆隔离。
  3. ``workspace_id`` 来自请求体（不可信），必须校验目录存在；否则会为不存在的
     路径构造 workspace_tag，bwrap 在 bind/chdir 阶段报出与"工作区不存在"
     无关的错误，极难排查。
  4. 缺省 / 空串 / 纯空白一律回落 ``default``，保持改动前行为，现有客户端零影响。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import HTTPException

from prismclaw.app.web.routers.openai_compat import _resolve_workspace_id
from prismclaw.schema.session.ids import build_openapi_session_key, build_web_session_key

# ── session_key 前缀隔离 ─────────────────────────────────────────────


def test_openapi_key_uses_dedicated_prefix() -> None:
    key = build_openapi_session_key("admin", "default")
    assert key == "openapi:admin:default"
    assert not key.startswith("web:"), "复用 web: 前缀会绕过十余处归属校验"


def test_openapi_key_differs_from_web_key() -> None:
    assert build_openapi_session_key("admin", "ws1") != build_web_session_key("admin", "ws1")


@pytest.mark.parametrize("raw", [None, "", "   "])
def test_openapi_key_defaults_workspace(raw: str | None) -> None:
    assert build_openapi_session_key("admin", raw) == "openapi:admin:default"


def test_openapi_key_distinguishes_workspaces() -> None:
    assert build_openapi_session_key("admin", "a") != build_openapi_session_key("admin", "b")


def test_openapi_key_distinguishes_users() -> None:
    assert build_openapi_session_key("u1", "default") != build_openapi_session_key("u2", "default")


# ── workspace_id 校验 ───────────────────────────────────────────────


@pytest.fixture()
def user_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "web_admin"
    root.mkdir(parents=True)
    monkeypatch.setattr(
        "prismclaw.app.web.routers.openai_compat.resolve_workspace_dir",
        lambda uid, wid: tmp_path / f"web_{uid}" / wid,
    )
    return root


@pytest.mark.parametrize("raw", [None, "", "   "])
def test_resolve_defaults_when_absent(user_root: Path, raw: str | None) -> None:
    assert _resolve_workspace_id("admin", raw) == "default"


def test_resolve_accepts_existing_workspace(user_root: Path) -> None:
    (user_root / "strict-test").mkdir()
    assert _resolve_workspace_id("admin", "strict-test") == "strict-test"


def test_resolve_rejects_missing_workspace(user_root: Path) -> None:
    with pytest.raises(HTTPException) as exc:
        _resolve_workspace_id("admin", "does-not-exist")
    assert exc.value.status_code == 404


def test_resolve_rejects_path_traversal(user_root: Path) -> None:
    """路径穿越必须在本地就被拒成 4xx。

    回归点：``resolve_user_root`` 只对 ``user_id`` 调 ``_safe_segment``，
    **不校验 workspace 段**。曾漏掉本地校验，``../../etc`` 一路穿到
    ``create_new_session`` 才由 session_id 校验抛 ``ValueError``，最终表现为
    500 Internal Server Error + 整段 traceback（已在容器内复现）。
    现在统一由 ``clean_workspace_id`` 白名单拦截。
    """
    with pytest.raises(HTTPException) as exc:
        _resolve_workspace_id("admin", "../../etc")
    assert exc.value.status_code == 400


@pytest.mark.parametrize("bad", ["a/b", "a b", ".", "..", "a\\b", "x" * 200])
def test_resolve_rejects_unsafe_characters(user_root: Path, bad: str) -> None:
    """非法字符与超长 id 由共享白名单 ``clean_workspace_id`` 拒绝。"""
    with pytest.raises(HTTPException) as exc:
        _resolve_workspace_id("admin", bad)
    assert exc.value.status_code == 400


def test_resolve_does_not_treat_file_as_workspace(user_root: Path) -> None:
    (user_root / "notadir").write_text("x", encoding="utf-8")
    with pytest.raises(HTTPException) as exc:
        _resolve_workspace_id("admin", "notadir")
    assert exc.value.status_code == 404
