"""Entry point.

stdio (default, dev):   python -m web_search_mcp
http (prod container):  python -m web_search_mcp --transport http --port 9002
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
