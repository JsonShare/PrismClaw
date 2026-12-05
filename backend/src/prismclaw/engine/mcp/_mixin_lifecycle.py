"""Auto-extracted Mixin from client_manager.py — DO NOT edit method signatures."""

from __future__ import annotations

import asyncio
import logging

from prismclaw.engine.mcp._mcp_base import _MCPBackendBase
from prismclaw.engine.mcp._types import (
    _CONNECT_RETRY_ATTEMPTS,
    _TOOL_COUNT_WARN_THRESHOLD,
)

logger = logging.getLogger(__name__)


class LifecycleMixin(_MCPBackendBase):
    def start_background(self) -> str | None:
        if not self._settings.enabled:
            self.ready.set()
            return None
        self._require_sandbox_policy()
        if self._supervisor_task is not None and not self._supervisor_task.done():
            return self._supervisor_task_id or "local-supervisor"
        try:
            self._loop = asyncio.get_running_loop()
            self._shutdown_requested = asyncio.Event()
            self._supervisor_commands = asyncio.Queue()
            task = asyncio.create_task(self._run_supervisor(), name="mcp:supervisor")
        except Exception as exc:
            logger.error(
                "mcp.start_background.skipped reason=%s details=%s",
                type(exc).__name__,
                exc,
            )
            self.ready.set()
            return None
        self._supervisor_task = task
        task_id = f"local-supervisor-{id(task)}"
        self._supervisor_task_id = task_id
        return task_id

    async def connect_all(self) -> None:
        if not self._settings.enabled:
            self.ready.set()
            return
        self._require_sandbox_policy()
        try:
            # 串行是必需的：ClientSessionGroup._aggregate_components 先检查
            # 工具重名、再写共享字典，两步之间隔着 await。并发时两个 server
            # 若提供同名工具，检查会同时通过并在 update 时静默互相覆盖。
            for name, config in self._enabled_servers():
                try:
                    await self._connect_one(name, config)
                except Exception:
                    logger.exception("MCP server %r connect_all raised unexpectedly", name)
            self._log_startup_summary()
            self._schedule_failed_reconnects()
        except Exception:
            logger.exception("MCP connect_all crashed unexpectedly; marking ready anyway")
        finally:
            self.ready.set()

    def _schedule_failed_reconnects(self) -> None:
        """启动时连接失败、且失败发生在传输层的连接器，排后台重连。

        配置层错误（缺环境变量、命令不存在、工具重名）不重试——重试也不会变。
        """
        for name, status in self._servers.items():
            if status.status != "failed" or not status.retryable:
                continue
            logger.warning(
                "MCP server %r failed at startup (%s); scheduling %d reconnect attempts",
                name,
                status.reason or "unknown",
                _CONNECT_RETRY_ATTEMPTS,
            )
            self._schedule_reconnect(name)

    async def _run_supervisor(self) -> None:
        try:
            await self.connect_all()
            while True:
                command, server_name, future = await self._supervisor_commands.get()
                if command == "shutdown":
                    break
                if command == "restart":
                    try:
                        result = await self._restart_server_impl(server_name)
                    except Exception as exc:
                        if future is not None and not future.done():
                            future.set_exception(exc)
                    else:
                        if future is not None and not future.done():
                            future.set_result(result)
        finally:
            try:
                await self._group.__aexit__(None, None, None)
            except Exception:
                logger.debug("mcp.supervisor group close error", exc_info=True)

    def _log_startup_summary(self) -> None:
        summary = self.connection_summary()
        level = (
            logging.WARNING if summary.total_tools > _TOOL_COUNT_WARN_THRESHOLD else logging.INFO
        )
        logger.log(
            level,
            "MCP startup summary: connected=%d failed=%d disabled=%d total_tools=%d",
            summary.n_connected,
            summary.n_failed,
            summary.n_disabled,
            summary.total_tools,
        )
        if summary.total_tools > _TOOL_COUNT_WARN_THRESHOLD:
            logger.warning(
                "MCP registered %d tools across %d connected servers; this may "
                "consume significant prompt budget. Consider disabling unused "
                "servers via 'enabled: false'.",
                summary.total_tools,
                summary.n_connected,
            )

    def is_ready(self) -> bool:
        return self.ready.is_set()

    async def wait_ready(self) -> None:
        """Await until every configured server reaches a terminal state.

        Mirrors :attr:`ready`; exists so callers can depend on a protocol
        method instead of reaching into the event attribute.
        """
        await self.ready.wait()

    async def shutdown(self) -> None:
        # 后台重连可能正卡在等待 supervisor 的 future 上，先取消，避免关停被拖住。
        for retry_task in list(self._retry_tasks):
            retry_task.cancel()
        self._retry_tasks.clear()
        for name in list(self._stderr_pumps):
            try:
                self._stop_stderr_pump(name)
            except Exception:
                logger.debug("mcp.stderr_pump shutdown cancel error", exc_info=True)
        self._stderr_pumps.clear()
        for capture in self._stderr_files.values():
            try:
                path = getattr(capture, "name", None)
                capture.close()
                if path and not isinstance(path, int):
                    from pathlib import Path

                    Path(path).unlink(missing_ok=True)  # noqa: ASYNC240 - 关闭期一次性清理
            except Exception:
                logger.debug("mcp.stderr_capture shutdown close error", exc_info=True)
        self._stderr_files.clear()
        if self._supervisor_task is not None:
            try:
                self._shutdown_requested.set()
                self._supervisor_commands.put_nowait(("shutdown", "", None))
                if not self.ready.is_set():
                    self._supervisor_task.cancel()
                await self._supervisor_task
            except BaseException:
                logger.debug("mcp.shutdown supervisor cancel error", exc_info=True)
            finally:
                self._supervisor_task = None
                self._supervisor_task_id = None
            return
        try:
            await self._group.__aexit__(None, None, None)
        except Exception:
            logger.debug("mcp.shutdown group close error", exc_info=True)
