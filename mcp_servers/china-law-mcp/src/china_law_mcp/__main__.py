"""Entry point.

stdio (default, dev):   python -m china_law_mcp
http (prod container):  python -m china_law_mcp --transport http --port 9003
"""

from __future__ import annotations

import argparse

from .bridge import serve
from .config import Settings
from .official import launch


def main() -> None:
    parser = argparse.ArgumentParser(prog="china-law-mcp")
    parser.add_argument("--transport", choices=["stdio", "http"], default="stdio")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=9003)
    args = parser.parse_args()

    settings = Settings()
    if args.transport == "stdio":
        launch(settings.global_law_path, settings.jurisdictions, settings.acts_path)
        return

    serve(
        host=args.host,
        port=args.port,
        token=settings.token,
        version=__version__,
    )


__version__ = "0.3.0"


if __name__ == "__main__":
    main()
