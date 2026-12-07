"""PrismDoc 导出的最小内容模型。

只描述 Word 导出需要的语义，不镜像 Tiptap 的全部属性。``nodeId``、run
切分、审阅 mark 等编辑态信息不进入模型；内容指纹只比较文字、硬换行、
链接和块结构，不比较字体、颜色、自动编号 ID 等表现层细节。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

type JSONNode = dict[str, Any]
type ParagraphStyle = Literal["body", "heading1", "heading2", "heading3", "code", "quote"]


class UnsupportedContentError(ValueError):
    """出现导出契约未覆盖的节点或 mark；不得静默丢弃。"""


@dataclass(frozen=True)
class Break:
    pass


@dataclass(frozen=True)
class Run:
    text: str
    marks: frozenset[str] = frozenset()
    href: str | None = None
    highlight: str | None = None


type InlinePart = Run | Break


@dataclass(frozen=True)
class Paragraph:
    parts: tuple[InlinePart, ...] = ()
    style: ParagraphStyle = "body"
    align: str | None = None

    @property
    def text(self) -> str:
        return "".join("\v" if isinstance(part, Break) else part.text for part in self.parts)


type ListContent = Paragraph | ListBlock


@dataclass(frozen=True)
class ListItem:
    content: tuple[ListContent, ...]
    checked: bool | None = None


@dataclass(frozen=True)
class ListBlock:
    ordered: bool
    start: int
    items: tuple[ListItem, ...]
    task: bool = False


@dataclass(frozen=True)
class Cell:
    paragraphs: tuple[Paragraph, ...]
    header: bool = False


@dataclass(frozen=True)
class Row:
    cells: tuple[Cell, ...]


@dataclass(frozen=True)
class Table:
    rows: tuple[Row, ...]


@dataclass(frozen=True)
class HorizontalRule:
    pass


type Block = Paragraph | ListBlock | Table | HorizontalRule


@dataclass(frozen=True)
class ExportDocument:
    blocks: tuple[Block, ...]
    degraded: tuple[str, ...] = ()


_TEXT_MARKS = frozenset({
    "bold", "italic", "strike", "underline", "highlight", "code", "link",
    # 审阅态不属于交付正文格式；insertion/deletion 的文字保留，标记丢弃。
    "insertion", "deletion",
})
_ALIGNMENTS = frozenset({"left", "center", "right", "justify"})
_HIGHLIGHT_COLORS = {
    "var(--tt-bg-color)": "FFFFFF",
    "var(--tt-color-highlight-gray)": "F8F8F7",
    "var(--tt-color-highlight-brown)": "F4EEEE",
    "var(--tt-color-highlight-orange)": "FBECDD",
    "var(--tt-color-highlight-yellow)": "FEF9C3",
    "var(--tt-color-highlight-green)": "DCFCE7",
    "var(--tt-color-highlight-blue)": "E0F2FE",
    "var(--tt-color-highlight-purple)": "F3E8FF",
    "var(--tt-color-highlight-pink)": "FCF1F6",
    "var(--tt-color-highlight-red)": "FFE4E6",
}


def _highlight_color(value: object) -> str:
    if value in (None, ""):
        return "FEF9C3"  # Markdown/旧内容无 attrs 时对应编辑器的黄色高亮。
    if not isinstance(value, str):
        raise UnsupportedContentError(f"invalid highlight color: {value!r}")
    normalized = value.lower()
    if normalized in _HIGHLIGHT_COLORS:
        return _HIGHLIGHT_COLORS[normalized]
    if normalized.startswith("#") and len(normalized) == 7:
        return normalized[1:].upper()
    raise UnsupportedContentError(f"unsupported highlight color: {value!r}")


def _align(node: JSONNode) -> str | None:
    value = (node.get("attrs") or {}).get("textAlign")
    if value in (None, ""):
        return None
    if value not in _ALIGNMENTS:
        raise UnsupportedContentError(f"unsupported textAlign: {value!r}")
    return str(value)


def _image_run(node: JSONNode) -> Run:
    alt = str((node.get("attrs") or {}).get("alt") or "图片")
    return Run(f"[图片：{alt}]")


def _inline(node: JSONNode, degraded: set[str] | None = None) -> tuple[InlinePart, ...]:
    parts: list[InlinePart] = []

    def walk(current: JSONNode) -> None:
        typ = current.get("type")
        if typ == "hardBreak":
            parts.append(Break())
            return
        if typ == "image":
            parts.append(_image_run(current))
            if degraded is not None:
                degraded.add("image")
            return
        if typ != "text":
            raise UnsupportedContentError(f"unsupported inline node: {typ!r}")
        marks: set[str] = set()
        href: str | None = None
        highlight: str | None = None
        for mark in current.get("marks") or []:
            if not isinstance(mark, dict):
                raise UnsupportedContentError("non-object text mark")
            name = mark.get("type")
            if name not in _TEXT_MARKS:
                raise UnsupportedContentError(f"unsupported text mark: {name!r}")
            if name in ("insertion", "deletion"):
                continue
            marks.add(str(name))
            if name == "link":
                href = (mark.get("attrs") or {}).get("href")
                if not isinstance(href, str) or not href:
                    raise UnsupportedContentError("link mark requires non-empty href")
            elif name == "highlight":
                highlight = _highlight_color((mark.get("attrs") or {}).get("color"))
        text = current.get("text", "")
        if not isinstance(text, str):
            raise UnsupportedContentError("text node has non-string text")
        # 文本节点中的 CR/LF 与 hardBreak 统一成独立 Break，避免编译器
        # 再解释 Run 内的控制字符，也避免任何 Markdown 解析。
        normalized = text.replace("\r\n", "\n").replace("\r", "\n")
        for index, segment in enumerate(normalized.split("\n")):
            if index:
                parts.append(Break())
            if segment:
                parts.append(Run(segment, frozenset(marks), href, highlight))

    for child in node.get("content") or []:
        if isinstance(child, dict):
            walk(child)
        else:
            raise UnsupportedContentError("non-object inline child")
    return tuple(parts)


def _paragraph(
    node: JSONNode, style: ParagraphStyle = "body", degraded: set[str] | None = None,
) -> Paragraph:
    if style == "body" and node.get("type") == "heading":
        level = int((node.get("attrs") or {}).get("level", 1))
        if level not in (1, 2, 3):
            raise UnsupportedContentError(f"unsupported heading level: {level}")
        style = f"heading{level}"  # type: ignore[assignment]
    if style == "body" and node.get("type") == "codeBlock":
        style = "code"
    if style == "body" and node.get("type") == "blockquote":
        style = "quote"
    return Paragraph(_inline(node, degraded), style, _align(node))


def _paragraphs(
    nodes: list[JSONNode], style: ParagraphStyle = "body", degraded: set[str] | None = None,
) -> tuple[Paragraph, ...]:
    out: list[Paragraph] = []
    for node in nodes:
        if node.get("type") != "paragraph":
            raise UnsupportedContentError(f"expected paragraph, got {node.get('type')!r}")
        out.append(_paragraph(node, style, degraded))
    return tuple(out)


def _list(node: JSONNode, degraded: set[str]) -> ListBlock:
    typ = node.get("type")
    ordered = typ == "orderedList"
    start = int((node.get("attrs") or {}).get("start", 1)) if ordered else 1
    if start < 1:
        raise UnsupportedContentError(f"invalid list start: {start}")
    items: list[ListItem] = []
    for item_index, entry in enumerate(node.get("content") or [], 1):
        if not isinstance(entry, dict) or entry.get("type") not in ("listItem", "taskItem"):
            raise UnsupportedContentError(f"unsupported list entry: {entry.get('type')!r}")
        checked: bool | None = None
        if entry.get("type") == "taskItem":
            checked = (entry.get("attrs") or {}).get("checked")
            if not isinstance(checked, bool):
                raise UnsupportedContentError("taskItem requires boolean checked")
        content: list[ListContent] = []
        for child in entry.get("content") or []:
            if child.get("type") == "paragraph":
                content.append(_paragraph(child, degraded=degraded))
            elif child.get("type") in ("bulletList", "orderedList", "taskList"):
                content.append(_list(child, degraded))
            else:
                raise UnsupportedContentError(f"unsupported list item child: {child.get('type')!r}")
        if not any(isinstance(child, Paragraph) for child in content):
            raise UnsupportedContentError(
                f"list item {item_index} must contain at least one paragraph"
            )
        items.append(ListItem(tuple(content), checked))
    return ListBlock(ordered, start, tuple(items), task=typ == "taskList")


def _table(node: JSONNode, degraded: set[str]) -> Table:
    rows: list[Row] = []
    for row_node in node.get("content") or []:
        if row_node.get("type") != "tableRow":
            raise UnsupportedContentError(f"table child must be tableRow: {row_node.get('type')!r}")
        cells: list[Cell] = []
        for cell_node in row_node.get("content") or []:
            typ = cell_node.get("type")
            if typ not in ("tableCell", "tableHeader"):
                raise UnsupportedContentError(f"unsupported table cell: {typ!r}")
            attrs = cell_node.get("attrs") or {}
            if any(key in attrs for key in ("colspan", "rowspan", "colwidth")):
                degraded.add("table_layout")
            paragraphs = _paragraphs(cell_node.get("content") or [], degraded=degraded)
            if not paragraphs:
                paragraphs = (Paragraph(),)
            cells.append(Cell(paragraphs, typ == "tableHeader"))
        if not cells:
            raise UnsupportedContentError("empty table row")
        rows.append(Row(tuple(cells)))
    if not rows:
        raise UnsupportedContentError("empty table")
    widths = {len(row.cells) for row in rows}
    if len(widths) != 1:
        raise UnsupportedContentError("ragged table rows cannot preserve table geometry")
    if len(rows[0].cells) > 63:
        raise UnsupportedContentError("Word table supports at most 63 columns")
    return Table(tuple(rows))


def parse_document(content: JSONNode) -> ExportDocument:
    if content.get("type") != "doc":
        raise UnsupportedContentError("export root must be a doc")
    blocks: list[Block] = []
    degraded: set[str] = set()
    for node in content.get("content") or []:
        if not isinstance(node, dict):
            raise UnsupportedContentError("non-object block")
        typ = node.get("type")
        if typ in ("paragraph", "heading"):
            blocks.append(_paragraph(node, degraded=degraded))
        elif typ == "codeBlock":
            blocks.append(_paragraph(node, "code", degraded))
        elif typ == "blockquote":
            children = node.get("content") or []
            if any(child.get("type") != "paragraph" for child in children):
                raise UnsupportedContentError("blockquote only supports paragraphs")
            for child in children:
                blocks.append(_paragraph(child, "quote", degraded))
        elif typ in ("bulletList", "orderedList", "taskList"):
            blocks.append(_list(node, degraded))
        elif typ == "table":
            blocks.append(_table(node, degraded))
        elif typ == "horizontalRule":
            blocks.append(HorizontalRule())
        elif typ == "image":
            blocks.append(Paragraph((_image_run(node),)))
            degraded.add("image")
        else:
            raise UnsupportedContentError(f"unsupported block: {typ!r}")
    return ExportDocument(tuple(blocks), tuple(sorted(degraded)))


_URI_RESERVED = frozenset(":/?#[]@!$&'()*+,;=%")
_HEX = frozenset("0123456789abcdefABCDEF")


def normalize_link(href: str) -> str:
    """规范化空格/UTF-8 转义，但保留 URI 保留字符的转义语义。"""
    out: list[str] = []
    index = 0
    while index < len(href):
        char = href[index]
        if char != "%" or index + 2 >= len(href) or not all(
            digit in _HEX for digit in href[index + 1:index + 3]
        ):
            out.append(char)
            index += 1
            continue
        byte = int(href[index + 1:index + 3], 16)
        if byte < 128 and chr(byte) in _URI_RESERVED:
            out.append(href[index:index + 3].upper())
            index += 3
            continue
        # 收集连续的非保留 percent-encoded UTF-8 字节（含普通未转义字符
        # 由后续循环处理）；单个 ASCII 非保留字节直接输出。
        if byte < 128:
            out.append(chr(byte))
            index += 3
            continue
        encoded = bytearray()
        escaped_start = index
        while index + 2 < len(href) and href[index] == "%" and all(
            digit in _HEX for digit in href[index + 1:index + 3]
        ):
            value = int(href[index + 1:index + 3], 16)
            if value < 128 and chr(value) in _URI_RESERVED:
                break
            encoded.append(value)
            index += 3
            if value < 128:
                break
        try:
            out.append(encoded.decode("utf-8"))
        except UnicodeDecodeError:
            # 非法/不完整 percent-encoding 不是可用 UTF-8；原样保留，
            # 不能让一条历史链接把整个导出变成 500。
            out.append(href[escaped_start:index])
    return "".join(out)


def _link_targets(paragraph: Paragraph) -> list[str]:
    """合并连续同目标链接；run 切分不是内容差异。"""
    links: list[str] = []
    for part in paragraph.parts:
        if not isinstance(part, Run) or not part.href:
            continue
        target = normalize_link(part.href)
        if not links or links[-1] != target:
            links.append(target)
    return links


def paragraph_fingerprint(paragraph: Paragraph) -> dict[str, Any]:
    return {"style": paragraph.style, "text": paragraph.text, "links": _link_targets(paragraph)}


def _list_fingerprint(block: ListBlock) -> dict[str, Any]:
    return {
        "type": "list",
        "ordered": block.ordered,
        "start": block.start,
        "task": block.task,
        "items": [
            {
                "checked": item.checked,
                "content": [
                    paragraph_fingerprint(child) if isinstance(child, Paragraph)
                    else _list_fingerprint(child)
                    for child in item.content
                ],
            }
            for item in block.items
        ],
    }


def content_fingerprint(document: ExportDocument) -> dict[str, Any]:
    """测试用源内容指纹；生产校验按 OOXML 路径逐项比较。"""
    return {"blocks": [_block_fingerprint(block) for block in document.blocks]}


def _block_fingerprint(block: Block) -> dict[str, Any]:
    if isinstance(block, Paragraph):
        return {"type": "paragraph", **paragraph_fingerprint(block)}
    if isinstance(block, ListBlock):
        return _list_fingerprint(block)
    if isinstance(block, HorizontalRule):
        return {"type": "hr"}
    return {
        "type": "table",
        "rows": [
            {
                "header": any(cell.header for cell in row.cells),
                "cells": [
                    {"paragraphs": [paragraph_fingerprint(p) for p in cell.paragraphs]}
                    for cell in row.cells
                ],
            }
            for row in block.rows
        ],
    }
