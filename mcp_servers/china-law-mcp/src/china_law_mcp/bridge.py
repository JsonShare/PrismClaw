"""streamable-http 传输：把 vendored stdio server 代理成可独立部署的容器服务。

vendor 的 ``mcp_server.py`` 只会读写 stdin/stdout（裸 JSON-RPC），容器之间只能走
HTTP，所以这里用 mcp SDK 的 lowlevel ``Server`` 做一层协议转发：

    uvicorn ── streamable-http ──> 本模块 ── stdio ──> python -m china_law_mcp

子进程跑的是同一个包（默认 stdio 分支），因此语料路径校验、GLOBAL_LAW_ROOT
注入等逻辑全部复用 ``official.launch()``，本模块不重复实现。tools 列表与调用
结果原样透传，不做改名或过滤。

启动方式与 web-search-mcp 保持同一规范：

    python -m china_law_mcp --transport http --host 0.0.0.0 --port 9003
"""

from __future__ import annotations

import contextlib
import hmac
import logging
import os
import sys
from collections.abc import AsyncIterator
from typing import Any

import uvicorn
from mcp import types
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.server.context import ServerRequestContext
from mcp.server.lowlevel import Server
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

logger = logging.getLogger("china_law_mcp.bridge")

TOKEN_HEADER = "x-clm-token"
"""共享 token 的请求头。仅在配置了 CLM_TOKEN 时校验（该服务只读、且只在内网）。"""

_EXEMPT_PATHS = {"/health", "/"}


@contextlib.asynccontextmanager
async def _upstream(_server: Server[ClientSession]) -> AsyncIterator[ClientSession]:
    """lifespan：拉起 stdio 子进程并完成 MCP 初始化，会话在整个 app 生命周期内复用。"""
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "china_law_mcp"],
        # 必须显式传环境变量：mcp SDK 在建子进程时若不传 env，只会带一份
        # 精简白名单（PATH/HOME 等），CLM_GLOBAL_LAW_ROOT 这类自定义变量会被丢掉，
        # 子进程随即回落到默认语料路径并因「没有可用的 global-law 克隆」退出，
        # 上层表现只是 initialize 时 "Connection closed"，极难定位。
        env=dict(os.environ),
    )
    # errlog 显式指向 stderr：子进程的报错（语料缺失、vendor 导入失败）否则会被吞掉。
    async with stdio_client(params, errlog=sys.stderr) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            logger.info("upstream stdio server initialized")
            yield session


async def _list_tools(
    ctx: ServerRequestContext[ClientSession, Any],
    _params: types.PaginatedRequestParams | None,
) -> types.ListToolsResult:
    return await ctx.lifespan_context.list_tools()


async def _call_tool(
    ctx: ServerRequestContext[ClientSession, Any],
    params: types.CallToolRequestParams,
) -> types.CallToolResult:
    return await ctx.lifespan_context.call_tool(params.name, params.arguments or {})


async def _health(_request: Request) -> JSONResponse:
    return JSONResponse({"status": "ok", "service": "china-law-mcp"})


class _TokenAuthMiddleware(BaseHTTPMiddleware):
    """静态共享 token；/health 免鉴权（容器 HEALTHCHECK 要用）。"""

    def __init__(self, app, token: str) -> None:
        super().__init__(app)
        self._token = token

    async def dispatch(self, request: Request, call_next):
        if request.url.path in _EXEMPT_PATHS:
            return await call_next(request)
        provided = request.headers.get(TOKEN_HEADER, "")
        if not hmac.compare_digest(provided, self._token):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        return await call_next(request)


def build_http_app(token: str = "", version: str = "") -> Starlette:
    """ASGI app：lowlevel Server 的 /mcp 端点 + 免鉴权的 /health。"""
    server: Server[ClientSession] = Server(
        "china-law-mcp",
        version=version,
        lifespan=_upstream,
        on_list_tools=_list_tools,
        on_call_tool=_call_tool,
    )
    # 与 web-search-mcp 同因：服务在 compose 内以服务名被访问，Host 不在
    # 127.0.0.1 白名单内会让 DNS rebinding 保护返回 421，直接拒绝所有 POST /mcp。
    # 本服务不面向浏览器，故显式关闭。
    app = server.streamable_http_app(
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
        custom_starlette_routes=[Route("/health", _health, methods=["GET"])],
    )
    if token:
        app.add_middleware(_TokenAuthMiddleware, token=token)
    return app


def serve(host: str, port: int, token: str = "", version: str = "") -> None:
    uvicorn.run(build_http_app(token=token, version=version), host=host, port=port, log_level="info")
