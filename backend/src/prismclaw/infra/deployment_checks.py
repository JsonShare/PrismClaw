"""启动自检：静态能力目录与容器 runtime 卷。

静默降级的代价见 SDD §十三：挂载缺失时服务照常启动，但技能/专家包/运行时依赖
全部为零，问题直到用户真正调用工具才暴露。这里把「看起来启动了」变成
「启动失败并指出缺什么」。

两类检查的环境适用范围**不同**，所以拆成两个函数而不是一个带开关的统一入口：

* :func:`validate_assets` —— 任何环境都执行。``backend/.prismclaw`` 是随代码
  分发的权威源，宿主机与容器都必然有；为空即说明同步链路坏了，没有合理降级。
* :func:`validate_runtime_volume` —— 仅容器内执行。宿主机允许 runtime 回落到
  ``~/.prismclaw/runtime``，此时「卷未挂载」不是错误。
* :func:`validate_officecli` —— 仅容器内执行。officecli 只在 runtime-agent 镜像
  内安装，宿主机开发不保证有，强校验会阻断本地开发。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import Protocol

__all__ = [
    "DeploymentCheckError",
    "SandboxWrapProtocol",
    "is_container",
    "validate_assets",
    "validate_officecli",
    "validate_runtime_volume",
]

# 技能正文只承诺 ``v1.0.137+`` 可用，这是可接受的最低版本。
_OFFICECLI_MIN_VERSION = (1, 0, 137)


class DeploymentCheckError(RuntimeError):
    """启动前置条件不满足，必须中止。"""


def is_container() -> bool:
    """是否运行在容器内。Docker / Podman / K8s 三种痕迹任一命中即可。"""
    if Path("/.dockerenv").exists() or Path("/run/.containerenv").exists():
        return True
    try:
        cgroup = Path("/proc/1/cgroup").read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return False
    return "docker" in cgroup or "kubepods" in cgroup


def _probe_writable(root: Path) -> str | None:
    """写一个探针文件验证目录可写；返回错误信息，成功返回 None。"""
    probe = root / f".prismclaw-startup-probe-{os.getpid()}"
    try:
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
    except OSError as exc:
        return str(exc)
    return None


def validate_assets(assets_root: Path) -> None:
    """校验启动同步后的静态能力目录非空；任何环境都执行。

    Args:
        assets_root: 启动同步的落点（``sync_prismclaw_home`` 返回的 ``target``）

    Raises:
        DeploymentCheckError: ``skills`` 与 ``experts`` 同时为空
    """
    empty = [name for name in ("skills", "experts") if not any((assets_root / name).glob("*"))]
    if len(empty) == 2:
        raise DeploymentCheckError(
            f"静态能力目录为空：{assets_root}/skills 与 {assets_root}/experts 都没有内容。"
            "镜像可能漏拷 backend/.prismclaw，或启动同步失败——技能、专家包、子代理会全部为零。"
        )


def validate_runtime_volume(runtime_root: Path) -> None:
    """校验容器 runtime 卷已挂载且可写；宿主机直接返回。

    Raises:
        DeploymentCheckError: 容器内卷不存在或不可写
    """
    if not is_container():
        return

    if not runtime_root.is_dir():
        raise DeploymentCheckError(
            f"runtime 卷未挂载：{runtime_root} 不存在。"
            "app 与 runtime-agent 必须把同一个 prismclaw-runtime 卷挂到该路径。"
        )

    error = _probe_writable(runtime_root)
    if error is not None:
        raise DeploymentCheckError(
            f"runtime 卷不可写（{runtime_root}）：{error}。"
            "UID 不匹配时先运行 compose 的 runtime-init 服务对齐权限。"
        )


def _parse_version(raw: str) -> tuple[int, ...] | None:
    """从 ``officecli --version`` 输出里抽出第一段数字版本号。"""
    for token in raw.replace("\n", " ").split():
        cleaned = token.lstrip("vV")
        head = cleaned.split("-")[0].split("+")[0]
        parts = head.split(".")
        if all(part.isdigit() for part in parts) and parts:
            return tuple(int(part) for part in parts)
    return None


class SandboxWrapProtocol(Protocol):
    """沙箱命令包装的最小消费面：本模块只调用 ``wrap_bash_command``。

    结构化满足 engine 的 ``SandboxPolicy`` 实现；infra 不 import engine。
    """

    def wrap_bash_command(self, cmd: str, ctx: object) -> tuple[str, list[str]]:
        """返回 ``(executable, args)`` 供 ``subprocess.run`` 直接执行。"""
        ...


def validate_officecli(
    sandbox_policy: SandboxWrapProtocol | None,
    workspace_root: Path,
    *,
    tier_name: str = "standard",
) -> None:
    """校验 officecli 可用且能在沙箱内真正跑通；宿主机直接返回。

    三段检查缺一不可，任何一段失败都中止启动：

    1. ``shutil.which`` 能找到二进制——镜像漏装时这里就暴露；
    2. ``--version`` 可执行且不低于技能要求的下限——libicu 缺失时 CoreCLR
       起不来，报错是误导性的 ``0x8007000E``，提前拦下；
    3. **经沙箱实际创建一次文档**——裸跑通过不代表沙箱内通过。沙箱缺
       ``/proc`` 时 officecli 一定崩，而第 2 段裸跑无法发现。

    Args:
        sandbox_policy: ``wrap_bash_command`` 可用的沙箱策略；None 表示无隔离
        workspace_root: 沙箱内 /workspace 对应的宿主路径（探针文件落在这里）
        tier_name: 沙箱档位名，需与 ``SandboxTier`` 取值一致

    Raises:
        DeploymentCheckError: 容器内任一段检查失败
    """
    if not is_container():
        return

    binary = shutil.which("officecli")
    if binary is None:
        raise DeploymentCheckError(
            "officecli 未安装：$PATH 上找不到 officecli。"
            "runtime-agent 镜像必须内置该二进制（deploy/runtime/Dockerfile），"
            "否则全部 officecli 系列技能（docx/xlsx/pptx 等）都会在调用时才失败。"
        )

    try:
        version_proc = subprocess.run(
            [binary, "--version"], capture_output=True, timeout=30, check=False
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise DeploymentCheckError(
            f"officecli --version 执行失败：{exc}。"
            "常见原因是镜像缺少 libicu（.NET 运行时硬依赖），"
            "报错可能表现为 CoreCLR 0x8007000E。"
        ) from exc

    if version_proc.returncode != 0:
        detail = version_proc.stderr.decode("utf-8", errors="replace").strip()
        raise DeploymentCheckError(
            f"officecli --version 退出码 {version_proc.returncode}：{detail or '无输出'}。"
            "常见原因是镜像缺少 libicu（.NET 运行时硬依赖）。"
        )

    version_raw = version_proc.stdout.decode("utf-8", errors="replace").strip()
    parsed = _parse_version(version_raw)
    if parsed is None:
        raise DeploymentCheckError(f"无法解析 officecli 版本号：{version_raw!r}")
    if parsed < _OFFICECLI_MIN_VERSION:
        raise DeploymentCheckError(
            f"officecli 版本过低：{version_raw} < 要求 "
            f"{'.'.join(str(p) for p in _OFFICECLI_MIN_VERSION)}。"
        )

    # 第三段：必须在沙箱里真实创建一次文档。裸跑通过不代表沙箱内通过。
    workspace_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="officecli-probe-", dir=workspace_root) as tmp:
        probe_dir = Path(tmp)
        # 沙箱内路径 = /workspace/<相对 workspace_root 的部分>/<probe 目录名>
        relative = probe_dir.relative_to(workspace_root)
        sandbox_probe_path = f"/workspace/{relative}/probe.docx"
        command = f"officecli create {sandbox_probe_path}"

        if sandbox_policy is None:
            raise DeploymentCheckError(
                "PRISMCLAW_SANDBOX_ENFORCE 关闭时无法验证 officecli 在沙箱内的可用性。"
                "生产部署必须开启沙箱，否则跳过自检会把缺 /proc 的问题留到运行时。"
            )

        from prismclaw.schema.content.workspace import SandboxTier

        try:
            tier = SandboxTier(tier_name)
        except ValueError as exc:
            valid = ", ".join(t.value for t in SandboxTier)
            raise DeploymentCheckError(
                f"无效的沙箱档位 {tier_name!r}；可选值：{valid}。"
                "请检查 PRISMCLAW_ALLOW_NET 等档位推导来源。"
            ) from exc

        ctx = SimpleNamespace(
            workspace_root=str(workspace_root),
            sandbox_tier=tier,
        )
        executable, args = sandbox_policy.wrap_bash_command(command, ctx)
        try:
            probe_proc = subprocess.run(
                [executable, *args], capture_output=True, timeout=120, check=False
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise DeploymentCheckError(
                f"officecli 沙箱内探针无法执行：{exc}（命令：{command}）"
            ) from exc

        created = probe_dir / "probe.docx"
        if probe_proc.returncode != 0 or not created.is_file() or created.stat().st_size == 0:
            stderr = probe_proc.stderr.decode("utf-8", errors="replace").strip()
            tail = stderr[-800:] if stderr else "无 stderr"
            raise DeploymentCheckError(
                "officecli 在沙箱内无法创建文档"
                f"（退出码 {probe_proc.returncode}，产出 {created} 不存在或为空）。"
                f"命令：{command}\n沙箱输出：{tail}\n"
                "若报 CoreCLR 0x8007000E，先查沙箱是否缺 /proc"
                "（bwrap 的 /proc 探测参数必须与实际 wrap 一致）。"
            )
