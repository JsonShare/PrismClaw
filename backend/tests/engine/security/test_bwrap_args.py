"""bwrap 参数生成：proc 降级、alternatives 挂载、workspace_root 安全断言。"""

from __future__ import annotations

import shutil as _shutil

import pytest

from prismclaw.engine.security.sandbox import bwrap as bwrap_mod
from prismclaw.schema.config.config import SandboxConfig
from prismclaw.schema.content.workspace import SandboxTier


@pytest.fixture()
def fake_bwrap(tmp_path, monkeypatch):
    binary = tmp_path / "bwrap"
    binary.write_text("#!/bin/sh\n", encoding="utf-8")
    binary.chmod(0o755)
    original = _shutil.which
    monkeypatch.setattr(
        bwrap_mod.shutil,
        "which",
        lambda name, *a, **k: str(binary) if name == "bwrap" else original(name, *a, **k),
    )
    return binary


def _build_with_mode(monkeypatch, mode: str) -> list[str]:
    monkeypatch.setattr(bwrap_mod, "_proc_mount_mode", lambda: mode)
    monkeypatch.setattr(bwrap_mod, "_resolve_runtime_root", lambda: None)
    policy = bwrap_mod.BwrapPolicy(settings=SandboxConfig())
    return policy._build_bwrap_args("/tmp/ws-demo", SandboxTier.STANDARD)


def test_proc_mount_included_when_supported(fake_bwrap, monkeypatch) -> None:
    args = _build_with_mode(monkeypatch, bwrap_mod.PROC_MODE_MOUNT)
    assert "--proc" in args
    assert args[args.index("--proc") + 1] == "/proc"


def test_proc_bind_fallback_when_mount_denied(fake_bwrap, monkeypatch) -> None:
    """Docker Desktop 拒绝 mount proc 但允许 ro-bind：必须降级而非放弃。

    放弃（不加任何参数）时沙箱内 /proc 是空的，.NET / officecli / ps 全部失败。
    """
    args = _build_with_mode(monkeypatch, bwrap_mod.PROC_MODE_BIND)
    assert "--proc" not in args
    triples = [args[i : i + 3] for i in range(len(args) - 2)]
    assert ["--ro-bind", "/proc", "/proc"] in triples
    assert args[args.index("--bind") + 1] == "/tmp/ws-demo"
    assert "--clearenv" in args
    assert "--unshare-pid" in args


def test_proc_omitted_only_when_nothing_works(fake_bwrap, monkeypatch) -> None:
    args = _build_with_mode(monkeypatch, bwrap_mod.PROC_MODE_NONE)
    assert "--proc" not in args
    assert args.count("/proc") == 0
    assert "--unshare-pid" in args


def test_strict_tier_unshares_network(fake_bwrap, monkeypatch) -> None:
    monkeypatch.setattr(bwrap_mod, "_proc_mount_mode", lambda: bwrap_mod.PROC_MODE_NONE)
    monkeypatch.setattr(bwrap_mod, "_resolve_runtime_root", lambda: None)
    policy = bwrap_mod.BwrapPolicy(settings=SandboxConfig())
    args = policy._build_bwrap_args("/tmp/ws-demo", SandboxTier.STRICT)
    assert "--unshare-net" in args


def test_proc_probe_shares_unshare_flags_with_real_wrap(fake_bwrap, monkeypatch) -> None:
    """探测命令的 unshare 参数必须与真实 wrap 一致。

    历史缺陷：探测用 ``--unshare-all`` 而真实 wrap 用 ``--unshare-pid``，
    Docker Desktop 下探测必然失败 → 沙箱内永远没有 /proc → officecli 等
    依赖 procfs 的进程无法启动。此用例锁死二者一致性。
    """
    real_unshare_flags = [
        flag for flag in bwrap_mod._PROC_PROBE_UNSHARE_FLAGS if flag.startswith("--unshare-")
    ]
    assert real_unshare_flags, "探测命令必须至少包含一个 --unshare-* 参数"

    args = _build_with_mode(monkeypatch, bwrap_mod.PROC_MODE_MOUNT)
    for flag in real_unshare_flags:
        assert flag in args, f"真实 wrap 缺少探测所用的 {flag}，探测结果失去意义"

    probe_cmd = bwrap_mod._proc_probe_command("/usr/bin/bwrap", ("--proc", "/proc"))
    assert "--unshare-all" not in probe_cmd, (
        "探测不应使用 --unshare-all：它会因 user namespace 受限而误判 proc 不支持"
    )
    assert "--proc" in probe_cmd


def test_proc_mode_falls_back_to_bind_when_mount_denied(
    fake_bwrap, monkeypatch
) -> None:
    """mount 探测失败时必须继续探测 ro-bind，而不是直接判定 /proc 不可用。"""
    calls: list[tuple[str, ...]] = []

    def _fake_probe(bwrap: str, proc_args: tuple[str, ...]) -> bool:
        calls.append(proc_args)
        return proc_args[0] == "--ro-bind"

    monkeypatch.setattr(bwrap_mod, "_probe_proc_args", _fake_probe)
    bwrap_mod._proc_mount_mode.cache_clear()
    try:
        assert bwrap_mod._proc_mount_mode() == bwrap_mod.PROC_MODE_BIND
    finally:
        bwrap_mod._proc_mount_mode.cache_clear()

    assert calls == [("--proc", "/proc"), ("--ro-bind", "/proc", "/proc")]


def test_proc_mode_none_when_both_denied(fake_bwrap, monkeypatch) -> None:
    monkeypatch.setattr(bwrap_mod, "_probe_proc_args", lambda bwrap, proc_args: False)
    bwrap_mod._proc_mount_mode.cache_clear()
    try:
        assert bwrap_mod._proc_mount_mode() == bwrap_mod.PROC_MODE_NONE
    finally:
        bwrap_mod._proc_mount_mode.cache_clear()


def test_alternatives_dir_ro_bound_when_present(fake_bwrap, monkeypatch) -> None:
    """Ubuntu alternatives 符号链接目录必须挂进沙箱。

    /usr/bin/awk -> /etc/alternatives/awk -> /usr/bin/mawk。缺挂时
    bwrap 内这条 symlink 悬空，PDF 技能读 design.md 报 exit 127，
    但镜像里 /usr/bin/awk 明明存在，极易误判成「镜像没装 awk」。
    """
    real_isdir = bwrap_mod.os.path.isdir
    monkeypatch.setattr(
        bwrap_mod.os.path,
        "isdir",
        lambda p: True if p == "/etc/alternatives" else real_isdir(p),
    )
    args = _build_with_mode(monkeypatch, bwrap_mod.PROC_MODE_NONE)
    triples = [args[i : i + 3] for i in range(len(args) - 2)]
    assert ["--ro-bind", "/etc/alternatives", "/etc/alternatives"] in triples


def test_alternatives_dir_skipped_when_absent(fake_bwrap, monkeypatch) -> None:
    """源目录不存在时不能 --ro-bind：bwrap 会拒绝启动，拖垮所有 bash 命令。"""
    real_isdir = bwrap_mod.os.path.isdir
    monkeypatch.setattr(
        bwrap_mod.os.path,
        "isdir",
        lambda p: False if p == "/etc/alternatives" else real_isdir(p),
    )
    args = _build_with_mode(monkeypatch, bwrap_mod.PROC_MODE_NONE)
    assert "/etc/alternatives" not in args


def test_denied_workspace_root_rejected(fake_bwrap, monkeypatch) -> None:
    """workspace_root 落在硬编码 deny 路径内必须拒绝。

    历史缺陷：旧实现靠异常消息字符串判断 workspace_root 是否落在 deny 内，
    判断恒为假，主动 raise 被内层 except 吞掉，`/root/workspace` 被静默放行。
    """
    monkeypatch.setattr(bwrap_mod, "_proc_mount_mode", lambda: bwrap_mod.PROC_MODE_NONE)
    monkeypatch.setattr(bwrap_mod, "_resolve_runtime_root", lambda: None)
    policy = bwrap_mod.BwrapPolicy(settings=SandboxConfig())
    for path in ("/root/workspace", "/root", "/home/alice/ws", "/etc/ssh/ws"):
        with pytest.raises(ValueError, match="falls inside denied path"):
            policy._build_bwrap_args(path, SandboxTier.STANDARD)


def test_normal_workspace_root_allowed(fake_bwrap, monkeypatch) -> None:
    args = _build_with_mode(monkeypatch, bwrap_mod.PROC_MODE_NONE)
    assert args[args.index("--bind") + 1] == "/tmp/ws-demo"
    assert args[args.index("--bind") + 2] == "/workspace"


def test_bwrap_preserves_image_pythonpath_without_default_skill_override(
    fake_bwrap, monkeypatch
) -> None:
    monkeypatch.setattr(bwrap_mod, "_proc_mount_mode", lambda: bwrap_mod.PROC_MODE_NONE)
    monkeypatch.setattr(bwrap_mod, "_resolve_runtime_root", lambda: None)
    monkeypatch.setenv("PYTHONPATH", "/app/backend/src:/runtime/skills/_default/site-packages")
    monkeypatch.setenv("NODE_PATH", "/runtime/skills/_default/node_modules")
    policy = bwrap_mod.BwrapPolicy(settings=SandboxConfig())

    args = policy._build_bwrap_args("/tmp/ws-demo", SandboxTier.STANDARD)

    pairs = {
        args[index + 1]: args[index + 2]
        for index, value in enumerate(args[:-2])
        if value == "--setenv"
    }
    assert pairs["PYTHONPATH"] == "/app/backend/src:/runtime/skills/_default/site-packages"
    assert pairs["NODE_PATH"] == "/runtime/skills/_default/node_modules"
    assert "PRISMCLAW_SKILL_RUNTIME" not in pairs
    assert policy.workspace_view == "/workspace"
