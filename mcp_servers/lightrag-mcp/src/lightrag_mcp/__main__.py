"""Entry point.

本地测试（scripts/dev/start-local.sh）与生产容器（Dockerfile）统一显式
--transport http；stdio 是 argparse 默认值，仅作 MCP 标准入口保留，
不用于本项目的任何部署。
"""

from __future__ import annotations

import argparse

import uvicorn

from .config import Settings
from .server.app import _logkit_installed, build_http_app, mcp


def main() -> None:
    parser = argparse.ArgumentParser(prog="lightrag-mcp")
    parser.add_argument("--transport", choices=["stdio", "http"], default="stdio")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=9004)
    args = parser.parse_args()

    settings = Settings()
    if args.transport == "stdio":
        mcp.run(transport="stdio")
    else:
        if _logkit_installed:
            try:
                from mcp_logkit import redirect_stderr_to_log

                redirect_stderr_to_log("lightrag_mcp.console")
            except ImportError:
                pass
        uvicorn.run(
            build_http_app(),
            host=args.host,
            port=args.port,
            log_config=None,
            log_level=settings.log_level.lower(),
        )


if __name__ == "__main__":
    main()
