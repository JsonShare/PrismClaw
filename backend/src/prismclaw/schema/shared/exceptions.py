"""Shared exception types — 除 DocumentError 的错误码字面量（同为 schema 契约）外零依赖。"""

from typing import Any

from prismclaw.schema.document.types import DocumentErrorCode


class SkillParseError(Exception):
    file_path: str
    message: str

    def __init__(self, message: str, file_path: str = "") -> None:
        self.file_path = file_path
        self.message = message
        super().__init__(message)


class MCPServerDeadError(Exception):
    """Raised when an MCP tool call detects the backing server has died."""

    def __init__(self, server_name: str, reason: str) -> None:
        super().__init__(f"MCP server {server_name!r} is unavailable: {reason}")
        self.server_name = server_name
        self.reason = reason


class AgentAbortedError(Exception):
    """Raised when an agent run is aborted (user cancel / race condition)."""

    def __init__(self, kind: str = "aborted") -> None:
        super().__init__(kind)
        self.kind = kind


class LockAcquireError(Exception):
    """Raised when a distributed lock cannot be acquired."""

    def __init__(self, key: str) -> None:
        super().__init__(f"could not acquire lock: {key!r}")
        self.key = key


class LockLostError(Exception):
    """Raised when a previously held distributed lock is lost."""

    def __init__(self, key: str) -> None:
        super().__init__(f"lock lost: {key!r}")
        self.key = key


class AgentTimeoutError(Exception):
    """Raised when an agent operation exceeds its time limit."""

    def __init__(self, kind: str, limit_seconds: float) -> None:
        super().__init__(f"{kind} timeout after {limit_seconds}s")
        self.kind = kind
        self.limit_seconds = limit_seconds


# ── 契约异常（P4 批 2 迁入）───────────────────────────────────────────


class DocumentError(Exception):
    """带错误码与 HTTP 状态的领域异常。契约形状（原 engine/document/errors.py 迁入）。

    内核不依赖 FastAPI：所有失败都抛本异常，由 REST 层统一翻译成
    ``HTTPException(status_code, detail)``。detail 的键与方案 §11 错误
    矩阵逐字一致，前端可机读。
    """

    def __init__(self, code: DocumentErrorCode, status: int, **detail: Any) -> None:
        super().__init__(code)
        self.code = code
        self.status = status
        self.detail: dict[str, Any] = {"code": code, **detail}


class UnsupportedContentError(ValueError):
    """出现导出契约未覆盖的节点或 mark；不得静默丢弃。

    契约形状（原 engine/document/export/model.py 迁入）。
    """


class WorkspaceBoundaryError(Exception):
    """工作区路径越界或非法。契约形状（原 engine/toolkit/file/workspace.py 迁入）。"""
