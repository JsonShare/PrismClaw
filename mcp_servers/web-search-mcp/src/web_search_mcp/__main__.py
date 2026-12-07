"""Entry point.

本地测试（scripts/dev/start-local.sh）与生产容器（Dockerfile）统一显式
--transport http；stdio 是 argparse 默认值，仅作 MCP 标准入口保留，
不用于本项目的任何部署。
"""

from __future__ import annotations

import argparse

import uvicorn

from .config import Settings
from .server.app import build_http_app, mcp


def main() -> None:
    parser = argparse.ArgumentParser(prog="web-search-mcp")
    parser.add_argument("--transport", choices=["stdio", "http"], default="stdio")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=9002)
    args = parser.parse_args()

    settings = Settings()
    if args.transport == "stdio":
        mcp.run(transport="stdio")
    else:
        # 已装文件日志时接管 stdout/stderr：print、未捕获异常、第三方库的
        # 控制台写入都进 logs/mcp_server_<name>/，不再漏到控制台。
        from .server.app import _logkit_installed

        if _logkit_installed:
            try:
                from mcp_logkit import redirect_stderr_to_log

                redirect_stderr_to_log("web_search_mcp.console")
            except ImportError:
                pass
        # log_config=None：不让 uvicorn 装自己的控制台 handler。
        uvicorn.run(
            build_http_app(),
            host=args.host,
            port=args.port,
            log_config=None,
            log_level=settings.log_level.lower(),
        )


if __name__ == "__main__":
    main()
