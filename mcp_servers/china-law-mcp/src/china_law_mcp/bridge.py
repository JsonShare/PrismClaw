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
from pathlib import Path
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

from .upstream import UpstreamPool

logger = logging.getLogger("china_law_mcp.bridge")

TOKEN_HEADER = "Authorization"
"""共享 token 的请求头。仅在配置了 CLM_TOKEN 时校验（该服务只读、且只在内网）。"""

_EXEMPT_PATHS = {"/health", "/", "/stats"}


@contextlib.asynccontextmanager
async def _upstream_session() -> AsyncIterator[ClientSession]:
    """拉起一个 stdio 子进程并完成 MCP 初始化；连接断开时由上下文清理。"""
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "china_law_mcp"],
        # 必须显式传环境变量：mcp SDK 在建子进程时若不传 env，只会带一份
        # 精简白名单（PATH/HOME 等），CLM_GLOBAL_LAW_ROOT 这类自定义变量会被丢掉，
        # 子进程随即回落到默认语料路径并因「没有可用的 global-law 克隆」退出，
        # 上层表现只是 initialize 时 "Connection closed"，极难定位。
        env=dict(os.environ),
    )
    # 子进程也走 __main__ 的 _install_file_logging()。若不改目录，父子两个进程会
    # 同时写同一个 log.log（RotatingFileHandler 各自持有文件句柄，跨天/超大小滚动
    # 时互相踩踏）。给子进程单独一个子目录，保持两份日志都完整。
    _log_dir = (params.env or {}).get("PRISMCLAW_MCP_SERVER_LOG_DIR", "").strip()
    if _log_dir:
        params.env["PRISMCLAW_MCP_SERVER_LOG_DIR"] = str(Path(_log_dir) / "upstream")
    # 子进程 stderr 必须落在一个**真实文件**上：stdio_client 会对 errlog 调
    # fileno() 给子进程建 stderr 管道，传 TextIO 替身会直接 OSError。
    # 落盘文件名用 upstream.stderr.log，与 log.log 同目录；父进程不再读它，
    # 需要历史时直接看这个文件即可。
    errlog_path = Path(_log_dir) / "upstream.stderr.log" if _log_dir else None
    errlog: Any = sys.stderr
    errlog_handle = None
    if errlog_path is not None:
        errlog_path.parent.mkdir(parents=True, exist_ok=True)
        errlog_handle = open(errlog_path, "a", encoding="utf-8", buffering=1)  # noqa: SIM115
        errlog = errlog_handle
    try:
        async with (
            stdio_client(params, errlog=errlog) as (read, write),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            logger.info("upstream stdio server initialized")
            yield session
    finally:
        if errlog_handle is not None:
            with contextlib.suppress(Exception):
                errlog_handle.close()


async def _list_tools(
    ctx: ServerRequestContext[UpstreamPool, Any],
    _params: types.PaginatedRequestParams | None,
) -> types.ListToolsResult:
    return await ctx.lifespan_context.list_tools()


async def _call_tool(
    ctx: ServerRequestContext[UpstreamPool, Any],
    params: types.CallToolRequestParams,
) -> types.CallToolResult:
    return await ctx.lifespan_context.call_tool(params.name, params.arguments or {})


async def _health(_request: Request) -> JSONResponse:
    return JSONResponse({"status": "ok", "service": "china-law-mcp"})


def _index_db() -> Path | None:
    """全文索引路径：`<acts_root>/../law-fts/law-fts.db`，与 `official.py` 同一推导。

    语料根走 `Settings.acts_path`（`CLM_ACTS_ROOT` 或默认
    `~/.prismclaw/database/china-law`），不能只读环境变量——未显式设置时
    环境变量为空，会误判成「索引不存在」。
    """
    from .config import Settings  # noqa: PLC0415

    acts = Settings().acts_path
    if acts is None:
        return None
    db = acts.parent / "law-fts" / "law-fts.db"
    return db if db.is_file() else None


async def _stats(_request: Request) -> JSONResponse:
    """语料规模：各顶层目录的条文文件数与总数。

    给业务域的「收录范围」条提供真实数字。**不编造**：索引不可用时返回
    `available: false`，前端据此只显示目录名、不显示数量。

    为什么走 HTTP 而不是 MCP 工具：这是元数据查询，不是检索；注册成 MCP
    工具要改 vendor 的 TOOLS 表（vendor 零改动约束），而本模块是我们自己的
    代码，加一个只读端点更干净。
    """
    db = _index_db()
    if db is None:
        return JSONResponse({"available": False, "reason": "index_missing"})
    try:
        from .index.store import Store  # noqa: PLC0415

        store = Store(db, read_only=True)
        try:
            counts = store.cached_dir_counts()
            total = store.file_count()
            head = store.get_state("head") or ""
        finally:
            store.close()
    except Exception as exc:  # noqa: BLE001 — 统计失败不能影响检索
        logger.warning("stats failed: %s", exc)
        return JSONResponse({"available": False, "reason": "index_error"})
    return JSONResponse(
        {
            "available": True,
            "total_files": total,
            "dir_counts": counts,
            "head": head,
        }
    )


class _TokenAuthMiddleware(BaseHTTPMiddleware):
    """静态共享 token；/health 免鉴权（容器 HEALTHCHECK 要用）。"""

    def __init__(self, app, token: str) -> None:
        super().__init__(app)
        self._token = token

    async def dispatch(self, request: Request, call_next):
        if request.url.path in _EXEMPT_PATHS:
            return await call_next(request)
        auth = request.headers.get(TOKEN_HEADER, "")
        provided = auth[7:] if auth.lower().startswith("bearer ") else auth
        if not hmac.compare_digest(provided, self._token):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        return await call_next(request)


@contextlib.asynccontextmanager
async def _upstream_pool(workers: int) -> AsyncIterator[UpstreamPool]:
    pool = UpstreamPool(workers, _upstream_session)
    await pool.start()
    try:
        yield pool
    finally:
        await pool.aclose()


def build_http_app(token: str = "", version: str = "", workers: int = 2) -> Starlette:
    """ASGI app：lowlevel Server 的 /mcp 端点 + 免鉴权的 /health。"""
    server: Server[UpstreamPool] = Server(
        "china-law-mcp",
        version=version,
        lifespan=lambda _server: _upstream_pool(workers),
        on_list_tools=_list_tools,
        on_call_tool=_call_tool,
    )
    # 与 web-search-mcp 同因：服务在 compose 内以服务名被访问，Host 不在
    # 127.0.0.1 白名单内会让 DNS rebinding 保护返回 421，直接拒绝所有 POST /mcp。
    # 本服务不面向浏览器，故显式关闭。
    app = server.streamable_http_app(
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
        custom_starlette_routes=[
            Route("/health", _health, methods=["GET"]),
            Route("/stats", _stats, methods=["GET"]),
        ],
    )
    if token:
        app.add_middleware(_TokenAuthMiddleware, token=token)
    return app


def serve(host: str, port: int, token: str = "", version: str = "", workers: int = 2) -> None:
    uvicorn.run(
        build_http_app(token=token, version=version, workers=workers),
        host=host,
        port=port,
        # log_config=None：不让 uvicorn 装自己的控制台 handler；
        # 日志由 mcp_logkit 写入 logs/mcp_server_china-law-mcp/
        log_config=None,
        log_level="info",
    )
