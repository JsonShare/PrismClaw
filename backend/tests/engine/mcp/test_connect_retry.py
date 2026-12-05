"""启动连接失败后的后台重连：成功即停、用满次数即放弃并留错误日志。"""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace

import pytest

from prismclaw.engine.mcp import _mixin_connection as conn_mod
from prismclaw.engine.mcp._types import (
    _CONNECT_RETRY_ATTEMPTS,
    RestartResult,
    ServerStatus,
)
from prismclaw.engine.mcp.client_manager import MCPClientManager
from prismclaw.engine.mcp.settings import McpServerConfig


def _manager(status: ServerStatus) -> MCPClientManager:
    """只装重连路径要用的属性：不跑 __init__，避免拉起真实 SDK 会话。"""
    mgr = MCPClientManager.__new__(MCPClientManager)
    mgr._servers = {status.name: status}
    mgr._settings = SimpleNamespace(servers={status.name: SimpleNamespace(enabled=True)})
    mgr._retry_tasks = set()
    mgr._server_logger = lambda _name: logging.getLogger("test.mcp.server")  # type: ignore[method-assign]
    return mgr


@pytest.fixture(autouse=True)
def _no_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    """把退避间隔压成 0：测的是次数与终止条件，不是真实等待。"""
    monkeypatch.setattr(conn_mod, "_CONNECT_RETRY_DELAY_S", 0)
    monkeypatch.setattr(conn_mod, "_CONNECT_RETRY_MAX_DELAY_S", 0)


async def test_schedule_reconnect_dedupes_by_task_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mgr = _manager(ServerStatus(name="law", status="failed", retryable=True))

    async def noop(_name: str) -> None:
        return None

    monkeypatch.setattr(mgr, "_reconnect_with_retries", noop)  # type: ignore[method-assign]
    mgr._schedule_reconnect("law")
    mgr._schedule_reconnect("law")

    assert len(mgr._retry_tasks) == 1
    assert next(iter(mgr._retry_tasks)).get_name() == "mcp:reconnect:law"
    await asyncio.gather(*mgr._retry_tasks)


async def test_reconnect_stops_after_first_success() -> None:
    mgr = _manager(ServerStatus(name="law", status="failed", retryable=True))
    calls: list[str] = []

    async def fake_restart(name: str) -> RestartResult:
        calls.append(name)
        if len(calls) < 2:
            return RestartResult(ok=False, reason="ConnectError: connection refused")
        mgr._servers[name] = ServerStatus(name=name, status="connected", tool_count=18)
        return RestartResult(ok=True, tool_count=18)

    mgr.restart_server = fake_restart  # type: ignore[method-assign]

    await mgr._reconnect_with_retries("law")

    assert calls == ["law", "law"]
    assert mgr._servers["law"].status == "connected"


async def test_reconnect_gives_up_and_logs_error(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.ERROR, logger="prismclaw.engine.mcp._mixin_connection")
    caplog.set_level(logging.ERROR, logger="test.mcp.server")
    mgr = _manager(ServerStatus(name="law", status="failed", retryable=True))
    calls: list[str] = []

    async def fake_restart(name: str) -> RestartResult:
        calls.append(name)
        return RestartResult(ok=False, reason="ConnectError: connection refused")

    mgr.restart_server = fake_restart  # type: ignore[method-assign]

    await mgr._reconnect_with_retries("law")

    assert len(calls) == _CONNECT_RETRY_ATTEMPTS
    assert "giving up after" in caplog.text
    reason = mgr._servers["law"].reason or ""
    assert "已自动重连" in reason and "connection refused" in reason
    assert mgr._servers["law"].status == "failed"


async def test_restart_exception_counts_as_failed_attempt() -> None:
    mgr = _manager(ServerStatus(name="law", status="failed", retryable=True))
    calls: list[str] = []

    async def boom(name: str) -> RestartResult:
        calls.append(name)
        raise RuntimeError("supervisor unavailable")

    mgr.restart_server = boom  # type: ignore[method-assign]

    await mgr._reconnect_with_retries("law")

    assert len(calls) == _CONNECT_RETRY_ATTEMPTS
    assert "supervisor unavailable" in (mgr._servers["law"].reason or "")


async def test_only_retryable_failures_are_scheduled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mgr = _manager(ServerStatus(name="law", status="failed", retryable=True))
    mgr._servers["bad"] = ServerStatus(name="bad", status="failed", retryable=False)
    scheduled: list[str] = []
    monkeypatch.setattr(mgr, "_schedule_reconnect", scheduled.append)  # type: ignore[arg-type]

    mgr._schedule_failed_reconnects()

    assert scheduled == ["law"]


async def test_http_connect_failure_is_marked_retryable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """HTTP 对端没起来 → 传输层失败，必须被标成可重试并发起重连。"""
    mgr = _manager(ServerStatus(name="law", status="pending"))
    mgr._locks = {}
    mgr._stderr_buffers = {}
    mgr._stderr_files = {}
    mgr._stderr_pumps = {}
    mgr._adapters = {}
    mgr._sessions = {}
    mgr._registry = None

    class _DeadGroup:
        async def connect_to_server(self, _params: object) -> None:
            raise ConnectionError("All connection attempts failed")

    mgr._group = _DeadGroup()
    monkeypatch.setattr(mgr, "_open_stderr_capture", lambda _name: None)  # type: ignore[arg-type]
    monkeypatch.setattr(mgr, "_start_stderr_pump", lambda *a: None)  # type: ignore[arg-type]
    scheduled: list[str] = []
    monkeypatch.setattr(mgr, "_schedule_reconnect", scheduled.append)  # type: ignore[arg-type]

    # 探活先失败：真实场景就是服务没起来，SDK 的握手根本不该被调用。
    async def _refused(_url: str, _timeout: float) -> None:
        raise ConnectionRefusedError(61, "Connect call failed", ("127.0.0.1", 9003))

    monkeypatch.setattr(mgr, "_probe_http_endpoint", _refused)  # type: ignore[arg-type]

    config = McpServerConfig(
        transport="streamable-http",
        url="http://127.0.0.1:9003/mcp",
        connect_timeout_seconds=3.0,
    )
    await mgr._connect_one("law", config)

    status = mgr._servers["law"]
    assert status.status == "failed"
    assert status.retryable is True
    assert "ConnectionRefusedError" in (status.reason or "")

    mgr._schedule_failed_reconnects()
    assert scheduled == ["law"]
