"""解析聊天输入框正文里的内联卡片标记。

输入框把技能 / 引用文件 / 文稿段落引用做成正文里的原子卡片，序列化成
``<|kind|percent-encoded-value|>`` 随 content 一起发送。前端不再单独发
designated_skills / referenced_files，正文是唯一真相源；本模块在构造
RunRequest 前把这些标记拆出来，并把正文还原成模型可读的 ``@标题`` 文本。

``doc`` 卡片的值只有 quoteId（§16.2）：片段正文由服务端按只读快照注入，
绝不塞进标记串，避免副本漂移与污染正文。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import unquote

_MARKER_RE = re.compile(r"<\|(skill|file|doc)\|([^|<>]*)\|>")


@dataclass
class MentionExtraction:
    """一次解析结果；结构化对象而非继续膨胀的元组（§16.4 落点 6）。"""

    readable: str = ""
    skills: list[str] = field(default_factory=list)
    files: list[str] = field(default_factory=list)
    doc_quotes: list[str] = field(default_factory=list)


def _decode(raw: str) -> str:
    try:
        return unquote(raw)
    except Exception:  # noqa: BLE001 - 畸形的百分号编码按原样保留
        return raw


def _file_label(path: str) -> str:
    name = path.replace("\\", "/").rsplit("/", 1)[-1]
    return name or path


def extract_mentions(text: str) -> MentionExtraction:
    """返回可读正文与三类结构化引用；无标记时零开销原样返回。"""
    if "<|" not in text:
        return MentionExtraction(readable=text)

    result = MentionExtraction()
    seen_files: set[str] = set()

    def _replace(match: re.Match[str]) -> str:
        kind = match.group(1)
        value = _decode(match.group(2))
        if kind == "skill":
            if value and value not in result.skills:
                result.skills.append(value)
            return f"@{value}"
        if kind == "doc":
            if value and value not in result.doc_quotes:
                result.doc_quotes.append(value)
            return "@文稿引用"
        if value and value not in seen_files:
            seen_files.add(value)
            result.files.append(value)
        return f"@{_file_label(value)}"

    result.readable = _MARKER_RE.sub(_replace, text)
    return result
