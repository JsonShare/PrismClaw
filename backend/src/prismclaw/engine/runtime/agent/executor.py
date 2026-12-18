"""P1-RUN-04 + P4-TOOL-01：RuntimeExecutor — 唯一执行核心。

本模块是 Runtime-Agent 的**执行核心**，被两处复用，保证生产/开发/测试
使用**逐字节一致**的执行逻辑：

  1. HTTP 服务端（``server.py``）：每个工作区容器里跑一个，委托本类执行；
  2. 进程内传输（``InProcessRuntimeClient``）：开发/测试无 Docker 时，
     直接调用本类，避免引入任何分叉的降级实现。

执行层策略：
  - RuleGate 入口校验（HMAC 由传输层处理，这里做静态规则 + SSRF）；
  - BwrapPolicy / SandboxPolicy 执行层校验（路径/网络/进程隔离）；
  - 路径解析以 ``workspace_root`` 为基准，杜绝相对路径误解析到进程 cwd。

后台任务：软超时后返回随机 ``job_id``；PID 仅是 runtime 内部信息。
``job_status`` / ``job_kill`` / ``list_jobs`` 按 workspace 边界和 run 过滤，
终态输出保留到结果确认或 TTL 到期。
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import itertools
import json
import logging
import os
import re
import secrets
import shutil
import signal
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from prismclaw.engine.security.gate.routing.risk_router import (
    _TIER_ORDER,
    DataClassification,
    Reversibility,
    SideEffectScope,
    ToolSafetyMeta,
    get_tool_safety_meta,
)
from prismclaw.engine.security.gate.routing.rule_gate import RuleGate
from prismclaw.engine.security.sandbox.policy import BASH_COMMAND_PREFIX
from prismclaw.engine.security.sandbox.roots import runtime_readonly_roots
from prismclaw.schema.content.workspace import SandboxTier, WorkspaceTag
from prismclaw.schema.security.sandbox_policy import SandboxPolicy

logger = logging.getLogger(__name__)


def _as_workspace_tag(raw: object | None) -> WorkspaceTag | None:
    """把 schema 层宽松声明的 ``workspace_tag`` 收窄成 ``WorkspaceTag``。

    ``env_types.ExecutionEnv`` 与 ``RunRequest`` 只能把它声明成 ``object``/``Any``
    ——schema 层不能反向依赖 engine 的 ``WorkspaceTag``；而 RuleGate 的 Rule 4 要
    直接读 ``tag.allow_external_write``。上游唯一的权威构造点是
    ``resolve_workspace_tag()`` / ``deserialize_workspace_tag()``，都给真类。

    类型不符说明装配错了：这里显式报错，而不是悄悄降级成 None——Rule 4 拿到 None
    会直接放行，那正是它长期形同虚设的原因（见 executor.bash 里的注释）。
    """
    if raw is None or isinstance(raw, WorkspaceTag):
        return raw
    raise TypeError(f"workspace_tag 必须是 WorkspaceTag，实际收到 {type(raw).__name__}")


def _tighten_tier(current: SandboxTier, override: SandboxTier | None) -> SandboxTier:
    """合并配置档位与 RuleGate 的覆盖档位，取更严格的一方。

    RuleGate 的 ``tier_override`` 是「这个工具至少应该用多严的档位」，
    它只能收紧不能放宽：用户把工作区配成 STRICT 时，bash 的 TIGHT 覆盖
    不得把断网降回共享网络。
    """
    if override is None:
        return current
    return override if _TIER_ORDER[override] > _TIER_ORDER[current] else current


# 落盘引用（tr_/mc_/cb_）的文件名形如 ``<前缀>_<id>_<sha256[:12]>.txt``，其中 id 与
# 哈希都可能被模型抄错。id（tool_use_id）在引用文本的 ``tool_use_id:`` 字段里另有一份，
# 短、有位置语义，实测抄得住；哈希只是一段不可推导的十六进制 —— 实测模型把 12 位哈希
# ``99b546c97239`` 写成了另一个 9 位十六进制 ``4591cc389``（会话
# web:admin:s:72a5d95bef94006d，2026-10-20），而文件与注入的引用都是正确的，读工具
# 按精确路径解析、零容错，于是 ``read: file not found``。
# 因此让哈希段不再承重：精确路径未命中时，若同一目录下 ``<前缀>_<id>_*.txt`` 存在且
# **唯一**，就按它读取。只在唯一命中时回退 —— 宁可报 not found，也不猜歧义结果。
_PERSISTED_REFERENCE_PREFIXES = ("tr_", "mc_", "cb_")
_HEX_DIGITS = frozenset("0123456789abcdef")


def _resolve_persisted_reference_alias(path: Path) -> Path | None:
    """把「内容哈希被抄错」的落盘引用路径映射回真实文件；无法唯一确定时返回 ``None``。

    哈希段按**最后一个** ``_`` 切分，因此不会把 id 里自带的 ``_``（如 ``call_962e97…``）
    误当分隔符。
    """
    if path.suffix != ".txt":
        return None
    stem, sep, tail = path.stem.rpartition("_")
    if not sep or len(tail) < 6 or not _HEX_DIGITS.issuperset(tail):
        return None
    if not stem.startswith(_PERSISTED_REFERENCE_PREFIXES):
        return None
    try:
        matches = [c for c in path.parent.glob(f"{stem}_*.txt") if c.is_file()]
    except OSError:
        return None
    return matches[0] if len(matches) == 1 else None


@dataclass
class BackgroundJob:
    """detached bash 的唯一运行时记录；job_id 是跨层标识，pid 仅限内部。"""

    job_id: str
    pid: int
    command: str
    proc: asyncio.subprocess.Process
    job_dir: Path
    stdout_path: Path
    stderr_path: Path
    workspace_root: str
    started_at: float = field(default_factory=time.monotonic)
    session_id: str = ""
    run_id: str = ""
    tool_call_id: str = ""
    kind: str = "write"
    status: str = "running"
    exit_code: int | None = None
    finished_at: float | None = None
    result_acked: bool = False
    kill_reason: str = ""
    group_wait_started_at: float | None = None
    expires_at: float | None = None
    pump_tasks: list[asyncio.Task[None]] = field(default_factory=list)
    wait_task: asyncio.Task[int] | None = None
    watch_task: asyncio.Task[None] | None = None
    timeout_task: asyncio.Task[None] | None = None
    done: asyncio.Event = field(default_factory=asyncio.Event, repr=False)


class RuntimeExecutor:
    """工作区执行核心：bash / 文件 IO / http / mcp。

    生产（容器内 HTTP 服务端）与开发/测试（进程内传输）共用此类，
    因此两者的执行语义（RuleGate / BwrapPolicy / 路径 / 后台任务）完全一致。
    """

    def __init__(
        self,
        workspace_root: str,
        *,
        allow_net: bool = True,
        workspace_id: str = "unknown",
        sandbox_policy: SandboxPolicy | None = None,
    ) -> None:
        self._workspace_root = str(workspace_root)
        self._allow_net = allow_net
        self._workspace_id = workspace_id
        self._sandbox_policy = sandbox_policy
        # 静态能力根（只读）：唯一来源见 security/sandbox/roots.py
        self._readonly_roots: tuple[Path, ...] = runtime_readonly_roots()
        self._rule_gate = RuleGate()
        self._jobs: dict[str, BackgroundJob] = {}
        self._mcp_processes: dict[str, asyncio.subprocess.Process] = {}
        self._mcp_request_counter = itertools.count(1)

    # ── 请求根与路径授权 ──────────────────────────────────────────────

    def _request_root(self, workspace_root: str | None) -> Path:
        """解析请求级 workspace 根；必须收窄在 executor 自身根内。

        一个 agent 进程可以服务其根下的多个工作区（共享 agent 模式），
        因此请求可以**收窄**作用域，但绝不能扩大：请求根若不在实例根内，
        等于把单个请求提权到宿主任意目录。
        """
        base = Path(self._workspace_root).expanduser().resolve()
        if not workspace_root:
            return base
        try:
            candidate = Path(workspace_root).expanduser().resolve()
        except OSError as exc:
            raise ValueError(f"invalid workspace_root: {workspace_root!r}") from exc
        try:
            candidate.relative_to(base)
        except ValueError as exc:
            raise ValueError(f"workspace_root {candidate} is not within {base}") from exc
        return candidate

    def _bound_root(self, workspace_root: str | None) -> tuple[Path | None, str | None]:
        """``_request_root`` 的非抛异常包装，供文件方法统一返回错误。"""
        try:
            return self._request_root(workspace_root), None
        except ValueError as exc:
            return None, str(exc)

    def _resolve_path(self, path: str, root: Path) -> Path:
        """把请求路径解析为 ``root`` 内的绝对路径（解析符号链接）。

        相对路径 join 到 root；绝对路径保持原样，由 :meth:`_authorize` 校验边界。
        统一 ``.resolve()``，避免 macOS ``/var``→``/private/var`` 之类的符号链接
        让校验与落盘路径不一致。

        **expanduser first**: ``Path("~/.prismclaw/x").is_absolute()`` 返回
        ``False``（``~`` 不是 pathlib 的根组件），若不先展开就会拼成
        ``<root>~/.prismclaw/x`` 这种含字面 ``~`` 的路径。
        """
        p = Path(path.strip()).expanduser()
        if not p.is_absolute():
            p = root / p
        return p.resolve()

    def _authorize(
        self,
        path: str,
        *,
        root: Path,
        write: bool,
    ) -> tuple[Path | None, str | None]:
        """解析并授权一个路径，返回 ``(resolved, error)``。

        - 读：允许 ``root`` 内 + 静态能力根（assets/，只读）；
        - 写：只允许 ``root`` 内 —— 只读根对写操作不生效。
        """
        try:
            resolved = self._resolve_path(path, root)
        except OSError as exc:
            return None, f"invalid_path: {path}: {exc}"
        try:
            resolved.relative_to(root)
            return resolved, None
        except ValueError:
            pass
        if not write:
            for ro in self._readonly_roots:
                try:
                    resolved.relative_to(ro)
                    return resolved, None
                except ValueError:
                    continue
        return None, "path_outside_workspace: 路径越出工作区边界 <workspace_root>"

    # ── bash ──────────────────────────────────────────────────────────

    async def bash(
        self,
        command: str,
        *,
        tier: SandboxTier = SandboxTier.STANDARD,
        soft_timeout: int = 30,
        hard_timeout: int | None = None,
        workspace_root: str | None = None,
        workspace_tag: object | None = None,
        session_id: str = "",
        run_id: str = "",
        tool_call_id: str = "",
        skill: object | None = None,
        multiple_skills: bool = False,
        requested_skill_ref: str | None = None,
    ) -> dict[str, Any]:
        """执行 bash 命令。

        行为：
          - 软超时内完成 → 读取已排空的输出文件并同步返回；
          - 超过软超时 → 不杀进程，detach 为后台 job 并返回随机 ``job_id``；
          - 硬超时从进程创建开始计时，到点杀 host 进程组。

        返回：
          - 同步：``{"exit_code", "stdout", "stderr", "timed_out", "tier_used"}``
          - 后台：``{"detached": True, "job_id": str}``
        """
        try:
            root = self._request_root(workspace_root)
        except ValueError as exc:
            return {
                "exit_code": -1,
                "stdout": "",
                "stderr": f"workspace_root rejected: {exc}",
                "timed_out": False,
                "tier_used": tier.value,
            }
        effective_workspace = str(root)
        try:
            # The process cwd and bwrap --bind both require the request root.
            # _request_root() has already resolved and bounded this path.
            root.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return {
                "exit_code": -1,
                "stdout": "",
                "stderr": f"workspace_root creation failed: {exc}",
                "timed_out": False,
                "tier_used": tier.value,
            }

        # RuleGate: 入口静态规则校验。
        # workspace_tag 必须传入，否则 Rule 4（allow_external_write / EXTERNAL_WRITE
        # 交叉校验）会因为 tag=None 直接放行——那正是它此前永不生效的原因。
        meta = get_tool_safety_meta("bash")
        gate_result = self._rule_gate.check(
            tool_name="bash",
            arguments={"command": command},
            meta=meta,
            workspace_tag=_as_workspace_tag(workspace_tag),
            workspace_root=effective_workspace,
        )
        if not gate_result.allowed:
            return {
                "exit_code": -1,
                "stdout": "",
                "stderr": f"RuleGate deny: {gate_result.reason}",
                "timed_out": False,
                "tier_used": tier.value,
            }
        # 档位只能收紧、不能放宽：配置 STRICT 时，RuleGate 的 TIGHT 覆盖不得降档。
        tier = _tighten_tier(tier, gate_result.tier_override)

        # 注意：这里**不能**因 STRICT 档直接拒绝 bash。
        # STRICT 的语义是「断网」，由 _build_bwrap_args 的 --unshare-net 在内核层
        # 强制；命令本身照常执行。历史实现在此处调用 check_network_access()，
        # 把「禁止联网」误实现成「禁止一切命令」，导致 restricted 容器连
        # officecli 这类纯本地命令都跑不了（officecli 实测不需要网络）。
        # 真正的联网操作（http_get）仍受 check_network_access 约束。

        # 构建沙箱上下文
        sandbox_ctx = SimpleNamespace(
            workspace_root=effective_workspace,
            sandbox_tier=tier,
        )
        job_id = f"job_{secrets.token_hex(12)}"
        try:
            # Output pipes are executor-private, not workspace artifacts.
            # Never follow a user-controlled .work symlink on the host.
            job_dir = Path(tempfile.mkdtemp(prefix=f"prismclaw-{job_id}-"))
        except OSError as exc:
            return {
                "exit_code": -1,
                "stdout": "",
                "stderr": f"job directory creation failed: {exc}",
                "timed_out": False,
                "tier_used": tier.value,
            }

        started_at = time.monotonic()
        from prismclaw.engine.runtime.agent.shell_env import build_bash_command
        from prismclaw.schema.services.bash_runtime import BashSkillSpec

        try:
            skill_spec = BashSkillSpec.from_payload(skill)
            command = build_bash_command(
                command,
                workspace_root=effective_workspace,
                session_id=session_id,
                run_id=run_id,
                skill=skill_spec,
                multiple_skills=multiple_skills,
                requested_skill_ref=requested_skill_ref,
                workspace_view=getattr(self._sandbox_policy, "workspace_view", None),
            )
        except (ValueError, OSError) as exc:
            shutil.rmtree(job_dir, ignore_errors=True)
            return {
                "exit_code": 127,
                "stdout": "",
                "stderr": f"runtime skill environment rejected: {exc}",
                "timed_out": False,
                "tier_used": tier.value,
            }
        try:
            if self._sandbox_policy is not None:
                # BwrapPolicy: 内核级隔离
                executable, args = self._sandbox_policy.wrap_bash_command(command, sandbox_ctx)
                proc = await asyncio.create_subprocess_exec(
                    executable,
                    *args,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    start_new_session=True,
                )
            else:
                # 无沙箱策略（PassthroughPolicy）: 直接执行
                proc = await asyncio.create_subprocess_exec(
                    *BASH_COMMAND_PREFIX,
                    command,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    cwd=effective_workspace,
                    start_new_session=True,
                )
        except OSError as exc:
            shutil.rmtree(job_dir, ignore_errors=True)
            return {
                "exit_code": -1,
                "stdout": "",
                "stderr": f"spawn failed: {exc}",
                "timed_out": False,
                "tier_used": tier.value,
            }

        entry = BackgroundJob(
            job_id=job_id,
            pid=proc.pid,
            command=command,
            proc=proc,
            job_dir=job_dir,
            stdout_path=job_dir / "stdout",
            stderr_path=job_dir / "stderr",
            workspace_root=str(root),
            started_at=started_at,
            session_id=session_id,
            run_id=run_id,
            tool_call_id=tool_call_id,
            kind="write" if self._command_may_write(command) else "read",
        )
        entry.pump_tasks = [
            asyncio.create_task(self._pump(proc.stdout, entry.stdout_path)),
            asyncio.create_task(self._pump(proc.stderr, entry.stderr_path)),
        ]
        entry.wait_task = asyncio.create_task(proc.wait())
        entry.watch_task = asyncio.create_task(self._watch_job(entry))
        remaining = (
            None
            if hard_timeout is None
            else max(0.0, hard_timeout - (time.monotonic() - started_at))
        )
        if remaining is not None:
            entry.timeout_task = asyncio.create_task(self._hard_timeout_killer(entry, remaining))

        try:
            await asyncio.wait_for(asyncio.shield(entry.done.wait()), timeout=soft_timeout)
            assert entry.watch_task is not None
            await entry.watch_task
            result = {
                "exit_code": entry.exit_code if entry.exit_code is not None else -1,
                "stdout": self._read_output(entry.stdout_path),
                "stderr": self._read_output(entry.stderr_path),
                "timed_out": entry.status == "timeout",
                "tier_used": tier.value,
            }
            if entry.timeout_task is not None:
                entry.timeout_task.cancel()
            shutil.rmtree(job_dir, ignore_errors=True)
            return result
        except TimeoutError:
            self._jobs[job_id] = entry
            return {"detached": True, "job_id": job_id, "kind": entry.kind}
        except asyncio.CancelledError:
            # 调用方取消等待不等于子进程应被遗弃；保留句柄供后续对账。
            self._jobs[job_id] = entry
            raise

    @staticmethod
    def _command_may_write(command: str) -> bool:
        # 任意 shell 无法可靠证明只读。只放行不含控制符、重定向、命令替换或
        # 危险参数的简单读取命令；管道、复合命令、find -delete 等均按 write。
        return (
            re.match(
                r"^\s*(?:ls|cat|head|tail|grep|wc|stat|file)\b"
                r"[^;<>&|`$()\n\r]*$",
                command,
            )
            is None
        )

    @staticmethod
    def _signal_group(proc: asyncio.subprocess.Process, sig: int) -> None:
        try:
            os.killpg(proc.pid, sig)
        except ProcessLookupError:
            pass
        except OSError:
            if proc.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()

    @staticmethod
    def _group_alive(proc: asyncio.subprocess.Process) -> bool:
        """PGID 可能晚于 leader 退出仍存活；kill0 不回收、不发信号。"""
        try:
            os.killpg(proc.pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError as exc:
            return exc.errno != 3  # ESRCH
        return True

    async def _hard_timeout_killer(self, job: BackgroundJob, delay: float) -> None:
        await asyncio.sleep(delay)
        if job.status == "running" and self._group_alive(job.proc):
            job.kill_reason = "timeout"
            self._signal_group(job.proc, signal.SIGKILL)

    async def _watch_job(self, job: BackgroundJob) -> None:
        """等输出泵排空；leader 退出后只给进程组有限收口时间。

        同组 zombie 可能让 killpg(0) 持续成功，PGID 也可能被复用，因此不能把
        “组仍存在”变成无界等待。超过宽限期仍存在则 unknown，并禁止迟到 kill。
        """
        group_unverified = False
        try:
            assert job.wait_task is not None
            job.exit_code = await job.wait_task
            while self._group_alive(job.proc):
                now = time.monotonic()
                if job.group_wait_started_at is None:
                    job.group_wait_started_at = now
                if now - job.group_wait_started_at >= 1.0:
                    group_unverified = True
                    break
                await asyncio.sleep(0.03)
            if group_unverified:
                for pump in job.pump_tasks:
                    pump.cancel()
            pumps = await asyncio.gather(*job.pump_tasks, return_exceptions=True)
            if group_unverified or any(isinstance(item, BaseException) for item in pumps):
                job.status = "unknown"
            elif job.kill_reason:
                job.status = job.kill_reason
            else:
                job.status = "completed" if job.exit_code == 0 else "failed"
        except asyncio.CancelledError:
            raise
        except Exception:
            job.status = "unknown"
        finally:
            job.finished_at = time.monotonic()
            job.expires_at = job.finished_at + 3600
            if job.timeout_task is not None and not job.timeout_task.done():
                job.timeout_task.cancel()
            job.done.set()

    @staticmethod
    async def _pump(stream: asyncio.StreamReader | None, path: Path) -> None:
        if stream is None:
            return
        with path.open("wb") as f:
            async for chunk in stream:
                f.write(chunk)

    @staticmethod
    def _read_output(path: Path) -> str:
        try:
            return path.read_text(errors="replace")
        except OSError:
            return ""

    # ── 后台任务管理 ──────────────────────────────────────────────────

    def _retire_job(self, job_id: str) -> None:
        """仅在结果确认或 TTL 到期后清理记录和输出目录。"""
        entry = self._jobs.pop(job_id, None)
        if entry is None:
            return
        for task in (*entry.pump_tasks, entry.wait_task, entry.watch_task, entry.timeout_task):
            if task is not None and not task.done():
                task.cancel()
        shutil.rmtree(entry.job_dir, ignore_errors=True)

    def _scoped_root(self, workspace_root: str) -> Path | None:
        try:
            return self._request_root(workspace_root)
        except ValueError:
            return None

    def _get_job(
        self,
        job_id: str,
        *,
        workspace_root: str,
        run_id: str,
        session_id: str = "",
    ) -> BackgroundJob | None:
        root = self._scoped_root(workspace_root)
        if root is None or not run_id:
            return None
        self._expire_jobs()
        entry = self._jobs.get(job_id)
        if entry is None or entry.workspace_root != str(root):
            return None
        if entry.run_id != run_id or (session_id and entry.session_id != session_id):
            return None
        return entry

    def _expire_jobs(self) -> None:
        now = time.monotonic()
        expired = [
            job_id
            for job_id, job in self._jobs.items()
            if job.expires_at is not None and job.expires_at <= now
        ]
        for job_id in expired:
            self._retire_job(job_id)

    def job_status(
        self,
        job_id: str,
        *,
        workspace_root: str,
        run_id: str,
        session_id: str = "",
        ack: bool = False,
    ) -> dict[str, Any] | None:
        entry = self._get_job(
            job_id, workspace_root=workspace_root, run_id=run_id, session_id=session_id
        )
        if entry is None:
            return None
        if ack and entry.status != "running":
            entry.result_acked = True
            entry.expires_at = time.monotonic() + 60
        return {
            "job_id": entry.job_id,
            "status": entry.status,
            "kind": entry.kind,
            "exit_code": entry.exit_code,
            "command": entry.command,
            "stdout_tail": self._read_output(entry.stdout_path)[-2000:],
            "stderr_tail": self._read_output(entry.stderr_path)[-2000:],
            "result_acked": entry.result_acked,
        }

    def job_kill(
        self,
        job_id: str,
        *,
        workspace_root: str,
        run_id: str,
        session_id: str = "",
    ) -> bool:
        entry = self._get_job(
            job_id, workspace_root=workspace_root, run_id=run_id, session_id=session_id
        )
        if entry is None or entry.status != "running" or not self._group_alive(entry.proc):
            return False
        entry.kill_reason = "failed"
        self._signal_group(entry.proc, signal.SIGKILL)
        return True

    def list_jobs(
        self,
        *,
        workspace_root: str,
        run_id: str,
        session_id: str = "",
    ) -> list[dict[str, Any]]:
        root = self._scoped_root(workspace_root)
        if root is None or not run_id:
            return []
        self._expire_jobs()
        return [
            {
                "job_id": entry.job_id,
                "status": entry.status,
                "kind": entry.kind,
                "run_id": entry.run_id,
                "tool_call_id": entry.tool_call_id,
                "command": entry.command,
            }
            for entry in self._jobs.values()
            if entry.workspace_root == str(root)
            and entry.run_id == run_id
            and (not session_id or entry.session_id == session_id)
        ]

    # ── 文件读取 ──────────────────────────────────────────────────────

    async def read_text(
        self, path: str, *, encoding: str = "utf-8", workspace_root: str | None = None
    ) -> dict[str, Any]:
        root, err = self._bound_root(workspace_root)
        if root is None:
            return {"success": False, "error": err or "invalid workspace_root"}
        resolved, err = self._authorize(path, root=root, write=False)
        if resolved is None:
            return {"success": False, "error": err or "path not authorized"}
        try:
            p = resolved
            if not p.exists():
                # 落盘引用的内容哈希被抄错时，按 <前缀>_<id>_*.txt 唯一回退（见模块顶部注释）
                p = _resolve_persisted_reference_alias(p) or p
            if not p.exists():
                return {"success": False, "error": f"file not found: {path}"}
            return {"success": True, "content": p.read_text(encoding=encoding)}
        except Exception as e:
            return {"success": False, "error": str(e)}

    async def read_bytes(self, path: str, *, workspace_root: str | None = None) -> dict[str, Any]:
        root, err = self._bound_root(workspace_root)
        if root is None:
            return {"success": False, "error": err or "invalid workspace_root"}
        resolved, err = self._authorize(path, root=root, write=False)
        if resolved is None:
            return {"success": False, "error": err or "path not authorized"}
        try:
            p = resolved
            if not p.exists():
                # 同上：哈希段不承重
                p = _resolve_persisted_reference_alias(p) or p
            if not p.exists():
                return {"success": False, "error": f"file not found: {path}"}
            return {"success": True, "content_b64": base64.b64encode(p.read_bytes()).decode()}
        except Exception as e:
            return {"success": False, "error": str(e)}

    # ── 文件写入 ──────────────────────────────────────────────────────

    async def write_text(
        self,
        path: str,
        content: str,
        *,
        encoding: str = "utf-8",
        workspace_root: str | None = None,
    ) -> dict[str, Any]:
        root, err = self._bound_root(workspace_root)
        if root is None:
            return {"success": False, "error": err or "invalid workspace_root"}
        p, err = self._authorize(path, root=root, write=True)
        if p is None:
            return {"success": False, "error": err or "path not authorized"}
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding=encoding)
            return {"success": True}
        except Exception as e:
            return {"success": False, "error": str(e)}

    async def write_bytes(
        self, path: str, content: bytes, *, workspace_root: str | None = None
    ) -> dict[str, Any]:
        root, err = self._bound_root(workspace_root)
        if root is None:
            return {"success": False, "error": err or "invalid workspace_root"}
        p, err = self._authorize(path, root=root, write=True)
        if p is None:
            return {"success": False, "error": err or "path not authorized"}
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(content)
            return {"success": True}
        except Exception as e:
            return {"success": False, "error": str(e)}

    # ── 分片流式写入 ──────────────────────────────────────────────────

    async def write_stream_begin(
        self,
        path: str,
        mode: str,
        encoding: str = "utf-8",
        workspace_root: str | None = None,
    ) -> dict[str, Any]:
        if not path:
            return {"success": False, "error": "path is required"}
        if mode not in ("text", "bytes"):
            return {"success": False, "error": f"invalid mode: {mode}"}
        root, err = self._bound_root(workspace_root)
        if root is None:
            return {"success": False, "error": err or "invalid workspace_root"}
        p, err = self._authorize(path, root=root, write=True)
        if p is None:
            return {"success": False, "error": err or "path not authorized"}
        session_id = f"ws-{secrets.token_urlsafe(8)}"
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
        except (OSError, PermissionError) as e:
            return {"success": False, "error": f"mkdir failed: {e}"}
        try:
            # 句柄保存到 _write_sessions，跨多次 write/close 调用存活，不能用 with。
            # 同步 open 仅建立句柄；实际写盘走 write_stream_chunk 的线程池。
            f: Any = (
                open(p, "wb")  # noqa: SIM115, ASYNC230 - 句柄按会话长期持有
                if mode == "bytes"
                else open(p, "w", encoding=encoding)  # noqa: SIM115, ASYNC230 - 句柄长期持有
            )
        except Exception as e:
            return {"success": False, "error": f"open failed: {e.__class__.__name__}: {e}"}
        self._write_sessions[session_id] = {
            "path": str(p),
            "mode": mode,
            "encoding": encoding,
            "file": f,
            "total_bytes": 0,
        }
        return {"session_id": session_id, "success": True}

    async def write_stream_chunk(self, session_id: str, data: str) -> dict[str, Any]:
        sess = self._write_sessions.get(session_id)
        if sess is None:
            return {"success": False, "error": f"invalid session: {session_id}"}
        try:
            if sess["mode"] == "bytes":
                raw = base64.b64decode(data)
                sess["file"].write(raw)
                sess["total_bytes"] += len(raw)
            else:
                sess["file"].write(data)
                sess["total_bytes"] += len(data.encode(sess["encoding"]))
            return {"success": True, "bytes_written": sess["total_bytes"]}
        except Exception as e:
            self._write_sessions.pop(session_id, None)
            with contextlib.suppress(Exception):
                sess["file"].close()
            return {"success": False, "error": str(e)}

    async def write_stream_finish(self, session_id: str) -> dict[str, Any]:
        sess = self._write_sessions.pop(session_id, None)
        if sess is None:
            return {"success": False, "error": f"invalid session: {session_id}"}
        try:
            sess["file"].close()
            return {"success": True, "total_bytes": sess["total_bytes"]}
        except Exception as e:
            return {"success": False, "error": str(e)}

    # ── http_get ──────────────────────────────────────────────────────

    async def http_get(
        self,
        url: str,
        *,
        tier: SandboxTier = SandboxTier.STANDARD,
        workspace_tag: object | None = None,
    ) -> dict[str, Any]:
        if not self._allow_net:
            return {"success": False, "error": "strict_deny_network"}
        if self._sandbox_policy is not None:
            net_check = self._sandbox_policy.check_network_access(tier)
            if net_check:
                return {"success": False, "error": f"SandboxPolicy deny: {net_check}"}
        # http_get 语义即公网只读（INTERNAL_READ/PUBLIC/REVERSIBLE），
        # 直接声明，不锚定任何具体 MCP 服务名。
        meta = ToolSafetyMeta(
            SideEffectScope.INTERNAL_READ, DataClassification.PUBLIC, Reversibility.REVERSIBLE
        )
        gate_result = self._rule_gate.check(
            tool_name="http_get",
            arguments={"url": url},
            meta=meta,
            workspace_tag=_as_workspace_tag(workspace_tag),
        )
        if not gate_result.allowed:
            return {"success": False, "error": f"RuleGate deny: {gate_result.reason}"}
        try:
            import httpx

            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.get(url)
                return {
                    "success": True,
                    "content": resp.text,
                    "status_code": resp.status_code,
                }
        except Exception as e:
            return {"success": False, "error": str(e)}

    # ── mcp ───────────────────────────────────────────────────────────

    async def mcp_spawn(
        self,
        server_name: str,
        *,
        transport: str = "stdio",
        args: list[str] | None = None,
        env: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        if not server_name:
            return {"success": False, "error": "server_name required"}
        try:
            cmd = args if args else [server_name]
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env={**os.environ, **env} if env else None,
            )
            self._mcp_processes[server_name] = proc
            return {"success": True, "pid": proc.pid, "server_name": server_name}
        except Exception as e:
            return {"success": False, "error": str(e)}

    async def mcp_call(
        self, server_name: str, tool_name: str, arguments: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        if not server_name or not tool_name:
            return {"success": False, "error": "server_name and tool_name required"}
        proc = self._mcp_processes.get(server_name)
        if proc is None or proc.returncode is not None:
            return {"success": False, "error": f"MCP server {server_name} not running"}
        try:
            request_id = next(self._mcp_request_counter)
            rpc_request = {
                "jsonrpc": "2.0",
                "id": request_id,
                "method": "tools/call",
                "params": {"name": tool_name, "arguments": arguments or {}},
            }
            stdin = proc.stdin
            stdout = proc.stdout
            if stdin is None or stdout is None:
                return {"success": False, "error": f"MCP server {server_name} has no pipes"}
            stdin.write((json.dumps(rpc_request) + "\n").encode())
            await stdin.drain()
            response_line = await asyncio.wait_for(stdout.readline(), timeout=30.0)
            rpc_response = json.loads(response_line)
            return {"success": True, "result": rpc_response.get("result", {})}
        except TimeoutError:
            return {"success": False, "error": "MCP call timed out (30s)"}
        except Exception as e:
            return {"success": False, "error": str(e)}

    # ── 结构化文件系统查询（HTTP 与进程内共用本实现）───────────────

    async def fs_list(
        self,
        path: str = ".",
        *,
        recursive: bool = False,
        ignore_hidden: bool = True,
        workspace_root: str | None = None,
    ) -> dict[str, Any]:
        root, err = self._bound_root(workspace_root)
        if root is None:
            return {"entries": [], "error": err or "invalid workspace_root"}
        base, err = self._authorize(path, root=root, write=False)
        if base is None:
            return {"entries": [], "error": err or "path not authorized"}
        if not base.is_dir():
            return {"entries": [], "error": f"directory not found: {path}"}
        entries: list[dict[str, Any]] = []
        try:
            if recursive:
                for p in sorted(base.rglob("*")):
                    rel = p.relative_to(base)
                    if ignore_hidden and any(part.startswith(".") for part in rel.parts):
                        continue
                    st = p.stat()
                    entries.append(
                        {
                            "name": p.name,
                            "path": str(rel),
                            "is_dir": p.is_dir(),
                            "size": 0 if p.is_dir() else st.st_size,
                            "modified_epoch": st.st_mtime,
                        }
                    )
            else:
                for p in base.iterdir():
                    if ignore_hidden and p.name.startswith("."):
                        continue
                    st = p.stat()
                    entries.append(
                        {
                            "name": p.name,
                            "path": p.name,
                            "is_dir": p.is_dir(),
                            "size": 0 if p.is_dir() else st.st_size,
                            "modified_epoch": st.st_mtime,
                        }
                    )
        except OSError as e:
            return {"entries": entries, "error": str(e)}
        return {"entries": entries}

    async def fs_glob(
        self,
        pattern: str = "*",
        path: str = ".",
        *,
        max_results: int = 200,
        workspace_root: str | None = None,
    ) -> dict[str, Any]:
        root, err = self._bound_root(workspace_root)
        if root is None:
            return {"entries": [], "error": err or "invalid workspace_root"}
        base, err = self._authorize(path, root=root, write=False)
        if base is None:
            return {"entries": [], "error": err or "path not authorized"}
        try:
            if not base.is_dir():
                return {"entries": [], "error": f"directory not found: {path}"}
        except OSError as exc:
            return {"entries": [], "error": str(exc)}
        entries: list[dict[str, Any]] = []
        for p in sorted(
            base.glob(pattern),
            key=lambda x: x.stat().st_mtime if x.exists() else 0,
            reverse=True,
        ):
            if not p.is_file():
                continue
            st = p.stat()
            entries.append(
                {
                    "path": str(p.relative_to(base)),
                    "size": st.st_size,
                    "modified_epoch": st.st_mtime,
                }
            )
            if len(entries) >= max_results:
                break
        return {"entries": entries, "truncated": len(entries) >= max_results}

    async def fs_grep(
        self,
        pattern: str,
        path: str = ".",
        *,
        include: str = "*",
        case_insensitive: bool = False,
        max_matches: int = 200,
        workspace_root: str | None = None,
    ) -> dict[str, Any]:
        import re as _re

        root, err = self._bound_root(workspace_root)
        if root is None:
            return {"matches": [], "error": err or "invalid workspace_root"}
        base, err = self._authorize(path, root=root, write=False)
        if base is None:
            return {"matches": [], "error": err or "path not authorized"}
        try:
            if not base.is_dir():
                return {"matches": [], "error": f"directory not found: {path}"}
        except OSError as exc:
            return {"matches": [], "error": str(exc)}
        flags = _re.IGNORECASE if case_insensitive else 0
        matches: list[dict[str, Any]] = []
        for p in base.rglob(include):
            if not p.is_file():
                continue
            try:
                if b"\x00" in p.read_bytes()[:8192]:
                    continue
                with open(p, errors="replace") as f:  # noqa: ASYNC230 - 本地小文件逐行扫描
                    for line_no, line in enumerate(f, 1):
                        if _re.search(pattern, line, flags):
                            matches.append(
                                {
                                    "path": str(p.relative_to(base)),
                                    "line_number": line_no,
                                    "line": line.rstrip("\n"),
                                }
                            )
                            if len(matches) >= max_matches:
                                break
            except OSError:
                continue
            if len(matches) >= max_matches:
                break
        return {"matches": matches, "truncated": len(matches) >= max_matches}

    # 分片写入会话（实例级，区别于模块全局）
    _write_sessions: dict[str, dict[str, Any]] = {}
