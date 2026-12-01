"""启动自检的行为。

三组检查的环境适用范围不同，分别验证：

* ``validate_assets`` —— 任何环境都执行（宿主机/容器都必须有静态能力）；
* ``validate_runtime_volume`` —— 仅容器内执行（宿主机允许 runtime 回落）；
* ``validate_officecli`` —— 仅容器内执行（宿主机开发不保证装 officecli）。
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from prismclaw.infra import deployment_checks
from prismclaw.infra.deployment_checks import (
    DeploymentCheckError,
    validate_assets,
    validate_officecli,
    validate_runtime_volume,
)


@pytest.fixture()
def assets(tmp_path: Path) -> Path:
    root = tmp_path / "assets"
    (root / "skills").mkdir(parents=True)
    (root / "experts").mkdir(parents=True)
    (root / "skills" / "demo").mkdir()
    return root


@pytest.fixture()
def runtime(tmp_path: Path) -> Path:
    root = tmp_path / "runtime"
    root.mkdir()
    return root


def test_assets_checked_on_host_too(tmp_path: Path) -> None:
    """宿主机同样校验 assets：能力全空不是可接受的降级。"""
    with pytest.raises(DeploymentCheckError, match="静态能力目录为空"):
        validate_assets(tmp_path / "missing-assets")


def test_valid_assets_pass(assets: Path) -> None:
    validate_assets(assets)


def test_empty_assets_fails(assets: Path) -> None:
    """skills 与 experts 同时为空 = 漏拷或同步失败，必须中止启动。"""
    for child in (assets / "skills").iterdir():
        child.rmdir()
    with pytest.raises(DeploymentCheckError, match="静态能力目录为空"):
        validate_assets(assets)


def test_only_experts_present_is_allowed(assets: Path) -> None:
    """只有一个非空即可：按域构建的镜像可能没有 skills。"""
    for child in (assets / "skills").iterdir():
        child.rmdir()
    (assets / "experts" / "demo").mkdir()
    validate_assets(assets)


def test_host_mode_runtime_is_noop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """宿主机（非容器）不校验 runtime：物理部署允许回落。"""
    monkeypatch.setattr(deployment_checks, "is_container", lambda: False)
    validate_runtime_volume(tmp_path / "missing-runtime")


def test_missing_runtime_volume_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(deployment_checks, "is_container", lambda: True)
    with pytest.raises(DeploymentCheckError, match="runtime 卷未挂载"):
        validate_runtime_volume(tmp_path / "not-mounted")


def test_unwritable_runtime_fails(runtime: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(deployment_checks, "is_container", lambda: True)
    os.chmod(runtime, 0o500)
    try:
        with pytest.raises(DeploymentCheckError, match="runtime 卷不可写"):
            validate_runtime_volume(runtime)
    finally:
        os.chmod(runtime, 0o700)


# ── validate_officecli ────────────────────────────────────────────────


class _FakePolicy:
    """把沙箱内 /workspace 路径映射回宿主临时目录，其余原样执行。"""

    def wrap_bash_command(self, cmd: str, ctx: object) -> tuple[str, list[str]]:
        workspace_root = getattr(ctx, "workspace_root", "/workspace")
        return "/bin/sh", ["-c", cmd.replace("/workspace", str(workspace_root))]


def _install_fake_officecli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, body: str) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    script = bin_dir / "officecli"
    script.write_text(body, encoding="utf-8")
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    return script


def test_officecli_check_skipped_on_host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """宿主机不保证装 officecli，强校验会阻断本地开发。"""
    monkeypatch.setattr(deployment_checks, "is_container", lambda: False)
    validate_officecli(None, tmp_path)


def test_officecli_missing_fails_in_container(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(deployment_checks, "is_container", lambda: True)
    monkeypatch.setattr(deployment_checks.shutil, "which", lambda name: None)
    with pytest.raises(DeploymentCheckError, match="officecli 未安装"):
        validate_officecli(_FakePolicy(), tmp_path)


def test_officecli_version_too_low_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(deployment_checks, "is_container", lambda: True)
    _install_fake_officecli(
        tmp_path,
        monkeypatch,
        body=(
            "#!/bin/sh\n"
            "if [ \"$1\" = \"--version\" ]; then echo 'officecli v1.0.100'; exit 0; fi\n"
        ),
    )
    with pytest.raises(DeploymentCheckError, match="版本过低"):
        validate_officecli(_FakePolicy(), tmp_path)


def test_officecli_version_parse_failure_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(deployment_checks, "is_container", lambda: True)
    _install_fake_officecli(tmp_path, monkeypatch, body="#!/bin/sh\necho 'no version here'\n")
    with pytest.raises(DeploymentCheckError, match="无法解析"):
        validate_officecli(_FakePolicy(), tmp_path)


def test_officecli_sandbox_probe_must_create_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """裸跑通过不代表沙箱内通过：沙箱内没产出文件就必须中止。"""
    monkeypatch.setattr(deployment_checks, "is_container", lambda: True)
    _install_fake_officecli(
        tmp_path,
        monkeypatch,
        body=(
            "#!/bin/sh\n"
            "if [ \"$1\" = \"--version\" ]; then echo 'officecli v1.0.163'; fi\n"
            "exit 0\n"
        ),
    )
    workspace = tmp_path / "ws"
    workspace.mkdir()
    with pytest.raises(DeploymentCheckError, match="沙箱内无法创建文档"):
        validate_officecli(_FakePolicy(), workspace)


def test_officecli_passes_when_sandbox_creates_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(deployment_checks, "is_container", lambda: True)
    _install_fake_officecli(
        tmp_path,
        monkeypatch,
        body=(
            "#!/bin/sh\n"
            "if [ \"$1\" = \"--version\" ]; then echo 'officecli v1.0.163'; exit 0; fi\n"
            "mkdir -p \"$(dirname \"$2\")\" && printf 'docx' > \"$2\"\n"
        ),
    )
    workspace = tmp_path / "ws"
    workspace.mkdir()
    validate_officecli(_FakePolicy(), workspace)


def test_officecli_requires_sandbox_policy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """关掉沙箱时无法验证沙箱内可用性，必须拒绝启动而非放行。"""
    monkeypatch.setattr(deployment_checks, "is_container", lambda: True)
    _install_fake_officecli(
        tmp_path,
        monkeypatch,
        body="#!/bin/sh\necho 'officecli v1.0.163'\n",
    )
    workspace = tmp_path / "ws"
    workspace.mkdir()
    with pytest.raises(DeploymentCheckError, match="无法验证 officecli 在沙箱内的可用性"):
        validate_officecli(None, workspace)


def test_invalid_tier_name_raises_deployment_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """非法档位必须是 DeploymentCheckError，而不是裸露的 ValueError。"""
    monkeypatch.setattr(deployment_checks, "is_container", lambda: True)
    _install_fake_officecli(
        tmp_path,
        monkeypatch,
        body="#!/bin/sh\necho 'officecli v1.0.163'\n",
    )
    workspace = tmp_path / "ws"
    workspace.mkdir()
    with pytest.raises(DeploymentCheckError, match="无效的沙箱档位"):
        validate_officecli(_FakePolicy(), workspace, tier_name="nonexistent-tier")
