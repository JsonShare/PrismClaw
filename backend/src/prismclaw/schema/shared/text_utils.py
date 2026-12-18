"""Pure text utility functions with zero PrismClaw internal dependencies.

Moved from engine.services.chat_assistant_service to break
delivery → engine dependency (G2).

``strip_noise`` / ``strip_thinking`` 从 engine.execution.dispatch.turn_utils
迁入，依赖同层 ``schema.shared.tool_markup``（实时链路与历史回放出口共用
同一份实现）。
"""

from __future__ import annotations

import re

from prismclaw.schema.shared.tool_markup import strip_tool_markup


def _looks_like_chinese_text(text: str) -> bool:
    return any("一" <= ch <= "鿿" for ch in text)


def _parse_json_string_list(raw: str, *, max_items: int) -> list[str]:
    text = (raw or "").strip()
    if not text:
        return []
    start = text.find("[")
    end = text.rfind("]")
    if start < 0 or end < 0 or end <= start:
        return []
    payload = text[start : end + 1]
    try:
        import json

        data = json.loads(payload)
    except Exception:
        return []
    if not isinstance(data, list):
        return []
    out: list[str] = []
    for item in data:
        if isinstance(item, str):
            cleaned = item.strip()
            if cleaned:
                out.append(cleaned)
        if len(out) >= max_items:
            break
    return out


# ── 模型内部标记剥离（原 engine.execution.dispatch.turn_utils 迁入）──────────

_THINKING_BLOCK = re.compile(r"<thinking>.*?</thinking>", re.IGNORECASE | re.DOTALL)


def strip_thinking(text: str) -> str:
    return _THINKING_BLOCK.sub("", text or "").strip()


def strip_noise(text: str) -> str:
    """剥离一切不该出现在用户可见正文里的模型内部标记。

    = ``<thinking>`` 内部草稿 + 原生工具调用标记（端点缺 tool-call parser 时
    模型会把 ``<|DSML|tool_calls>…`` 以纯文本写进 content）。所有落树/推送/
    历史回放的出口都应走这里，而不是只用 ``strip_thinking``。
    """
    return strip_tool_markup(strip_thinking(text or "")).strip()
