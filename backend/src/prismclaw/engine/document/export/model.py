"""PrismDoc 导出的最小内容模型。

只描述 Word 导出需要的语义，不镜像 Tiptap 的全部属性。``nodeId``、run
切分、审阅 mark 等编辑态信息不进入模型；字体、颜色和自动编号 ID 等表现层
细节由主题与编译器处理。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Literal

from prismclaw.schema.shared.exceptions import UnsupportedContentError

type JSONNode = dict[str, Any]
type ParagraphStyle = Literal[
    "body",
    "heading1",
    "heading2",
    "heading3",
    "heading4",
    "heading5",
    "heading6",
    "code",
    "quote",
    "discussion_compact",
    "discussion_heading",
]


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
    colspan: int = 1
    # None is an OOXML vertical-merge continuation and carries no content.
    rowspan: int | None = 1


@dataclass(frozen=True)
class Row:
    cells: tuple[Cell, ...]


type TableLayout = Literal["default", "discussion_candidates", "discussion_notes"]


@dataclass(frozen=True)
class Table:
    rows: tuple[Row, ...]
    # 仅用于内部专用模板；通用 PrismDoc 表格使用显式网格宽度。
    layout: TableLayout = "default"
    # ProseMirror colwidth values are CSS pixels; zero means unspecified.
    widths: tuple[int, ...] = ()

    @property
    def column_count(self) -> int:
        return sum(cell.colspan for cell in self.rows[0].cells)


@dataclass(frozen=True)
class HorizontalRule:
    pass


type Block = Paragraph | ListBlock | Table | HorizontalRule


@dataclass(frozen=True)
class ExportDocument:
    blocks: tuple[Block, ...]
    degraded: tuple[str, ...] = ()
    footer: str | None = None


_TEXT_MARKS = frozenset(
    {
        "bold",
        "italic",
        "strike",
        "underline",
        "highlight",
        "code",
        "link",
        # 审阅态不属于交付正文格式；insertion/deletion 的文字保留，标记丢弃。
        "insertion",
        "deletion",
    }
)
_ALIGNMENTS = frozenset({"left", "center", "right", "justify"})
_MAX_LIST_START = 2**31 - 1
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
    if value is None or value == "":
        return "FEF9C3"  # markdown_to_nodes 产生的高亮 mark 没有颜色属性。
    if not isinstance(value, str):
        raise UnsupportedContentError(f"invalid highlight color: {value!r}")
    normalized = value.lower()
    if normalized in _HIGHLIGHT_COLORS:
        return _HIGHLIGHT_COLORS[normalized]
    if (
        len(normalized) == 7
        and normalized.startswith("#")
        and all(char in "0123456789abcdef" for char in normalized[1:])
    ):
        return normalized[1:].upper()
    raise UnsupportedContentError(f"unsupported highlight color: {value!r}")


def _attrs(node: JSONNode) -> dict[str, Any]:
    attrs = node.get("attrs", {})
    if not isinstance(attrs, dict):
        raise UnsupportedContentError("node attrs must be an object")
    return attrs


def _align(node: JSONNode) -> str | None:
    value = _attrs(node).get("textAlign")
    if value is None:
        return None
    if not isinstance(value, str) or value not in _ALIGNMENTS:
        raise UnsupportedContentError(f"unsupported textAlign: {value!r}")
    return str(value)


def _validate_text(value: str, field: str, *, allow_break: bool = True) -> None:
    for char in value:
        codepoint = ord(char)
        valid = (
            codepoint in (0x09, 0x0A, 0x0D)
            or 0x20 <= codepoint <= 0xD7FF
            or 0xE000 <= codepoint <= 0xFFFD
            or 0x10000 <= codepoint <= 0x10FFFF
            or (codepoint == 0x0B and allow_break)
        )
        if not valid:
            raise UnsupportedContentError(f"{field} contains an XML-illegal character")


def _normalize_export_text(value: str) -> str:
    """导出文本归一化：换行统一，并去掉 Word 会渲染成缺字方框的 emoji 变体选择符。

    U+FE0F（VARIATION SELECTOR-16）请求 emoji 呈现；部分 Word 字体只认基础字符，
    把 VS16 当作独立字符显示为 tofu，紧贴在 ⚠ / ✍ 等符号后形成叠字。
    """
    return value.replace("\r\n", "\n").replace("\r", "\n").replace("\v", "\n").replace("\ufe0f", "")


def _image_parts(node: JSONNode) -> tuple[InlinePart, ...]:
    alt = _attrs(node).get("alt", "图片")
    if alt is None:
        alt = "图片"
    if not isinstance(alt, str):
        raise UnsupportedContentError("image alt must be a string")
    if not alt:
        alt = "图片"
    _validate_text(alt, "image alt")
    parts: list[InlinePart] = []
    text = f"[图片：{alt}]"
    normalized = _normalize_export_text(text)
    for index, segment in enumerate(normalized.split("\n")):
        if index:
            parts.append(Break())
        if segment:
            parts.append(Run(segment))
    return tuple(parts)


def _inline(node: JSONNode, degraded: set[str]) -> tuple[InlinePart, ...]:
    parts: list[InlinePart] = []

    def walk(current: JSONNode) -> None:
        typ = current.get("type")
        if typ == "hardBreak":
            if _children(current, "hardBreak"):
                raise UnsupportedContentError("hardBreak cannot contain child content")
            parts.append(Break())
            return
        if typ == "image":
            if _children(current, "image"):
                raise UnsupportedContentError("image cannot contain child content")
            parts.extend(_image_parts(current))
            degraded.add("image")
            return
        if typ != "text":
            raise UnsupportedContentError(f"unsupported inline node: {typ!r}")
        marks: set[str] = set()
        href: str | None = None
        highlight: str | None = None
        marks_nodes = current.get("marks", [])
        if not isinstance(marks_nodes, list):
            raise UnsupportedContentError("text marks must be a list")
        for mark in marks_nodes:
            if not isinstance(mark, dict):
                raise UnsupportedContentError("non-object text mark")
            name = mark.get("type")
            if not isinstance(name, str) or name not in _TEXT_MARKS:
                raise UnsupportedContentError(f"unsupported text mark: {name!r}")
            if name in ("insertion", "deletion"):
                continue
            if name in marks and name in ("link", "highlight"):
                raise UnsupportedContentError(f"duplicate {name} mark on text node")
            marks.add(name)
            if name == "link":
                href = _attrs(mark).get("href")
                if not isinstance(href, str) or not href.strip() or href == "#":
                    raise UnsupportedContentError("link mark requires a non-empty URL or anchor")
                _validate_text(href, "link href", allow_break=False)
            elif name == "highlight":
                highlight = _highlight_color(_attrs(mark).get("color"))
        text = current.get("text", "")
        if not isinstance(text, str):
            raise UnsupportedContentError("text node has non-string text")
        if "content" in current:
            raise UnsupportedContentError("text node cannot contain child content")
        _validate_text(text, "text node")
        # 文本节点中的换行控制与 hardBreak 统一成独立 Break，避免编译器
        # 再解释 Run 内的换行，也避免任何 Markdown 解析。
        normalized = _normalize_export_text(text)
        for index, segment in enumerate(normalized.split("\n")):
            if index:
                parts.append(Break())
            if segment:
                parts.append(Run(segment, frozenset(marks), href, highlight))

    for child in _children(node, str(node.get("type"))):
        walk(child)
    return tuple(parts)


def _integer_attr(node: JSONNode, name: str, *, default: int) -> int:
    value = _attrs(node).get(name, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise UnsupportedContentError(f"{name} must be an integer: {value!r}")
    return value


def _children(node: JSONNode, expected: str) -> list[JSONNode]:
    children = node.get("content", [])
    if not isinstance(children, list):
        raise UnsupportedContentError(f"{expected} content must be a list")
    if any(not isinstance(child, dict) for child in children):
        raise UnsupportedContentError(f"{expected} contains a non-object child")
    if any(not isinstance(child.get("type"), str) for child in children):
        raise UnsupportedContentError(f"{expected} child requires a string type")
    return children


def _paragraph(
    node: JSONNode,
    degraded: set[str],
    style: ParagraphStyle = "body",
) -> Paragraph:
    if style == "body" and node.get("type") == "heading":
        level = _integer_attr(node, "level", default=1)
        if level not in (1, 2, 3, 4, 5, 6):
            raise UnsupportedContentError(f"unsupported heading level: {level}")
        style = f"heading{level}"  # type: ignore[assignment]
    if style == "body" and node.get("type") == "codeBlock":
        style = "code"
    if style == "body" and node.get("type") == "blockquote":
        style = "quote"
    return Paragraph(_inline(node, degraded), style, _align(node))


def _paragraphs(
    nodes: list[JSONNode],
    degraded: set[str],
    style: ParagraphStyle = "body",
) -> tuple[Paragraph, ...]:
    out: list[Paragraph] = []
    for node in nodes:
        if node.get("type") != "paragraph":
            raise UnsupportedContentError(f"expected paragraph, got {node.get('type')!r}")
        out.append(_paragraph(node, degraded, style))
    return tuple(out)


def _quote_blocks(
    node: JSONNode,
    degraded: set[str],
    depth: int = 0,
) -> tuple[Block, ...]:
    blocks: list[Block] = []
    for child in _children(node, "blockquote"):
        typ = child.get("type")
        if typ == "paragraph":
            blocks.append(_paragraph(child, degraded, "quote"))
        elif typ == "heading":
            blocks.append(_paragraph(child, degraded=degraded))
        elif typ == "codeBlock":
            blocks.append(_paragraph(child, degraded, "code"))
        elif typ in ("bulletList", "orderedList", "taskList"):
            blocks.append(_list(child, degraded, depth))
        else:
            raise UnsupportedContentError(f"unsupported blockquote child: {typ!r}")
    return tuple(blocks)


def _list(node: JSONNode, degraded: set[str], depth: int = 0) -> ListBlock:
    if depth > 8:
        raise UnsupportedContentError("Word supports at most 9 list levels")
    list_type = node.get("type")
    ordered = list_type == "orderedList"
    task = list_type == "taskList"
    start = _integer_attr(node, "start", default=1) if ordered else 1
    if not 1 <= start <= _MAX_LIST_START:
        raise UnsupportedContentError(f"invalid list start: {start}")
    items: list[ListItem] = []
    entries = _children(node, str(list_type))
    expected_entry = "taskItem" if task else "listItem"
    for item_index, entry in enumerate(entries, 1):
        if entry.get("type") != expected_entry:
            raise UnsupportedContentError(
                f"{list_type} requires {expected_entry}, got {entry.get('type')!r}"
            )
        checked: bool | None = None
        if task:
            checked = _attrs(entry).get("checked")
            if not isinstance(checked, bool):
                raise UnsupportedContentError("taskItem requires boolean checked")
        content: list[ListContent] = []
        for child in _children(entry, f"list item {item_index}"):
            typ = child.get("type")
            if typ in ("paragraph", "heading"):
                content.append(_paragraph(child, degraded=degraded))
            elif typ == "codeBlock":
                content.append(_paragraph(child, degraded, "code"))
            elif typ == "blockquote":
                for quoted in _quote_blocks(child, degraded, depth + 1):
                    if not isinstance(quoted, (Paragraph, ListBlock)):
                        raise UnsupportedContentError("unsupported blockquote in list item")
                    content.append(quoted)
            elif typ in ("bulletList", "orderedList", "taskList"):
                content.append(_list(child, degraded, depth + 1))
            else:
                raise UnsupportedContentError(f"unsupported list item child: {typ!r}")
        if not content:
            raise UnsupportedContentError(
                f"list item {item_index} must contain a paragraph or nested list"
            )
        if task and not any(isinstance(child, Paragraph) for child in content):
            raise UnsupportedContentError(
                f"task item {item_index} must contain a paragraph for its checkbox"
            )
        items.append(ListItem(tuple(content), checked))
    return ListBlock(ordered, start, tuple(items), task=task)


def _positive_span(attrs: dict[str, Any], name: str) -> int:
    value = attrs.get(name, 1)
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 63:
        raise UnsupportedContentError(f"table {name} must be an integer in 1..63: {value!r}")
    return value


def _colwidths(attrs: dict[str, Any], colspan: int) -> tuple[int, ...] | None:
    value = attrs.get("colwidth")
    # ProseMirror serializes the default null explicitly after a Tiptap roundtrip.
    if value is None:
        return None
    if (
        not isinstance(value, list)
        or len(value) != colspan
        or any(
            isinstance(width, bool)
            or not isinstance(width, (int, float))
            or not math.isfinite(width)
            or width <= 0
            for width in value
        )
    ):
        raise UnsupportedContentError(
            f"table colwidth must contain {colspan} positive finite numbers: {value!r}"
        )
    return tuple(int(round(width)) for width in value)


def _expand_table_grid(
    rows: list[Row],
    cell_widths: list[tuple[tuple[int, ...] | None, ...]],
) -> tuple[tuple[Row, ...], tuple[int, ...]]:
    """Validate spans and emit physical rows, including vMerge continuations.

    ProseMirror omits cells covered by a vertical span in following rows, while
    OOXML requires an actual continuation ``w:tc``. Horizontal gridSpan cells
    remain one physical cell.
    """
    column_count = sum(cell.colspan for cell in rows[0].cells)
    if column_count > 63:
        raise UnsupportedContentError("Word table supports at most 63 columns")
    # column -> (exclusive last row, origin cell), retained for every continuation row.
    occupied: dict[int, tuple[int, Cell]] = {}
    physical_rows: list[Row] = []
    widths: list[list[int]] = [[] for _ in range(column_count)]

    for row_index, row in enumerate(rows):
        cursor = 0
        physical: list[Cell] = []
        cell_index = 0
        while cursor < column_count or cell_index < len(row.cells):
            if cursor in occupied and occupied[cursor][0] > row_index:
                origin = occupied[cursor][1]
                physical.append(Cell((Paragraph(),), origin.header, origin.colspan, None))
                cursor += origin.colspan
                continue
            if cell_index >= len(row.cells):
                raise UnsupportedContentError(
                    f"table row {row_index + 1} has no cell for column {cursor + 1}"
                )
            cell = row.cells[cell_index]
            cell_index += 1
            requested_widths = cell_widths[row_index][cell_index - 1]
            start = cursor
            end = start + cell.colspan
            if end > column_count:
                raise UnsupportedContentError("table row exceeds declared grid columns")
            for column in range(start, end):
                if column in occupied and occupied[column][0] > row_index:
                    raise UnsupportedContentError("overlapping table spans")
                if cell.rowspan is not None and cell.rowspan > 1:
                    occupied[column] = (row_index + cell.rowspan, cell)
                if requested_widths is not None:
                    widths[column].append(requested_widths[column - start])
            physical.append(cell)
            cursor = end
        physical_rows.append(Row(tuple(physical)))

    # Only rows explicitly supplied by ProseMirror are iterated. A rowspan that
    # extends beyond the last row is invalid rather than silently truncated.
    for column, (until_row, _origin) in occupied.items():
        if until_row > len(rows):
            raise UnsupportedContentError(f"rowspan at column {column + 1} extends past table")
    preferred = tuple(sorted(values)[len(values) // 2] if values else 0 for values in widths)
    return tuple(physical_rows), preferred


def _table(node: JSONNode, degraded: set[str]) -> Table:
    rows: list[Row] = []
    cell_widths: list[tuple[tuple[int, ...] | None, ...]] = []
    for row_node in _children(node, "table"):
        if row_node.get("type") != "tableRow":
            raise UnsupportedContentError(f"table child must be tableRow: {row_node.get('type')!r}")
        cells: list[Cell] = []
        row_widths: list[tuple[int, ...] | None] = []
        for cell_node in _children(row_node, "table row"):
            typ = cell_node.get("type")
            if typ not in ("tableCell", "tableHeader"):
                raise UnsupportedContentError(f"unsupported table cell: {typ!r}")
            attrs = _attrs(cell_node)
            colspan = _positive_span(attrs, "colspan")
            rowspan = _positive_span(attrs, "rowspan")
            colwidths = _colwidths(attrs, colspan)
            paragraphs = _paragraphs(_children(cell_node, "table cell"), degraded=degraded)
            if not paragraphs:
                paragraphs = (Paragraph(),)
            cells.append(Cell(paragraphs, typ == "tableHeader", colspan, rowspan))
            row_widths.append(colwidths)
        rows.append(Row(tuple(cells)))
        cell_widths.append(tuple(row_widths))
    if not rows or not rows[0].cells:
        raise UnsupportedContentError("empty table")
    physical_rows, widths = _expand_table_grid(rows, cell_widths)
    return Table(physical_rows, widths=widths)


def parse_document(content: JSONNode) -> ExportDocument:
    if not isinstance(content, dict):
        raise UnsupportedContentError("export root must be a doc object")
    if content.get("type") != "doc":
        raise UnsupportedContentError("export root must be a doc")
    blocks: list[Block] = []
    degraded: set[str] = set()
    for node in _children(content, "doc"):
        typ = node.get("type")
        if typ in ("paragraph", "heading"):
            blocks.append(_paragraph(node, degraded=degraded))
        elif typ == "codeBlock":
            blocks.append(_paragraph(node, degraded, "code"))
        elif typ == "blockquote":
            blocks.extend(_quote_blocks(node, degraded))
        elif typ in ("bulletList", "orderedList", "taskList"):
            blocks.append(_list(node, degraded))
        elif typ == "table":
            blocks.append(_table(node, degraded))
        elif typ == "horizontalRule":
            if _children(node, "horizontalRule"):
                raise UnsupportedContentError("horizontalRule cannot contain child content")
            blocks.append(HorizontalRule())
        elif typ == "image":
            if _children(node, "image"):
                raise UnsupportedContentError("image cannot contain child content")
            blocks.append(Paragraph(_image_parts(node)))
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
        if (
            char != "%"
            or index + 2 >= len(href)
            or not all(digit in _HEX for digit in href[index + 1 : index + 3])
        ):
            out.append(char)
            index += 1
            continue
        byte = int(href[index + 1 : index + 3], 16)
        if byte < 128 and chr(byte) in _URI_RESERVED:
            out.append(href[index : index + 3].upper())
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
        while (
            index + 2 < len(href)
            and href[index] == "%"
            and all(digit in _HEX for digit in href[index + 1 : index + 3])
        ):
            value = int(href[index + 1 : index + 3], 16)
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
