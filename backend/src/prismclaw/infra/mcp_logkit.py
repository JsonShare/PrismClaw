"""Self-contained logging bootstrap for PrismClaw-managed MCP servers.

Zero-dependency (stdlib only) so self-built MCP servers (standalone uv
packages / runtime experts) can import this module without the prismclaw
package installed. The client injects PRISMCLAW_MCP_SERVER_LOG_DIR before
spawning the server process; call :func:`install_from_env` early at startup.

Layout produced (mirrors the main app policy):
    <dir>/log.log     INFO and above
    <dir>/error.log   WARNING and above
    <dir>/log-YYYYMMDD.log.zip       跨天归档
    <dir>/log-YYYYMMDD.log.N.zip     当日超大小归档

日志只落文件，不向 stdout/stderr 写（调用方如需捕获启动期崩溃，
可自行重定向进程的 stdout/stderr）。
"""

from __future__ import annotations

import contextlib
import logging
import os
import sys
import zipfile
from datetime import date
from logging.handlers import RotatingFileHandler
from pathlib import Path

_ARCHIVE_KEEP = 14
_MARK_FULL = "_mcp_logkit_emitted_full"
_MARK_ERROR = "_mcp_logkit_emitted_error"
_ATTR_INSTALLED = "_mcp_logkit_installed"

_FMT = (
    "%(asctime)s.%(msecs)03d | "
    "%(levelname)-8s | "
    "%(process)d | "
    "%(name)s:%(funcName)s:%(lineno)d | "
    "%(message)s"
)


class _ZipRotatingFileHandler(RotatingFileHandler):
    """按日期 + 大小滚动，滚动出的旧文件压缩为 zip。

    - 跨天：新一天第一条日志前，把昨日内容归档为 log-YYYYMMDD.log.zip
    - 超大小：当日内容达到阈值即归档，同名追加序号 log-YYYYMMDD.log.1.zip …
    - 归档数超过 _ARCHIVE_KEEP 时删最旧的
    """

    def __init__(
        self,
        filename: str | Path,
        *,
        max_bytes: int,
        keep: int = _ARCHIVE_KEEP,
        encoding: str = "utf-8",
        delay: bool = False,
    ) -> None:
        super().__init__(filename, maxBytes=max_bytes, encoding=encoding, delay=delay)
        self._keep = keep
        self._period = date.today()

    def shouldRollover(self, record: logging.LogRecord) -> bool:  # noqa: N802 - 覆盖 stdlib
        if date.today() != self._period:
            return True
        return bool(super().shouldRollover(record))

    def doRollover(self) -> None:  # noqa: N802 - 覆盖 stdlib
        if self.stream:
            self.stream.close()
            self.stream = None

        base_path = Path(self.baseFilename)
        if base_path.exists():
            date_str = self._period.strftime("%Y%m%d")
            stem = base_path.stem
            target = base_path.parent / f"{stem}-{date_str}.log.zip"
            seq = 1
            while target.exists():
                target = base_path.parent / f"{stem}-{date_str}.log.{seq}.zip"
                seq += 1
            with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
                zf.write(base_path, arcname=base_path.name)
            base_path.unlink()
            self._prune_old_archives(base_path)

        self._period = date.today()
        if not self.delay:
            self.stream = self._open()

    def _prune_old_archives(self, base_path: Path) -> None:
        archives = sorted(
            base_path.parent.glob(f"{base_path.stem}-*.log*.zip"),
            key=lambda p: p.stat().st_mtime,
        )
        excess = len(archives) - self._keep
        for old in archives[:excess]:
            with contextlib.suppress(OSError):
                old.unlink()


class _OncePerHandlerFilter(logging.Filter):
    """同一条记录经 logger 链多次到达同一 handler 时只放行一次。"""

    def __init__(self, mark: str) -> None:
        super().__init__()
        self._mark = mark

    def filter(self, record: logging.LogRecord) -> bool:
        if getattr(record, self._mark, False):
            return False
        setattr(record, self._mark, True)
        return True


class _LoggingStream:
    """把写进来的字节/文本逐行转成 logging 记录，而不是落到控制台。

    stderr 型子进程（vendor server、第三方库的 print）无法直接改造成 logging，
    但它们的输出需要和其它日志一样进 log.log / error.log。把它当作 errlog
    交给 stdio_client，这些行就自动带上时间戳与来源。

    只重定向 stderr：stdout 在 stdio 传输里承载 JSON-RPC，绝不能被接管。
    """

    def __init__(self, logger: logging.Logger, level: int = logging.INFO) -> None:
        self._logger = logger
        self._level = level
        self._buf = ""

    def write(self, data: str) -> int:
        if not data:
            return 0
        self._buf += data
        *lines, self._buf = self._buf.split("\n")
        for line in lines:
            line = line.rstrip()
            if line:
                self._logger.log(self._level, "%s", line)
        return len(data)

    def flush(self) -> None:
        tail = self._buf.strip()
        if tail:
            self._logger.log(self._level, "%s", tail)
        self._buf = ""

    def isatty(self) -> bool:
        return False

    def fileno(self) -> int:
        # 没有真实 fd：任何试图拿 fd 的调用方都应该走 write/flush。
        raise OSError("LoggingStream has no file descriptor")


def logging_stream(name: str = "prismclaw.mcp.server.stderr") -> _LoggingStream:
    """返回一个把写入内容转成 logging 的 TextIO 替身（用于 stdio_client(errlog=...)）。"""
    return _LoggingStream(logging.getLogger(name))


def _resolve_max_bytes() -> int:
    raw = (os.getenv("PRISMCLAW_LOG_MAX_MB") or "").strip()
    try:
        mb = int(raw) if raw else 500
    except ValueError:
        mb = 500
    return mb * 1024 * 1024


def _resolve_level(default: int = logging.INFO) -> int:
    raw = (os.getenv("PRISMCLAW_MCP_SERVER_LOG_LEVEL") or "").strip().upper()
    if not raw:
        return default
    return getattr(logging, raw, default)


def install_from_env(env_var: str = "PRISMCLAW_MCP_SERVER_LOG_DIR") -> logging.Logger | None:
    """按注入的环境变量为本进程安装双文件日志（只落文件，不写控制台）。

    返回 root logger；环境变量缺失或目录不可写时返回 None，进程继续运行，
    日志交回 Python 的 lastResort（stderr）。
    """
    log_dir_raw = (os.getenv(env_var) or "").strip()
    if not log_dir_raw:
        return None
    log_dir = Path(log_dir_raw)
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        probe = log_dir / ".write_test"
        probe.touch()
        probe.unlink()
    except Exception:
        return None

    root = logging.getLogger()
    # 幂等：同一进程重复调用（如多个模块各自装一次）不再叠加 handler
    if getattr(root, _ATTR_INSTALLED, False):
        return root

    formatter = logging.Formatter(fmt=_FMT, datefmt="%Y-%m-%d %H:%M:%S")
    max_bytes = _resolve_max_bytes()
    root_level = _resolve_level()

    for filename, level, mark in (
        ("log.log", root_level, _MARK_FULL),
        ("error.log", logging.WARNING, _MARK_ERROR),
    ):
        h = _ZipRotatingFileHandler(
            log_dir / filename,
            max_bytes=max_bytes,
            encoding="utf-8",
            delay=True,
        )
        h.setFormatter(formatter)
        h.setLevel(level)
        h.addFilter(_OncePerHandlerFilter(mark))
        root.addHandler(h)

    root.setLevel(root_level)
    setattr(root, _ATTR_INSTALLED, True)

    # uvicorn 默认给 uvicorn.* 挂自己的 handler 并 propagate=False，日志会绕过
    # root 直接打到控制台。这里统一改为向上传播，交给本模块的文件 handler。
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        lg = logging.getLogger(name)
        lg.handlers.clear()
        lg.propagate = True

    # 第三方库噪音收敛
    for name in ("httpx", "httpcore", "mcp"):
        logging.getLogger(name).setLevel(logging.WARNING)
    return root


def redirect_stderr_to_log(name: str = "prismclaw.mcp.server.stderr") -> None:
    """把本进程的 sys.stdout/sys.stderr 换成 logging 流，杜绝任何控制台输出。

    在 install_from_env() 之后调用。print()、未捕获异常的回溯、第三方库的
    stderr 写入都会变成 logging 记录并进入 log.log / error.log。

    注意：stdio 传输的 MCP server **不能**重定向 stdout（JSON-RPC 走它），
    只在 HTTP 传输的进程里用。
    """
    err = _LoggingStream(logging.getLogger(name), logging.INFO)
    err_level = _LoggingStream(logging.getLogger(f"{name}.warn"), logging.WARNING)
    sys.stdout = err  # type: ignore[assignment]
    sys.stderr = err_level  # type: ignore[assignment]


__all__ = ["install_from_env", "logging_stream", "redirect_stderr_to_log"]
