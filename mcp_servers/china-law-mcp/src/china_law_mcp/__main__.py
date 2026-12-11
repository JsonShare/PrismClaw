"""Entry point.

对外只有一种形态：streamable-http（核心 Agent 与法律知识域连同一份实例）。

    python -m china_law_mcp --transport http --port 9003

stdio 分支保留给 ``bridge.py``：它的 lifespan 用 stdio 把 vendor 的官方 server
拉起来，这才是 HTTP 端点背后的执行体，不是对外入口。
"""

from __future__ import annotations

import argparse
import logging
import os
import sys

from .bridge import serve
from .config import Settings
from .official import launch


def _install_file_logging() -> bool:
    """PrismClaw 客户端注入：server 进程内文件日志（logs/mcp_server_<name>/）。

    与 web-search-mcp 同一规范。返回是否成功装上文件日志；未注入
    PRISMCLAW_MCP_SERVER_LOG_DIR（如单独 `make mcp-law-http`）时返回 False，
    由调用方退回控制台输出。
    """
    infra_path = os.environ.get("PRISMCLAW_INFRA_PATH")
    if infra_path and infra_path not in sys.path:
        sys.path.insert(0, infra_path)
    try:
        from mcp_logkit import install_from_env

        return install_from_env() is not None
    except ImportError:
        return False


def main() -> None:
    file_logging = _install_file_logging()
    if not file_logging:
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s | %(levelname)-8s | %(message)s",
        )

    parser = argparse.ArgumentParser(prog="china-law-mcp")
    parser.add_argument("--transport", choices=["stdio", "http"], default="stdio")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=9003)
    args = parser.parse_args()

    settings = Settings()
    if args.transport == "stdio":
        # stdio 分支的 stdout 承载 JSON-RPC，绝不能接管。
        # stderr 由父进程的 stdio_client(errlog=logging_stream(...)) 收进 logging。
        from .citations import CitationConfig

        citation_config = CitationConfig(
            jurisdiction=settings.citation_jurisdiction,
            corpus=settings.citation_corpus,
            batch_limit=settings.citation_batch_limit,
            deadline_s=settings.citation_deadline_s,
        )
        launch(
            settings.global_law_path,
            settings.jurisdictions,
            settings.acts_path,
            citation_config,
        )
        return

    # HTTP 分支没有协议占用，stdout/stderr 都收进 logging，杜绝控制台旁路。
    if file_logging:
        from mcp_logkit import redirect_stderr_to_log

        redirect_stderr_to_log("china_law_mcp.console")

    serve(
        host=args.host,
        port=args.port,
        token=settings.token,
        version=__version__,
        workers=settings.upstream_workers,
    )


__version__ = "0.3.0"


if __name__ == "__main__":
    main()
