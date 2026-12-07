"""MCPServer (mcp>=2) exposing LightRAG tools and the ASGI HTTP app."""

from __future__ import annotations

import logging
import os
import sys
from contextlib import asynccontextmanager
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.responses import JSONResponse

from ..config import Settings
from ..infra.readiness import probe
from ..infra.runtime import close_state, get_client, init_state
from ..tools import ALL_TOOLS, register_tools
from .auth import TokenAuthMiddleware

logger = logging.getLogger(__name__)

settings = Settings()

# PrismClaw 客户端注入：server 进程内文件日志（logs/mcp_server_<name>/）
# 必须在 basicConfig 之前装：logkit 会接管 root 的 handler，且只落文件。
_infra_path = os.environ.get("PRISMCLAW_INFRA_PATH")
if _infra_path and _infra_path not in sys.path:
    sys.path.insert(0, _infra_path)
_logkit_installed = False
try:
    from mcp_logkit import install_from_env

    _logkit_installed = install_from_env() is not None
except ImportError:
    pass

if not _logkit_installed:
    logging.basicConfig(level=getattr(logging, settings.log_level.upper(), logging.INFO))


@asynccontextmanager
async def lifespan(_app: Any):
    init_state(settings)
    try:
        yield
    finally:
        await close_state()


mcp = MCPServer(
    "lightrag-mcp",
    instructions=(
        "LightRAG 知识库检索能力：query/query_data 等对已导入语料做语义检索，"
        "返回答案与 references[]（reference_id/file_path/content）。"
        "默认仅注册查询类工具。"
    ),
    lifespan=lifespan,
)

# V2 §4：工具启用/禁用的唯一硬边界在 MCP 端。全量 29 工具代码都在
# ALL_TOOLS，但只注册白名单内的（默认 10 个查询类）。写类工具不进
# tools/list，直接 tools/call 也返回 not found（fail-closed）。核心零改动。
REGISTERED_TOOLS: list[str] = register_tools(mcp, settings.enabled_tool_names)
logger.info(
    "registered %d/%d tools: %s",
    len(REGISTERED_TOOLS),
    len(ALL_TOOLS),
    ", ".join(REGISTERED_TOOLS),
)


@mcp.custom_route("/health", methods=["GET"])
async def _health(_request: Any) -> JSONResponse:
    """Liveness：进程存活即 200，不探上游（与 readiness 分离）。"""
    return JSONResponse({"status": "ok", "service": "lightrag-mcp"})


@mcp.custom_route("/ready", methods=["GET"])
async def _ready(_request: Any) -> JSONResponse:
    """Readiness：探上游 /health 的真实队列状态 + 数据不出域守卫。

    未就绪返 503；只回布尔与计数，不回显上游主机名/模型/密钥。
    """
    try:
        client = get_client()
    except RuntimeError:
        # lifespan 未运行（进程刚启动 / 嵌入 ASGI 未托管生命周期）时 runtime
        # 未初始化，readiness 降级 503 而不是 500
        return JSONResponse(
            {"status": "unavailable", "detail": "runtime not initialized", "checks": {}},
            status_code=503,
        )
    verdict = await probe(client, settings)
    body = {
        "status": "ready" if verdict.ready else "unavailable",
        "detail": verdict.detail,
        "checks": verdict.checks,
    }
    return JSONResponse(body, status_code=200 if verdict.ready else 503)


def build_http_app():
    """ASGI app: MCPServer's /mcp endpoint plus /health and /ready probes."""
    # 与 web-search-mcp 一致：compose 内以服务名访问，Host 不在 127.0.0.1
    # 白名单内，必须显式关闭 DNS rebinding 保护，否则 POST /mcp 返回 421。
    app = mcp.streamable_http_app(
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False)
    )
    app.add_middleware(TokenAuthMiddleware, token=settings.token)
    return app
