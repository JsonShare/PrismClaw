"""Auto-extracted Mixin from client_manager.py — DO NOT edit method signatures."""

from __future__ import annotations

import asyncio
import logging
import os
import tempfile
from collections import deque
from contextlib import nullcontext
from datetime import UTC, datetime
from typing import TextIO
from urllib.parse import urlsplit

import anyio
from mcp.client.session_group import SseServerParameters, StreamableHttpParameters
from mcp.client.stdio import StdioServerParameters
from mcp.shared.exceptions import MCPError

from prismclaw.engine.mcp._mcp_base import _MCPBackendBase
from prismclaw.engine.mcp._patch import (
    _STDIO_ERRLOG_FILE,
)
from prismclaw.engine.mcp._types import (
    _CONNECT_RETRY_ATTEMPTS,
    _CONNECT_RETRY_DELAY_S,
    _CONNECT_RETRY_MAX_DELAY_S,
    _STDERR_BUFFER_LINES,
    RestartResult,
    ServerStatus,
)
from prismclaw.engine.mcp._utils import (
    _is_unfilled_placeholder,
)
from prismclaw.engine.mcp.settings import (
    McpServerConfig,
    _substitute_env_placeholder,
)

logger = logging.getLogger(__name__)


def _resolve_stdio_cwd() -> str | None:
    """stdio MCP 子进程的工作目录：项目根。

    配置里的相对路径（``--directory mcp_servers/x``）以仓库根为基准；子进程
    继承后端进程 cwd 时，从 ``backend/`` 启动会解析到 ``backend/mcp_servers``，
    导致服务启动即 ``No such file or directory``。
    """
    try:
        from prismclaw.infra.paths import resolve_project_root

        return str(resolve_project_root())
    except Exception:
        logger.debug("resolve stdio mcp cwd failed, fallback to inherited cwd", exc_info=True)
        return None


class ConnectionMixin(_MCPBackendBase):
    def _server_logger(self, name: str) -> logging.Logger:
        """按需安装并返回该 server 的客户端侧文件 logger（logs/mcp_client_<name>/）。"""
        from prismclaw.infra.logging_setup import install_mcp_client_logging

        return install_mcp_client_logging(name)

    def _warn_failed(self, name: str, msg: str, *args: object) -> None:
        """连接失败事件：主日志 + 该 server 的 error.log 同步记录。"""
        logger.warning(msg, *args)
        try:
            self._server_logger(name).warning(msg, *args)
        except Exception:
            logger.debug("mcp server logger emit error", exc_info=True)

    def _open_stderr_capture(self, name: str) -> TextIO:
        self._stop_stderr_pump(name)
        existing = self._stderr_files.pop(name, None)
        if existing is not None:
            try:
                existing.close()
            except Exception:
                logger.debug("mcp.stderr_capture close error", exc_info=True)
        from prismclaw.infra.logging_setup import sanitize_mcp_log_name

        safe = sanitize_mcp_log_name(name)
        # 命名临时文件：子进程 OS 级写 fd；另有 pump 任务轮询该文件逐行进 logging。
        # 句柄要跨调用存活到 pump 结束，故不能用 with 管理生命周期。
        fd, raw_path = tempfile.mkstemp(prefix=f"mcp_{safe}_stderr_", suffix=".log")
        os.close(fd)
        capture = open(raw_path, "w+", encoding="utf-8")  # noqa: SIM115 - 句柄需长期持有
        self._stderr_files[name] = capture
        return capture

    def _stop_stderr_pump(self, name: str) -> None:
        task = self._stderr_pumps.pop(name, None)
        if task is not None and not task.done():
            task.cancel()

    def _start_stderr_pump(self, name: str, capture: TextIO) -> None:
        """启动 stderr 轮询：把子进程写入捕获文件的新增内容逐行 emit 到
        该 server 的独立 logger（INFO 级别 → logs/mcp_<name>/log.log）。"""
        self._stop_stderr_pump(name)
        server_logger = self._server_logger(name)
        path = getattr(capture, "name", None)
        if not path or isinstance(path, int):
            return

        def _read_from(offset: int) -> tuple[bytes, int]:
            with open(path, "rb") as f:  # noqa: SIM115 - 每次轮询独立短生命周期
                f.seek(offset)
                data = f.read()
                return data, f.tell()

        async def _pump() -> None:
            pos = 0
            pending = ""
            try:
                while True:
                    await asyncio.sleep(1.0)
                    try:
                        # 1s 轮询一次 stderr 文件；放线程池避免阻塞事件循环。
                        data, pos = await asyncio.to_thread(_read_from, pos)
                    except FileNotFoundError:
                        continue
                    except OSError:
                        logger.debug("mcp.stderr_pump read error", exc_info=True)
                        continue
                    if not data:
                        continue
                    text = pending + data.decode("utf-8", errors="replace")
                    *lines, pending = text.split("\n")
                    for line in lines:
                        line = line.strip()
                        if line:
                            server_logger.info("%s", line)
                    while len(pending) > 8192:  # 超长无换行，防积压
                        server_logger.info("%s", pending[:8192])
                        pending = pending[8192:]
            except asyncio.CancelledError:
                pass
            finally:
                tail = pending.strip()
                if tail:
                    server_logger.info("%s", tail)

        self._stderr_pumps[name] = asyncio.ensure_future(_pump())

    def _read_stderr_tail(self, name: str, limit: int = 600) -> str:
        """Best-effort tail of the child process's captured stderr.

        Spawning failures surface as a bare "Connection closed" without any
        hint of WHY the child died; the stderr capture usually holds the
        actual error (old node version, missing module, readonly db, ...).
        """
        capture = self._stderr_files.get(name)
        if capture is None:
            return ""
        try:
            pos = capture.tell()
            capture.seek(0)
            text = capture.read() or ""
            capture.seek(pos)
        except Exception:
            return ""
        text = text.strip()
        if not text:
            return ""
        tail = text[-limit:].replace("\n", " | ")
        return f" [stderr: {tail}]"

    @staticmethod
    def _failure_reason(exc_type: str, exc: BaseException, stderr_tail: str) -> str:
        reason = f"{exc_type}: {exc}"
        if stderr_tail:
            reason = (reason + stderr_tail)[:900]
        return reason

    async def _connect_one(self, name: str, config: McpServerConfig) -> None:
        async with self._get_lock(name):
            self._stderr_buffers.setdefault(name, deque(maxlen=_STDERR_BUFFER_LINES))

            # 专家包分发的连接器配置常带 "<在本地填入 EHR FHIR 基础 URL>"
            # 这类模板占位符。直接 spawn 会让每次启动都刷 "Connection closed"。
            # 因此在 spawn 之前识别占位符并把该连接器标记为 disabled——
            # a clean, expected state, not a failure. Deleting the expert
            # config would be wrong (breaks users who fill the values).
            for key, raw_value in config.env.items():
                if _is_unfilled_placeholder(raw_value):
                    self._servers[name] = ServerStatus(
                        name=name,
                        status="disabled",
                        reason=(
                            f"环境变量 {key!r} 仍为未填写占位符——请在专家包配置中填写后再启用"
                        ),
                    )
                    logger.info(
                        "MCP server %r disabled: env %r is an unfilled placeholder",
                        name,
                        key,
                    )
                    return

            resolved_env: dict[str, str] = {}
            for key, raw_value in config.env.items():
                resolved, _status = _substitute_env_placeholder(raw_value)
                if resolved is None:
                    self._servers[name] = ServerStatus(
                        name=name,
                        status="failed",
                        reason=f"{key!r} 引用的环境变量未设置",
                    )
                    self._warn_failed(
                        name,
                        "MCP server %r failed: env var referenced in %r is not set",
                        name,
                        key,
                    )
                    return
                resolved_env[key] = resolved

            resolved_headers: dict[str, str] = {}
            for key, raw_value in config.headers.items():
                resolved, _status = _substitute_env_placeholder(raw_value)
                if resolved is None:
                    self._servers[name] = ServerStatus(
                        name=name,
                        status="failed",
                        reason=f"请求头 {key!r} 引用的环境变量未设置",
                    )
                    self._warn_failed(
                        name,
                        "MCP server %r failed: env var referenced in header %r is not set",
                        name,
                        key,
                    )
                    return
                resolved_headers[key] = resolved

            resolved_args: list[str] = []
            for idx, raw_value in enumerate(config.args):
                resolved, _status = _substitute_env_placeholder(raw_value)
                if resolved is None:
                    self._servers[name] = ServerStatus(
                        name=name,
                        status="failed",
                        reason=f"args[{idx}] 引用的环境变量未设置",
                    )
                    self._warn_failed(
                        name,
                        "MCP server %r failed: env var referenced in args[%d] is not set",
                        name,
                        idx,
                    )
                    return
                resolved_args.append(resolved)

            if config.transport == "stdio":
                # 为自建 server 注入日志目录与 logkit 路径（第三方 server 会忽略这些变量）。
                # PRISMCLAW_LOG_DIR=off（如容器）时客户端不落盘，server 侧同样跳过保持一致。
                from pathlib import Path as _Path

                from prismclaw.infra.logging_setup import _resolve_log_dir, sanitize_mcp_log_name
                from prismclaw.infra.paths import resolve_project_root

                if _resolve_log_dir() is not None:
                    safe_name = sanitize_mcp_log_name(name)
                    project_root = resolve_project_root()
                    resolved_env.setdefault(
                        "PRISMCLAW_MCP_SERVER_LOG_DIR",
                        str(project_root / "logs" / f"mcp_server_{safe_name}"),
                    )
                    resolved_env.setdefault(
                        "PRISMCLAW_INFRA_PATH",
                        # resolve() 只做路径规范化，不触盘：无需进线程池。
                        str(_Path(__file__).resolve().parents[2] / "infra"),  # noqa: ASYNC240
                    )
                # runtime 卷：MCP SDK 的 stdio 子进程只继承
                # HOME/LOGNAME/PATH/SHELL/TERM/USER 六个白名单变量，技能安装的
                # Python 包与 node_modules 不在默认搜索路径上。容器部署里
                # 这两个变量由镜像 ENV 提供，宿主机部署则依赖这里注入。
                try:
                    from prismclaw.infra.runtime_root import resolve_runtime_root

                    runtime_root = resolve_runtime_root()
                    resolved_env.setdefault("PRISMCLAW_RUNTIME_ROOT", str(runtime_root))
                    skill_runtime = runtime_root / "skills" / "_default"
                    site_packages = skill_runtime / "site-packages"
                    if site_packages.is_dir():
                        existing = resolved_env.get("PYTHONPATH", "")
                        resolved_env["PYTHONPATH"] = (
                            f"{site_packages}:{existing}" if existing else str(site_packages)
                        )
                    node_modules = skill_runtime / "node_modules"
                    if node_modules.is_dir():
                        existing = resolved_env.get("NODE_PATH", "")
                        resolved_env["NODE_PATH"] = (
                            f"{node_modules}:{existing}" if existing else str(node_modules)
                        )
                except Exception as e:
                    logger.debug("Failed to inject runtime paths into MCP server %r: %s", name, e)
                # 工作区根：MCP server 侧的路径沙箱（所有工具的路径参数必须 resolve 后在
                # 该根下），防止 agent 传 /etc/passwd、~/.ssh/id_rsa 等任意物理路径。
                try:
                    from prismclaw.infra.settings import load_settings

                    resolved_env.setdefault(
                        "PRISMCLAW_WORKSPACES_BASE",
                        # expanduser() 只是字符串替换 ~，不做 IO。
                        str(_Path(load_settings().workspaces.default).expanduser()),  # noqa: ASYNC240
                    )
                except Exception as e:
                    # MCP server 路径沙箱依赖此变量；缺失会导致所有文件操作被拒——
                    # 打出 warning 便于回溯，server 侧的 fail-fast 守卫会给出更明确的拒绝消息。
                    logging.warning(
                        (
                            "Failed to inject PRISMCLAW_WORKSPACES_BASE into MCP server "
                            "%r: %s — path sandbox will reject all file operations"
                        ),
                        name,
                        e,
                    )

            server_params = self._build_server_params(
                name=name,
                config=config,
                resolved_env=resolved_env,
                resolved_headers=resolved_headers,
                resolved_args=resolved_args,
            )
            if server_params is None:
                return
            if config.transport == "stdio":
                logger.info(
                    "MCP stdio spawn %r: command=%r args=%r env_keys=%s",
                    name,
                    config.command,
                    resolved_args,
                    sorted(resolved_env.keys()) if resolved_env else "(default)",
                )

            if (
                config.transport == "stdio"
                and config.sandbox.enabled
                and isinstance(server_params, StdioServerParameters)
            ):
                if self._sandbox_policy is None:
                    self._servers[name] = ServerStatus(
                        name=name,
                        status="failed",
                        reason=(
                            "sandbox.enabled=true 但当前没有可用的沙箱策略；"
                            "请确保 sandbox.enforce=True 且已安装 bwrap"
                            "（apt install bubblewrap），或设置 'sandbox.enabled': false"
                        ),
                    )
                    logger.error(
                        (
                            "MCP server %r marked failed: sandbox.enabled=true "
                            "but no sandbox policy available"
                        ),
                        name,
                    )
                    return
                try:
                    server_params = self._sandbox_policy.wrap_mcp_stdio(
                        server_params,
                        server_name=name,
                        sandbox_config={
                            "filesystem": config.sandbox.filesystem,
                            "network": config.sandbox.network,
                            "env_allowlist": config.sandbox.env_allowlist,
                        },
                    )
                except Exception as exc:
                    self._servers[name] = ServerStatus(
                        name=name,
                        status="failed",
                        reason=f"sandbox-config: {type(exc).__name__}: {exc}",
                    )
                    self._warn_failed(
                        name, "MCP server %r failed during sandbox wrap_mcp_stdio", name
                    )
                    return

            # HTTP 系传输（sse / streamable-http / http）不再外套 asyncio.timeout：
            # 超时由 SDK 的请求参数自带（Sse/StreamableHttpParameters 的 timeout 与
            # sse_read_timeout）。外套 asyncio.timeout 会在超时时取消当前 task，而
            # SDK 内部的 anyio cancel scope 不允许跨 task 退出，实测抛
            # "Attempted to exit cancel scope in a different task" / CancelledError，
            # 并把这次取消泄漏给宿主 task（supervisor），连带打死后续重连。
            # stdio 仍保留外层超时：拉起子进程没有 SDK 侧超时可依赖。
            connect_deadline = (
                asyncio.timeout(config.connect_timeout_seconds)
                if config.transport == "stdio"
                else nullcontext()
            )
            try:
                async with connect_deadline:
                    errlog_file = self._open_stderr_capture(name)
                    # 进程一 spawn 即开始 pump：连接期间的 stderr（含崩溃堆栈）
                    # 全程进入 logs/mcp_<name>/log.log，而不是只靠失败时读尾巴
                    self._start_stderr_pump(name, errlog_file)
                    token_file = _STDIO_ERRLOG_FILE.set(errlog_file)
                    try:
                        if config.transport != "stdio" and config.url:
                            await self._probe_http_endpoint(
                                config.url, config.connect_timeout_seconds
                            )
                        session = await self._group.connect_to_server(server_params)
                    finally:
                        _STDIO_ERRLOG_FILE.reset(token_file)
            except TimeoutError:
                self._servers[name] = ServerStatus(
                    name=name,
                    status="failed",
                    reason=f"connect timeout ({config.connect_timeout_seconds}s)",
                    retryable=True,
                )
                self._warn_failed(
                    name,
                    "MCP server %r failed: connect timeout (%ss)",
                    name,
                    config.connect_timeout_seconds,
                )
                return
            except MCPError as exc:
                err_msg = exc.error.message if hasattr(exc, "error") else str(exc)
                if "already" in err_msg.lower() and "exist" in err_msg.lower():
                    self._servers[name] = ServerStatus(
                        name=name,
                        status="failed",
                        reason=("工具名冲突：另一个已连接的服务已提供至少一个同名远程工具"),
                    )
                else:
                    stderr_tail = self._read_stderr_tail(name)
                    self._servers[name] = ServerStatus(
                        name=name,
                        status="failed",
                        reason=self._failure_reason("MCPError", exc, stderr_tail),
                        retryable=True,
                    )
                self._warn_failed(
                    name, "MCP server %r failed: %s%s", name, err_msg, self._read_stderr_tail(name)
                )
                return
            except FileNotFoundError as exc:
                # 命令本身不存在：等到下一次启动也不会自己出现，不重试。
                stderr_tail = self._read_stderr_tail(name)
                self._servers[name] = ServerStatus(
                    name=name,
                    status="failed",
                    reason=self._failure_reason(type(exc).__name__, exc, stderr_tail),
                )
                self._warn_failed(
                    name,
                    "MCP server %r failed: %s: %s%s",
                    name,
                    type(exc).__name__,
                    exc,
                    stderr_tail,
                )
                return
            except (
                anyio.ClosedResourceError,
                anyio.BrokenResourceError,
                ConnectionError,
                OSError,
            ) as exc:
                # 传输层失败（HTTP 连接被拒、stdio 进程立刻退出…）：对端很可能只是还没起来。
                stderr_tail = self._read_stderr_tail(name)
                self._servers[name] = ServerStatus(
                    name=name,
                    status="failed",
                    reason=self._failure_reason(type(exc).__name__, exc, stderr_tail),
                    retryable=True,
                )
                self._warn_failed(
                    name,
                    "MCP server %r failed: %s: %s%s",
                    name,
                    type(exc).__name__,
                    exc,
                    stderr_tail,
                )
                return
            except asyncio.CancelledError:
                # 超时 / 内层 anyio cancel scope 的竞态会把取消抛到这里（实测连接
                # 一个不响应的 HTTP 端点时会发生）。只有关停时的取消才是真取消；
                # 其余按「握手前连接失败」处理，否则它就是脱出 connect_all 的洞。
                if self._shutdown_requested.is_set():
                    raise
                # 这次取消来自 SDK 内层 anyio cancel scope（它的 scope 在另一个
                # task 里退出失败，取消就留在当前 task 上）。不清掉的话，宿主
                # task 之后的每个 await 都会被同一个取消打死（实测：supervisor
                # 收不到后续命令，重连也跑不起来）。
                current_task = asyncio.current_task()
                if current_task is not None:
                    while current_task.cancelling():
                        current_task.uncancel()
                stderr_tail = self._read_stderr_tail(name)
                cancel_exc = asyncio.CancelledError("连接在握手完成前被取消")
                self._servers[name] = ServerStatus(
                    name=name,
                    status="failed",
                    reason=self._failure_reason("CancelledError", cancel_exc, stderr_tail),
                    retryable=True,
                )
                self._warn_failed(
                    name, "MCP server %r failed: cancelled before handshake%s", name, stderr_tail
                )
                return
            except Exception as exc:
                stderr_tail = self._read_stderr_tail(name)
                self._servers[name] = ServerStatus(
                    name=name,
                    status="failed",
                    reason=self._failure_reason(type(exc).__name__, exc, stderr_tail),
                    retryable=True,
                )
                self._warn_failed(
                    name,
                    "MCP server %r failed: %s: %s%s",
                    name,
                    type(exc).__name__,
                    exc,
                    stderr_tail,
                )
                return

            adapters = self._build_adapters_for_session(name, config, session)
            self._server_logger(name).info(
                "connected (transport=%s tools=%d)", config.transport, len(adapters)
            )
            self._adapters[name] = adapters
            self._sessions[name] = session
            if self._registry is not None:
                for adapter in adapters:
                    self._registry.register(adapter)
            tool_count = len(adapters)
            self._servers[name] = ServerStatus(
                name=name,
                status="connected",
                tool_count=tool_count,
                last_connect_at=datetime.now(UTC),
            )
            level = logging.WARNING if tool_count == 0 else logging.INFO
            logger.log(
                level,
                "MCP server %r connected: %d tools%s",
                name,
                tool_count,
                "" if tool_count > 0 else " (check server config — server reports zero tools)",
            )

    async def _probe_http_endpoint(self, url: str, timeout_s: float) -> None:
        """HTTP 系传输先探一次 TCP 可达性，再交给 SDK 握手。

        SDK 的 ``streamable_http_client`` 在「连不上」时会撒出
        ``RuntimeError: Attempted to exit cancel scope in a different task``，并把
        这次取消残留在宿主 task 上——实测会打死 supervisor 和后续重连。
        自己先探活，把「服务还没起来」这种最常见的失败挡在 SDK 之外：失败就是
        一条干净的 ``ConnectionRefusedError`` / ``TimeoutError``。
        """
        parsed = urlsplit(url)
        host = parsed.hostname
        if not host:
            return
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        async with asyncio.timeout(timeout_s):
            _reader, writer = await asyncio.open_connection(host, port)
            writer.close()

    # ── 首次连接失败后的后台重连 ──────────────────────────────────────
    def _schedule_reconnect(self, name: str) -> None:
        """给一个「传输层失败」的连接器排后台重连。

        不阻塞 `connect_all` / `ready`：聊天不该被一个还没起来的 MCP 服务拖住启动。
        重连走 `restart_server`，与用户手动重启同一条路径（同一把每服务锁）。
        """
        expected_name = f"mcp:reconnect:{name}"
        if any(task.get_name() == expected_name for task in self._retry_tasks):
            return
        task = asyncio.create_task(
            self._reconnect_with_retries(name), name=f"mcp:reconnect:{name}"
        )
        self._retry_tasks.add(task)
        task.add_done_callback(self._retry_tasks.discard)

    async def _reconnect_with_retries(self, name: str) -> None:
        delay = _CONNECT_RETRY_DELAY_S
        reason = ""
        for attempt in range(1, _CONNECT_RETRY_ATTEMPTS + 1):
            await asyncio.sleep(delay)
            config = self._settings.servers.get(name)
            if config is None or not config.enabled:
                return
            current = self._servers.get(name)
            if current is not None and current.status == "connected":
                return  # 期间已被手动 restart 连上，不再打扰
            logger.warning(
                "MCP server %r reconnect attempt %d/%d",
                name,
                attempt,
                _CONNECT_RETRY_ATTEMPTS,
            )
            try:
                result = await self.restart_server(name)
            except Exception as exc:  # noqa: BLE001 — 单次重连异常不该让整个重连任务炸掉
                logger.warning("MCP server %r reconnect attempt %d raised: %s", name, attempt, exc)
                reason = f"{type(exc).__name__}: {exc}"
            else:
                if result.ok:
                    logger.info(
                        "MCP server %r reconnected on attempt %d (%d tools)",
                        name,
                        attempt,
                        result.tool_count,
                    )
                    return
                reason = result.reason or "unknown"
            delay = min(delay * 2, _CONNECT_RETRY_MAX_DELAY_S)

        current = self._servers.get(name)
        if current is not None and current.status != "connected":
            current.reason = f"{reason}（已自动重连 {_CONNECT_RETRY_ATTEMPTS} 次仍失败）"
        msg = (
            "MCP server %r giving up after %d reconnect attempts: %s"
        )
        logger.error(msg, name, _CONNECT_RETRY_ATTEMPTS, reason)
        try:
            self._server_logger(name).error(msg, name, _CONNECT_RETRY_ATTEMPTS, reason)
        except Exception:
            logger.debug("mcp server logger emit error", exc_info=True)

    def _build_server_params(
        self,
        *,
        name: str,
        config: McpServerConfig,
        resolved_env: dict[str, str],
        resolved_headers: dict[str, str],
        resolved_args: list[str],
    ) -> StdioServerParameters | SseServerParameters | StreamableHttpParameters | None:
        def _resolved(raw: str) -> str:
            # 部署配置里 url/command 也可写 {env:VAR}：与 headers/env/args 同一展开口径。
            if not raw:
                return raw
            resolved, _status = _substitute_env_placeholder(raw)
            return resolved or ""

        if config.transport == "stdio":
            return StdioServerParameters(
                command=_resolved(config.command or ""),
                args=resolved_args,
                env=resolved_env or None,
                # 配置里的相对路径（如 `--directory mcp_servers/x`）以项目根为基准。
                # 不设 cwd 时子进程继承后端进程目录，从 backend/ 启动就会找不到
                # 仓库根下的服务目录并以 `No such file or directory` 直接退出。
                cwd=_resolve_stdio_cwd(),
            )
        if config.transport == "sse":
            return SseServerParameters(
                url=_resolved(config.url or ""),
                headers=resolved_headers or None,
                timeout=config.connect_timeout_seconds,
                sse_read_timeout=config.call_timeout_seconds,
            )
        if config.transport in {"streamable-http", "http"}:
            return StreamableHttpParameters(
                url=_resolved(config.url or ""),
                headers=resolved_headers or None,
                timeout=config.connect_timeout_seconds,
                sse_read_timeout=config.call_timeout_seconds,
                terminate_on_close=True,
            )
        self._servers[name] = ServerStatus(
            name=name,
            status="failed",
            reason=f"unsupported transport: {config.transport}",
        )
        logger.warning("MCP server %r failed: unsupported transport %r", name, config.transport)
        return None

    async def restart_server(self, name: str) -> RestartResult:
        if name not in self._settings.servers:
            return RestartResult(ok=False, reason=f"server {name!r} not configured")
        config = self._settings.servers[name]
        if not config.enabled:
            return RestartResult(ok=False, reason=f"server {name!r} disabled")
        if (
            self._supervisor_task is not None
            and not self._supervisor_task.done()
            and asyncio.current_task() is not self._supervisor_task
        ):
            future: asyncio.Future[RestartResult] = asyncio.get_running_loop().create_future()
            await self._supervisor_commands.put(("restart", name, future))
            return await future
        return await self._restart_server_impl(name)

    async def _restart_server_impl(self, name: str) -> RestartResult:
        config = self._settings.servers[name]
        async with self._get_lock(name):
            old_adapters = list(self._adapters.get(name, []))
            for adapter in old_adapters:
                if self._registry is not None:
                    self._registry.unregister(adapter.name)
            self._adapters[name] = []
            # Evict the old session from the ClientSessionGroup before
            # reconnecting — otherwise the new session's tool registrations
            # collide with the stale ones and restart fails permanently.
            old_session = self._sessions.pop(name, None)
            if old_session is not None:
                try:
                    await self._group.disconnect_from_server(old_session)
                except Exception:
                    logger.debug(
                        "mcp.disconnect_from_server failed for old session on restart name=%s",
                        name,
                        exc_info=True,
                    )

        await self._connect_one(name, config)

        status = self._servers.get(name)
        if status is None or status.status != "connected":
            reason = (status.reason if status else "unknown") or "reconnect failed"
            return RestartResult(ok=False, reason=reason)
        return RestartResult(ok=True, tool_count=status.tool_count)

    async def _handle_server_death(self, name: str) -> None:
        async with self._get_lock(name):
            current = self._servers.get(name)
            if current is None or current.status == "failed":
                return
            adapters = list(self._adapters.get(name, []))
            for adapter in adapters:
                if self._registry is not None:
                    self._registry.unregister(adapter.name)
            self._adapters[name] = []
            # Evict the dead session from the ClientSessionGroup too — its
            # internal _tools/_tool_to_session tables keep tool-name entries
            # owned by the dead session, and a later restart would hit the
            # "tool name collision" branch in _connect_one (making the server
            # permanently unrecoverable).
            dead_session = self._sessions.pop(name, None)
            if dead_session is not None:
                try:
                    await self._group.disconnect_from_server(dead_session)
                except Exception:
                    # Session may already be torn down mid-crash; eviction is
                    # best-effort but must not block the failed-marking path.
                    logger.debug(
                        "mcp.disconnect_from_server failed for dead session name=%s",
                        name,
                        exc_info=True,
                    )
            self._servers[name] = ServerStatus(
                name=name,
                status="failed",
                reason="server died mid-call",
                last_connect_at=current.last_connect_at,
            )
            self.note_tool_result(
                name,
                tool_name="<server>",
                outcome="server_dead",
                detail="server died mid-call",
            )
            logger.warning("mcp.server_died name=%s", name)
