from __future__ import annotations

import hashlib
from typing import Any, Final

from prismclaw.schema.agent.data_types import TextBlock
from prismclaw.schema.content.content_types import ToolResult
from prismclaw.schema.content.context import ContextBlock

RESULT_TRUNCATE_HEAD_RATIO: Final = 0.7
"""截断预览里头部占 limit 的比例；尾部拿剩下的 30%。"""

RESULT_TRUNCATE_MIN_HEAD_CHARS: Final = 120
"""截断预览头部字符数下界（limit 极小时仍要露出足够上下文）。"""

RESULT_TRUNCATE_MIN_TAIL_CHARS: Final = 40
"""截断预览尾部字符数下界（保证结果末尾的结论/报错可见）。"""


def _result_text(result: ToolResult) -> str:
    return "".join(block.text for block in result.content if isinstance(block, TextBlock))


def _result_text_len(result: ToolResult) -> int:
    return len(_result_text(result))


def _result_bytes(result: ToolResult) -> int:
    """工具结果的 UTF-8 线上字节数。

    段级 cap 按字符，骨架阈值按 UTF-8 字节
    （``ResolvedBudget.result_skeleton_bytes`` = 窗口 ×
    ``TOOL_RESULT_SKELETON_BYTES_PER_TOKEN``）——两者口径不同，不能互相换算。
    """
    return len(_result_text(result).encode("utf-8"))


def _preview_text(text: str, *, limit: int) -> str:
    if len(text) <= limit:
        return text
    # 裁剪几何：头部比例与头/尾最小字符数。
    head = max(RESULT_TRUNCATE_MIN_HEAD_CHARS, int(limit * RESULT_TRUNCATE_HEAD_RATIO))
    tail = max(RESULT_TRUNCATE_MIN_TAIL_CHARS, limit - head)
    return f"{text[:head]}\n...\n{text[-tail:]}"


def _content_digest(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]


def _reference_id(tool_call: dict[str, Any], material_type: str) -> str:
    function_payload = (tool_call or {}).get("function")
    tool_name = (
        function_payload.get("name") if isinstance(function_payload, dict) else None
    ) or "tool"
    tool_call_id = (tool_call or {}).get("id") or "unknown"
    digest = hashlib.sha1(f"{tool_call_id}:{tool_name}:{material_type}".encode()).hexdigest()
    return f"rc_{digest[:12]}"


def _context_block_reference_id(block: ContextBlock, material_type: str) -> str:
    digest = hashlib.sha1(
        f"{block.id}:{block.source}:{material_type}:{len(block.content)}".encode()
    ).hexdigest()
    return f"cb_{digest[:12]}"
