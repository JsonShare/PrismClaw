"""STRICT 档的执行语义：断网，但命令照常执行。

锁定的不变量：

  1. STRICT 档**不得**在 bash 入口直接拒绝——断网由 bwrap ``--unshare-net``
     在内核层强制，命令本身要能跑。历史实现调 ``check_network_access`` 拦截，
     把「禁止联网」误实现成「禁止一切命令」，导致 restricted 容器连 officecli
     这类纯本地命令都用不了；
  2. STRICT 档的 bwrap 参数必须带 ``--unshare-net``，且不带 ``--share-net``；
  3. 真正的联网入口（http_get）仍必须被 STRICT 拒绝。
"""

from __future__ import annotations

import shutil as _shutil
from pathlib import Path

import pytest

from prismclaw.engine.runtime.agent.executor import RuntimeExecutor
from prismclaw.engine.security.sandbox import bwrap as bwrap_mod
from prismclaw.engine.security.sandbox.bwrap import BwrapPolicy
from prismclaw.schema.config.config import SandboxConfig
from prismclaw.schema.content.workspace import SandboxTier


@pytest.fixture(autouse=True)
def fake_bwrap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """宿主机（macOS）没有 bwrap；注入一个占位二进制让策略可实例化。"""
    binary = tmp_path / "bwrap"
    binary.write_text("#!/bin/sh\n", encoding="utf-8")
    binary.chmod(0o755)
    original = _shutil.which
    monkeypatch.setattr(
        bwrap_mod.shutil,
        "which",
        lambda name, *a, **k: str(binary) if name == "bwrap" else original(name, *a, **k),
    )
    monkeypatch.setattr(bwrap_mod, "_proc_mount_mode", lambda: bwrap_mod.PROC_MODE_NONE)
    return binary


@pytest.fixture()
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setenv("PRISMCLAW_ROOT", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    return ws


class _RecordingPolicy(BwrapPolicy):
    """记录 bwrap 参数，但真正执行时退化为 /bin/sh（不依赖内核能力）。"""

    # wrap_bash_command does not create the /workspace mount; the fake runs
    # directly on the host, so shell_env must keep host paths.
    workspace_view = None

    def __init__(self) -> None:
        self.seen: list[list[str]] = []
        super().__init__(settings=SandboxConfig())

    def wrap_bash_command(self, cmd: str, ctx: object) -> tuple[str, list[str]]:
        tier = getattr(ctx, "sandbox_tier", SandboxTier.STANDARD)
        self.seen.append(self._build_bwrap_args(str(getattr(ctx, "workspace_root", "/tmp")), tier))
        return "/bin/sh", ["-c", cmd]


def test_strict_bwrap_args_unshare_net_without_share_net(workspace: Path) -> None:
    policy = _RecordingPolicy()
    args = policy._build_bwrap_args(str(workspace), SandboxTier.STRICT)
    assert "--unshare-net" in args
    assert "--share-net" not in args
    # pid 隔离与 tier 无关，始终开启
    assert "--unshare-pid" in args


def test_standard_bwrap_args_share_net(workspace: Path) -> None:
    policy = _RecordingPolicy()
    args = policy._build_bwrap_args(str(workspace), SandboxTier.STANDARD)
    assert "--share-net" in args
    assert "--unshare-net" not in args


@pytest.mark.asyncio
async def test_strict_tier_bash_is_not_rejected(workspace: Path) -> None:
    """STRICT 档下 bash 必须真正执行，而不是返回 strict_deny_network。"""
    policy = _RecordingPolicy()
    executor = RuntimeExecutor(
        workspace_root=str(workspace),
        allow_net=False,
        sandbox_policy=policy,
    )
    result = await executor.bash("echo strict-ok", tier=SandboxTier.STRICT)
    assert result["exit_code"] == 0, result
    assert "strict-ok" in result["stdout"]
    assert "strict_deny_network" not in result.get("stderr", "")


@pytest.mark.asyncio
async def test_strict_tier_still_denies_http_get(workspace: Path) -> None:
    """断网语义必须仍然作用在网络操作上。"""
    policy = _RecordingPolicy()
    executor = RuntimeExecutor(
        workspace_root=str(workspace),
        allow_net=False,
        sandbox_policy=policy,
    )
    out = await executor.http_get("https://example.com", tier=SandboxTier.STRICT)
    assert out["success"] is False
    assert "strict_deny_network" in out["error"]
