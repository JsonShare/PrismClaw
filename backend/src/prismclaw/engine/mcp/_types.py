from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

_STDERR_BUFFER_LINES = 200
_TOOL_COUNT_WARN_THRESHOLD = 100

# 首次连接失败后的后台重连：间隔指数退避（3s → 6s → 12s），用完次数就放弃。
# HTTP 传输的服务常常比后端晚启动（本地手工起、容器滚动更新），一次性失败即
# 永久 failed 会让该连接器整轮进程生命周期都不可用。
_CONNECT_RETRY_ATTEMPTS = 3
_CONNECT_RETRY_DELAY_S = 3.0
_CONNECT_RETRY_MAX_DELAY_S = 30.0

ServerStatusLiteral = Literal["connected", "failed", "disabled", "pending"]


@dataclass
class MCPRuntimeTelemetry:
    server_read_only: bool = False
    total_tool_calls: int = 0
    total_denied_calls: int = 0
    total_failed_calls: int = 0
    total_timed_out_calls: int = 0
    last_tool_name: str | None = None
    last_tool_call_at: datetime | None = None
    last_tool_decision_at: datetime | None = None
    last_tool_decision: Literal["approved", "denied"] | None = None
    last_tool_decision_reason: str | None = None
    last_tool_success_at: datetime | None = None
    last_tool_failure_at: datetime | None = None
    last_tool_error: str | None = None


@dataclass
class ServerStatus:
    name: str
    status: ServerStatusLiteral
    tool_count: int = 0
    last_connect_at: datetime | None = None
    reason: str | None = None
    runtime: MCPRuntimeTelemetry | None = None
    # True = 失败发生在传输层（超时 / 连接被拒 / 对端未就绪），值得按间隔重试；
    # False = 配置层错误（缺环境变量、命令不存在、工具重名），重试没有意义。
    retryable: bool = False


@dataclass
class RestartResult:
    ok: bool
    tool_count: int = 0
    reason: str | None = None


@dataclass
class ConnectionSummary:
    n_connected: int = 0
    n_failed: int = 0
    n_pending: int = 0
    n_disabled: int = 0
    total_tools: int = 0


type _SupervisorCommand = tuple[str, str, asyncio.Future[RestartResult] | None]
