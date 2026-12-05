"""PrismDoc 内核领域异常。

内核不依赖 FastAPI：所有失败都抛 :class:`DocumentError`，由 REST 层统一
翻译成 ``HTTPException(status_code, detail)``。detail 的键与方案 §11 错误
矩阵逐字一致，前端可机读。
"""

from __future__ import annotations

from typing import Any

from prismclaw.schema.document import DocumentErrorCode

__all__ = ["DocumentError"]


class DocumentError(Exception):
    """带错误码与 HTTP 状态的领域异常。"""

    def __init__(self, code: DocumentErrorCode, status: int, **detail: Any) -> None:
        super().__init__(code)
        self.code = code
        self.status = status
        self.detail: dict[str, Any] = {"code": code, **detail}
