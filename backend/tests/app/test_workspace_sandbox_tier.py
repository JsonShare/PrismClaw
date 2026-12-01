"""工作区档位 → RunRequest → ToolContext 的整条链路。

锁定的不变量：

  1. ``workspaces.json`` 里配置的 ``sandbox_tier`` 能被
     :func:`resolve_workspace_sandbox_tier` 读回；
  2. 缺失 / 非法值一律回落 STANDARD（fail-open 到常规档位，不锁死会话）；
  3. ``_resolve_request_sandbox_tier`` 兼容 SandboxTier 与字符串，非法值不抛错；
  4. 这条链路是 STRICT 生效的唯一入口——任何一环断开，restricted 工作区的
     断网承诺都会静默失效。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from prismclaw.app.web.routers import workspace as ws_router
from prismclaw.engine.execution.loop.preparer import _resolve_request_sandbox_tier
from prismclaw.schema.agent.types import RunRequest
from prismclaw.schema.content.workspace import SandboxTier


@pytest.fixture()
def user_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PRISMCLAW_ROOT", str(tmp_path))
    monkeypatch.setattr(ws_router, "resolve_user_root", lambda uid: tmp_path / f"web_{uid}")
    return home


def _write_meta(user_id: str, payload: dict[str, dict[str, str]]) -> None:
    root = Path(ws_router.resolve_user_root(user_id))
    root.mkdir(parents=True, exist_ok=True)
    (root / "workspaces.json").write_text(
        json.dumps({"workspaces": payload}), encoding="utf-8"
    )


# ── 解析层 ────────────────────────────────────────────────────────────


def test_resolve_reads_configured_tier(user_home: Path) -> None:
    _write_meta("alice", {"medical": {"name": "医疗", "sandbox_tier": "strict"}})
    assert ws_router.resolve_workspace_sandbox_tier("alice", "medical") is SandboxTier.STRICT


def test_resolve_defaults_to_standard_when_missing(user_home: Path) -> None:
    _write_meta("alice", {"plain": {"name": "普通"}})
    assert ws_router.resolve_workspace_sandbox_tier("alice", "plain") is SandboxTier.STANDARD


def test_resolve_defaults_when_workspace_unknown(user_home: Path) -> None:
    _write_meta("alice", {})
    assert ws_router.resolve_workspace_sandbox_tier("alice", "nope") is SandboxTier.STANDARD


def test_resolve_ignores_invalid_tier_value(user_home: Path) -> None:
    """坏数据不能让整个工作区不可用。"""
    _write_meta("alice", {"bad": {"name": "坏", "sandbox_tier": "military-grade"}})
    assert ws_router.resolve_workspace_sandbox_tier("alice", "bad") is SandboxTier.STANDARD


def test_load_meta_drops_invalid_tier_but_keeps_name(user_home: Path) -> None:
    _write_meta("alice", {"bad": {"name": "保留", "sandbox_tier": "nope"}})
    meta = ws_router._load_workspace_meta(Path(ws_router.resolve_user_root("alice")))
    assert meta["bad"]["name"] == "保留"
    assert "sandbox_tier" not in meta["bad"]


def test_resolve_returns_tight(user_home: Path) -> None:
    _write_meta("alice", {"mid": {"name": "中", "sandbox_tier": "tight"}})
    assert ws_router.resolve_workspace_sandbox_tier("alice", "mid") is SandboxTier.TIGHT


# ── RunRequest 层 ─────────────────────────────────────────────────────


def test_run_request_accepts_tier_kwarg() -> None:
    req = RunRequest(
        session_id="web:alice:medical:s:1",
        workspace_id="medical",
        agent_id="default",
        user_message="hi",
        sandbox_policy=object(),
        sandbox_tier=SandboxTier.STRICT,
    )
    assert req.sandbox_tier is SandboxTier.STRICT


def test_resolve_request_tier_passthrough() -> None:
    req = RunRequest(
        session_id="s",
        workspace_id="w",
        agent_id="a",
        user_message="m",
        sandbox_policy=object(),
        sandbox_tier=SandboxTier.STRICT,
    )
    assert _resolve_request_sandbox_tier(req) is SandboxTier.STRICT


def test_resolve_request_tier_accepts_string() -> None:
    req = RunRequest(
        session_id="s",
        workspace_id="w",
        agent_id="a",
        user_message="m",
        sandbox_policy=object(),
        sandbox_tier="strict",
    )
    assert _resolve_request_sandbox_tier(req) is SandboxTier.STRICT


def test_resolve_request_tier_defaults_when_none() -> None:
    req = RunRequest(
        session_id="s",
        workspace_id="w",
        agent_id="a",
        user_message="m",
        sandbox_policy=object(),
    )
    assert _resolve_request_sandbox_tier(req) is SandboxTier.STANDARD


def test_resolve_request_tier_falls_back_on_garbage() -> None:
    req = RunRequest(
        session_id="s",
        workspace_id="w",
        agent_id="a",
        user_message="m",
        sandbox_policy=object(),
        sandbox_tier="not-a-tier",
    )
    assert _resolve_request_sandbox_tier(req) is SandboxTier.STANDARD


# ── 端到端：配置 → RunRequest → ToolContext ─────────────────────────────


def test_tier_reaches_tool_context(user_home: Path) -> None:
    """最能说明「链路已通」的一步：配置的 strict 必须落到 ToolContext。"""
    from prismclaw.engine.toolkit.registry.tool_runtime import ToolContext

    _write_meta("alice", {"medical": {"name": "医疗", "sandbox_tier": "strict"}})
    tier = ws_router.resolve_workspace_sandbox_tier("alice", "medical")
    req = RunRequest(
        session_id="web:alice:medical:s:1",
        workspace_id="medical",
        agent_id="default",
        user_message="hi",
        sandbox_policy=object(),
        sandbox_tier=tier,
    )
    ctx = ToolContext(
        workspace_id="medical",
        workspace_path=Path("/tmp/ws-medical"),
        current_sandbox_tier=_resolve_request_sandbox_tier(req),
    )
    assert ctx.current_sandbox_tier is SandboxTier.STRICT
