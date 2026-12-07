"""导出 IR → OfficeCLI 原生命令。

编译器同时拥有写入顺序和路径规划：``/body/p[N]`` 只数正文段落，
``/body/tbl[N]/tr[R]/tc[C]/p[P]`` 只数单元格段落。列表按项递归，
表格单元格不增加正文段落序号。样式表、页面和表格主题也在这里生成，
不再通过查询导出结果猜测 Markdown 导入后的格式。
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from itertools import count
from typing import Any

from .model import (
    Break,
    Cell,
    ExportDocument,
    HorizontalRule,
    ListBlock,
    ListItem,
    Paragraph,
    Run,
    Table,
)
from .theme import PrintTheme

Command = dict[str, Any]
_HEADING_STYLES = ("Heading1", "Heading2", "Heading3")
_CELL_FONT_SIZE = "10.5pt"
_CODE_FONT = "Consolas"
_CODE_FILL = "F2F2F2"


@dataclass(frozen=True)
class CompiledDocument:
    commands: tuple[Command, ...]
    degraded: tuple[str, ...]


def _run_props(run: Run) -> dict[str, Any]:
    props: dict[str, Any] = {"text": run.text}
    if "bold" in run.marks:
        props["bold"] = "true"
    if "italic" in run.marks:
        props["italic"] = "true"
    if "strike" in run.marks:
        props["strike"] = "true"
    if "underline" in run.marks:
        props["underline"] = "single"
    if "code" in run.marks:
        props.update(font=_CODE_FONT, fill=_CODE_FILL)
    if run.highlight:
        props["fill"] = run.highlight
    return props


def _append_inline(commands: list[Command], path: str, paragraph: Paragraph) -> None:
    for part in paragraph.parts:
        if isinstance(part, Break):
            commands.append({
                "command": "add", "parent": path, "type": "run",
                "props": {"text": "\v"},
            })
        elif part.href:
            props = _run_props(part)
            props.update(url=part.href)
            commands.append({
                "command": "add", "parent": path, "type": "hyperlink", "props": props,
            })
        else:
            commands.append({
                "command": "add", "parent": path, "type": "run", "props": _run_props(part),
            })


def _paragraph_props(
    paragraph: Paragraph,
    th: PrintTheme,
    *,
    in_table: bool = False,
    in_list: bool = False,
) -> dict[str, Any]:
    style_map = {
        "heading1": "Heading1",
        "heading2": "Heading2",
        "heading3": "Heading3",
        "code": "CodeBlock",
        "quote": "Quote",
        "body": "Normal",
    }
    props: dict[str, Any] = {"style": style_map[paragraph.style]}
    if paragraph.align:
        props["align"] = paragraph.align
    if in_table:
        props.update(
            font=th.font_name,
            **{"font.ea": th.cjk_font_name},
            size=_CELL_FONT_SIZE,
            lineSpacing="1x",
            spaceBefore="0pt",
            spaceAfter="0pt",
            firstLineIndent="0pt",
            firstLineChars=0,
        )
    elif paragraph.style == "body":
        props.update(
            firstLineIndent="0pt" if in_list else th.first_line_indent,
            firstLineChars=0 if in_list else th.first_line_chars,
        )
    return props


def _write_paragraph(
    commands: list[Command],
    path: str,
    paragraph: Paragraph,
    th: PrintTheme,
    *,
    in_table: bool = False,
    in_list: bool = False,
) -> None:
    commands.append({
        "command": "set",
        "path": path,
        "props": _paragraph_props(paragraph, th, in_table=in_table, in_list=in_list),
    })
    _append_inline(commands, path, paragraph)


def _add_body_paragraph(commands: list[Command], p_index: int) -> str:
    commands.append({"command": "add", "parent": "/body", "type": "paragraph"})
    return f"/body/p[{p_index}]"


def _write_list_item(
    commands: list[Command],
    item: ListItem,
    block: ListBlock,
    *,
    level: int,
    num_id: int,
    num_ids: Iterator[int],
    p_index: int,
    th: PrintTheme,
) -> int:
    first_paragraph = True
    for content in item.content:
        if isinstance(content, ListBlock):
            p_index = _write_list(
                commands, content, level=level + 1, p_index=p_index, num_ids=num_ids, th=th,
            )
            continue
        p_index += 1
        path = _add_body_paragraph(commands, p_index)
        if block.task and first_paragraph:
            commands.append({
                "command": "add",
                "parent": path,
                "type": "sdt",
                "props": {
                    "type": "checkbox",
                    "checked": str(item.checked).lower(),
                },
            })
        if not block.task and first_paragraph:
            # 编号只属于列表项首段；后续段落与首段共享缩进但不重复显示编号。
            props = _paragraph_props(content, th, in_list=True)
            props.update(numId=num_id, numLevel=level)
            commands.append({"command": "set", "path": path, "props": props})
            _append_inline(commands, path, content)
        else:
            _write_paragraph(commands, path, content, th, in_list=True)
        first_paragraph = False
    return p_index


def _write_list(
    commands: list[Command],
    block: ListBlock,
    *,
    level: int,
    p_index: int,
    num_ids: Iterator[int],
    th: PrintTheme,
) -> int:
    num_id = next(num_ids)
    if not block.task:
        fmt = "bullet" if not block.ordered else "chineseLegalSimplified"
        text = "%1、" if block.ordered else "•"
        props: dict[str, Any] = {
            "id": num_id,
            "format": fmt,
            "text": text,
            "type": "hybridMultilevel",
            "indent": th.list_indent,
            "hanging": th.list_hanging,
        }
        if block.ordered:
            if level == 0:
                props["start"] = block.start
            else:
                props[f"startOverride.{level}"] = block.start
        commands.append({"command": "add", "parent": "/numbering", "type": "num", "props": props})
    else:
        num_id = 0
    for item in block.items:
        p_index = _write_list_item(
            commands, item, block, level=level, num_id=num_id, num_ids=num_ids,
            p_index=p_index, th=th,
        )
    return p_index


def _write_cell(
    commands: list[Command],
    cell: Cell,
    path: str,
    row_index: int,
    th: PrintTheme,
) -> None:
    fill = (
        th.table_header_fill if cell.header
        else th.table_row_fill if row_index % 2 == 0
        else th.table_alt_fill
    )
    commands.append({"command": "set", "path": path, "props": {"fill": fill}})
    first, *rest = cell.paragraphs
    _write_paragraph(commands, f"{path}/p[1]", first, th, in_table=True)
    for p_index, paragraph in enumerate(rest, 2):
        commands.append({
            "command": "add",
            "parent": path,
            "type": "paragraph",
            "props": _paragraph_props(paragraph, th, in_table=True),
        })
        _append_inline(commands, f"{path}/p[{p_index}]", paragraph)


def _write_table(commands: list[Command], table: Table, table_index: int, th: PrintTheme) -> None:
    table_path = f"/body/tbl[{table_index}]"
    cols = len(table.rows[0].cells)
    commands.append({
        "command": "add",
        "parent": "/body",
        "type": "table",
        "props": {"rows": len(table.rows), "cols": cols, "width": "100%", "layout": "fixed"},
    })
    commands.append({
        "command": "set",
        "path": table_path,
        "props": {
            "style": th.table_style,
            "border.all": th.table_border,
            "padding": th.table_padding,
        },
    })
    for row_index, row in enumerate(table.rows, 1):
        row_path = f"{table_path}/tr[{row_index}]"
        if any(cell.header for cell in row.cells):
            commands.append({"command": "set", "path": row_path, "props": {"header": "true"}})
        for cell_index, cell in enumerate(row.cells, 1):
            _write_cell(commands, cell, f"{row_path}/tc[{cell_index}]", row_index, th)


def _styles_and_page(th: PrintTheme) -> list[Command]:
    commands: list[Command] = [
        {
            "command": "set",
            "path": "/body/sectPr[1]",
            "props": {
                "pageWidth": th.page_width,
                "pageHeight": th.page_height,
                "marginTop": th.page_margin,
                "marginBottom": th.page_margin,
                "marginLeft": th.page_margin,
                "marginRight": th.page_margin,
            },
        },
        {
            "command": "add",
            "parent": "/styles",
            "type": "style",
            "props": {
                "id": "CodeBlock", "name": "code block",
                "type": "paragraph", "basedOn": "Normal",
            },
        },
        {
            "command": "add",
            "parent": "/styles",
            "type": "style",
            "props": {"id": "Quote", "name": "quote", "type": "paragraph", "basedOn": "Normal"},
        },
        *[
            {
                "command": "add",
                "parent": "/styles",
                "type": "style",
                "props": {
                    "id": style_id,
                    "name": f"heading {index}",
                    "type": "paragraph",
                    "basedOn": "Normal",
                },
            }
            for index, style_id in enumerate(_HEADING_STYLES, 1)
        ],
        {
            "command": "set",
            "path": "/styles/Normal",
            "props": {
                "font": th.font_name,
                "font.ea": th.cjk_font_name,
                "font.asciiTheme": "",
                "font.hAnsiTheme": "",
                "font.eaTheme": "",
                "font.csTheme": "",
                "size": th.body_size,
                "size.cs": th.body_size,
                "color": th.text,
                "lineSpacing": th.line_spacing,
                "spaceBefore": "0pt",
                "spaceAfter": th.body_space_after,
                "align": th.body_align,
            },
        },
        {
            "command": "set",
            "path": "/styles/CodeBlock",
            "props": {
                "font": _CODE_FONT,
                "size": "10.5pt",
                "lineSpacing": "1x",
                "spaceBefore": "0pt",
                "spaceAfter": "0pt",
                "firstLineIndent": "0pt",
                "firstLineChars": 0,
            },
        },
        {
            "command": "set",
            "path": "/styles/Quote",
            "props": {
                "leftIndent": th.first_line_indent,
                "firstLineIndent": "0pt",
                "firstLineChars": 0,
                "color": th.text,
            },
        },
    ]
    for style_id, size, title in (
        ("Heading1", th.heading_size, True),
        ("Heading2", th.heading2_size, False),
        ("Heading3", th.heading3_size, False),
    ):
        font, cjk = (
            (th.title_font_name, th.title_cjk_font_name)
            if title else (th.heading_font_name, th.heading_cjk_font_name)
        )
        commands.append({
            "command": "set",
            "path": f"/styles/{style_id}",
            "props": {
                "font": font,
                "font.ea": cjk,
                "font.asciiTheme": "",
                "font.hAnsiTheme": "",
                "font.eaTheme": "",
                "font.csTheme": "",
                "color": th.heading,
                "bold": th.heading_bold,
                "size": size,
                "size.cs": size,
                "spaceBefore": th.heading_space_before,
                "spaceAfter": th.heading_space_after,
                "firstLineIndent": (
                    th.title_first_line_indent if title else th.heading_first_line_indent
                ),
                "firstLineChars": 0 if title else th.first_line_chars,
                "align": th.title_align if title else th.heading_align,
                "keepNext": th.heading_keep_next,
            },
        })
    return commands


def compile_document(document: ExportDocument, th: PrintTheme) -> CompiledDocument:
    commands = _styles_and_page(th)
    p_index = 0
    table_index = 0
    num_ids = count(1000)
    for block in document.blocks:
        if isinstance(block, Paragraph):
            p_index += 1
            path = _add_body_paragraph(commands, p_index)
            _write_paragraph(commands, path, block, th)
        elif isinstance(block, ListBlock):
            p_index = _write_list(
                commands, block, level=0, p_index=p_index, num_ids=num_ids, th=th,
            )
        elif isinstance(block, Table):
            table_index += 1
            _write_table(commands, block, table_index, th)
        elif isinstance(block, HorizontalRule):
            p_index += 1
            path = _add_body_paragraph(commands, p_index)
            commands.append({
                "command": "set",
                "path": path,
                "props": {"pbdr.bottom": "single;6;BFBFBF"},
            })
        else:  # pragma: no cover - 类型系统已穷尽 Block
            raise TypeError(f"unsupported block: {type(block).__name__}")
    return CompiledDocument(tuple(commands), document.degraded)
