"""导出 IR → OfficeCLI 原生命令。

编译器同时拥有写入顺序和路径规划：``/body/p[N]`` 只数正文段落，
``/body/tbl[N]/tr[R]/tc[C]/p[P]`` 只数单元格段落。列表按项递归，
表格单元格不增加正文段落序号。样式表、页面和表格主题也在这里生成，
不再通过查询导出结果猜测 Markdown 导入后的格式。
"""

from __future__ import annotations

from collections.abc import Iterator
from itertools import count
from typing import Any

from prismclaw.schema.shared.exceptions import UnsupportedContentError

from .model import (
    Break,
    Cell,
    ExportDocument,
    HorizontalRule,
    ListBlock,
    ListItem,
    Paragraph,
    ParagraphStyle,
    Run,
    Table,
)
from .theme import PrintTheme

Command = dict[str, Any]
_HEADING_STYLES = ("Heading1", "Heading2", "Heading3", "Heading4", "Heading5", "Heading6")
_PARAGRAPH_STYLES: dict[ParagraphStyle, str] = {
    "body": "Normal",
    "heading1": _HEADING_STYLES[0],
    "heading2": _HEADING_STYLES[1],
    "heading3": _HEADING_STYLES[2],
    "heading4": _HEADING_STYLES[3],
    "heading5": _HEADING_STYLES[4],
    "heading6": _HEADING_STYLES[5],
    "code": "CodeBlock",
    "quote": "Quote",
    "discussion_compact": "DiscussionCompact",
    "discussion_heading": "DiscussionHeading",
}
_CELL_FONT_SIZE = "10.5pt"
_DISCUSSION_CELL_FONT_SIZE = "8pt"
# 四列按“病因名+来源 / 支持线索 / 证据缺口 / 下一步检查”分配，首列需要容纳
# 序号、病名与来源，不能只给 16% 宽度；总和对齐 A4 正文宽 9026 twips。
_DISCUSSION_COL_WIDTHS = (2160, 2360, 2360, 2146)
_DISCUSSION_NOTE_ROW_HEIGHT = "40pt"  # 3 个空行，合计至少 120pt。
# 表单内分区标题小于正文主标题（16pt），与 8pt 表格正文形成层级但不压迫。
_DISCUSSION_HEADING_SIZE = "12pt"
# 导出文档以中文为默认语言：写入 EastAsian 语言标记后，Word/WPS 才会按中文
# 规则做避头尾（禁止标点出现在行首）与 CJK 字体槽选择。
_EA_LANGUAGE = "zh-CN"
_CODE_FONT = "Consolas"
_CODE_FILL = "F2F2F2"
# A4 11906 twips minus two 72pt (1440 twips) margins.
_DEFAULT_CONTENT_WIDTH_TWIPS = 9026


CompiledDocument = tuple[Command, ...]


def _format_props(run: Run) -> dict[str, Any]:
    props: dict[str, Any] = {}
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


def _run_props(run: Run) -> dict[str, Any]:
    return {"text": run.text, **_format_props(run)}


def _append_inline(commands: list[Command], path: str, paragraph: Paragraph) -> None:
    hyperlink_index = 0
    for part in paragraph.parts:
        if isinstance(part, Break):
            commands.append(
                {
                    "command": "add",
                    "parent": path,
                    "type": "run",
                    "props": {"text": "\v"},
                }
            )
        elif part.href:
            hyperlink_index += 1
            commands.append(
                {
                    "command": "add",
                    "parent": path,
                    "type": "hyperlink",
                    "props": {"text": part.text, "url": part.href},
                }
            )
            format_props = _format_props(part)
            if format_props:
                commands.append(
                    {
                        "command": "set",
                        "path": f"{path}/hyperlink[{hyperlink_index}]/r[1]",
                        "props": format_props,
                    }
                )
        else:
            commands.append(
                {
                    "command": "add",
                    "parent": path,
                    "type": "run",
                    "props": _run_props(part),
                }
            )


def _paragraph_props(
    paragraph: Paragraph,
    th: PrintTheme,
    *,
    in_table: bool = False,
    in_list: bool = False,
    compact: bool = False,
    cell_header: bool = False,
) -> dict[str, Any]:
    props: dict[str, Any] = {"style": _PARAGRAPH_STYLES[paragraph.style]}
    if paragraph.align:
        props["align"] = paragraph.align
    if in_table:
        props.update(
            font=th.font_name,
            **{"font.ea": th.cjk_font_name},
            size=_DISCUSSION_CELL_FONT_SIZE if compact else _CELL_FONT_SIZE,
            lineSpacing="1x",
            spaceBefore="0pt",
            spaceAfter="0pt",
            firstLineIndent="0pt",
            firstLineChars=0,
        )
        if cell_header:
            props["bold"] = "true"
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
    compact: bool = False,
    keep_next: bool = False,
    cell_header: bool = False,
) -> None:
    props = _paragraph_props(
        paragraph,
        th,
        in_table=in_table,
        in_list=in_list,
        compact=compact,
        cell_header=cell_header,
    )
    if keep_next:
        props["keepNext"] = "true"
    commands.append({"command": "set", "path": path, "props": props})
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
                commands,
                content,
                level=level + 1,
                p_index=p_index,
                num_ids=num_ids,
                th=th,
            )
            continue
        p_index += 1
        path = _add_body_paragraph(commands, p_index)
        if block.task and first_paragraph:
            commands.append(
                {
                    "command": "add",
                    "parent": path,
                    "type": "sdt",
                    "props": {
                        "type": "checkbox",
                        "checked": str(item.checked).lower(),
                    },
                }
            )
            # 复选框 SDT 后补一个不换行空格：浏览器端靠 input 的 margin-right 留白，
            # 原生 DOCX 没有这段样式，不放分隔符会和正文首字（如「1.」）贴在一起。
            commands.append(
                {
                    "command": "add",
                    "parent": path,
                    "type": "run",
                    "props": {"text": "\u00a0"},
                }
            )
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


def _numbering_templates(th: PrintTheme) -> list[Command]:
    commands: list[Command] = []
    for abstract_id, fmt in ((0, "chineseLegalSimplified"), (1, "bullet")):
        props: dict[str, Any] = {
            "id": abstract_id,
            "type": "hybridMultilevel",
        }
        for level in range(9):
            marker = f"%{level + 1}、" if fmt == "chineseLegalSimplified" and level == 0 else None
            props.update(
                {
                    f"level{level}.format": fmt,
                    f"level{level}.text": marker or ("•" if fmt == "bullet" else f"%{level + 1}."),
                    f"level{level}.indent": th.list_indent + level * th.list_level_indent,
                    f"level{level}.hanging": th.list_hanging,
                }
            )
        commands.append(
            {
                "command": "add",
                "parent": "/numbering",
                "type": "abstractNum",
                "props": props,
            }
        )
    return commands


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
        abstract_id = 1 if not block.ordered else 0
        props: dict[str, Any] = {"id": num_id, "abstractNumId": abstract_id}
        if block.ordered:
            props[f"startOverride.{level}"] = block.start
        commands.append({"command": "add", "parent": "/numbering", "type": "num", "props": props})
    else:
        num_id = 0
    for item in block.items:
        p_index = _write_list_item(
            commands,
            item,
            block,
            level=level,
            num_id=num_id,
            num_ids=num_ids,
            p_index=p_index,
            th=th,
        )
    return p_index


def _resolve_grid_twips(requested: list[int]) -> tuple[int, ...]:
    specified = sum(requested)
    if specified > _DEFAULT_CONTENT_WIDTH_TWIPS:
        raise UnsupportedContentError("table column widths exceed the printable A4 content width")
    missing = sum(width == 0 for width in requested)
    if missing:
        remaining = _DEFAULT_CONTENT_WIDTH_TWIPS - specified
        if remaining < missing:
            raise UnsupportedContentError(
                "table leaves insufficient printable width for unspecified columns"
            )
        share, remainder = divmod(remaining, missing)
        iterator = iter(range(missing))
        requested = [
            width or share + (1 if next(iterator) < remainder else 0) for width in requested
        ]
    if any(width <= 0 for width in requested):
        raise UnsupportedContentError("table grid columns must all have positive widths")
    return tuple(requested)


def _table_grid_twips(table: Table) -> tuple[int, ...] | None:
    """Resolve partial ProseMirror widths against the A4 content width."""
    if not any(table.widths):
        return None
    requested = [round(width * 15) if width else 0 for width in table.widths]
    return _resolve_grid_twips(requested)


def _write_cell(
    commands: list[Command],
    cell: Cell,
    path: str,
    row_index: int,
    th: PrintTheme,
    *,
    compact: bool = False,
    plain_fill: bool = False,
) -> None:
    if plain_fill:
        # 意见书写区保留统一白底，不用斑马底纹伪装成数据表格。
        fill = th.table_row_fill
    else:
        fill = (
            th.table_header_fill
            if cell.header
            else th.table_row_fill
            if row_index % 2 == 0
            else th.table_alt_fill
        )
    props: dict[str, Any] = {"fill": fill, "valign": "top"}
    if cell.colspan > 1:
        props["colspan"] = cell.colspan
    if cell.rowspan is None:
        props["vmerge"] = "continue"
    elif cell.rowspan > 1:
        props["vmerge"] = "restart"
    commands.append({"command": "set", "path": path, "props": props})
    first, *rest = cell.paragraphs
    _write_paragraph(
        commands,
        f"{path}/p[1]",
        first,
        th,
        in_table=True,
        compact=compact,
        cell_header=cell.header,
    )
    for p_index, paragraph in enumerate(rest, 2):
        commands.append(
            {
                "command": "add",
                "parent": path,
                "type": "paragraph",
                "props": _paragraph_props(
                    paragraph,
                    th,
                    in_table=True,
                    compact=compact,
                    cell_header=cell.header,
                ),
            }
        )
        _append_inline(commands, f"{path}/p[{p_index}]", paragraph)


def _write_table(commands: list[Command], table: Table, table_index: int, th: PrintTheme) -> None:
    table_path = f"/body/tbl[{table_index}]"
    cols = table.column_count
    candidate_layout = table.layout == "discussion_candidates"
    notes_layout = table.layout == "discussion_notes"
    add_props: dict[str, Any] = {
        "rows": len(table.rows),
        "cols": cols,
        "width": "100%",
        "layout": "fixed",
    }
    grid_widths: tuple[int, ...] | None = None
    if candidate_layout:
        if cols != len(_DISCUSSION_COL_WIDTHS):
            raise ValueError("discussion_candidates layout requires exactly four columns")
        grid_widths = _DISCUSSION_COL_WIDTHS
        add_props["colWidths"] = ",".join(str(width) for width in grid_widths)
    elif (grid_widths := _table_grid_twips(table)) is not None:
        # ProseMirror stores CSS px at 96dpi; Word grid widths use twips.
        add_props["colWidths"] = ",".join(str(width) for width in grid_widths)
    commands.append(
        {
            "command": "add",
            "parent": "/body",
            "type": "table",
            "props": add_props,
        }
    )
    table_props: dict[str, Any] = {
        "style": th.table_style,
        "border.all": th.table_border,
        # 表单类专用表格（候选表、意见书写区）都用紧凑单元格内边距；
        # 通用 PrismDoc 表格保留主题阅读间距。
        "padding": 60 if candidate_layout or notes_layout else th.table_padding,
    }
    commands.append({"command": "set", "path": table_path, "props": table_props})
    for row_index, row in enumerate(table.rows, 1):
        row_path = f"{table_path}/tr[{row_index}]"
        row_props: dict[str, Any] = {}
        header_row = any(cell.header for cell in row.cells)
        if header_row:
            row_props["header"] = "true"
        if candidate_layout or notes_layout:
            row_props["cantSplit"] = "true"
        if notes_layout:
            row_props["height"] = _DISCUSSION_NOTE_ROW_HEIGHT
        if row_props:
            commands.append({"command": "set", "path": row_path, "props": row_props})
        grid_cursor = 0
        for cell_index, cell in enumerate(row.cells, 1):
            cell_path = f"{row_path}/tc[{cell_index}]"
            _write_cell(
                commands,
                cell,
                cell_path,
                row_index,
                th,
                compact=candidate_layout,
                plain_fill=notes_layout,
            )
            if grid_widths is not None:
                # 固定布局下每个单元格都要显式 tcW：仅有 tblGrid 时，部分阅读器
                # （macOS 快速预览、旧版 WPS）会把无内容单元格收缩到零宽。
                width_twips = sum(grid_widths[grid_cursor : grid_cursor + cell.colspan])
                commands.append(
                    {
                        "command": "set",
                        "path": cell_path,
                        "props": {"width": width_twips, "skipGridSync": "true"},
                    }
                )
            grid_cursor += cell.colspan
            if candidate_layout and header_row:
                for p_index in range(1, len(cell.paragraphs) + 1):
                    commands.append(
                        {
                            "command": "set",
                            "path": f"{cell_path}/p[{p_index}]",
                            "props": {"keepNext": "true"},
                        }
                    )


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
                "id": "CodeBlock",
                "name": "code block",
                "type": "paragraph",
                "basedOn": "Normal",
            },
        },
        {
            "command": "add",
            "parent": "/styles",
            "type": "style",
            "props": {"id": "Quote", "name": "quote", "type": "paragraph", "basedOn": "Normal"},
        },
        {
            "command": "add",
            "parent": "/styles",
            "type": "style",
            "props": {
                "id": "DiscussionCompact",
                "name": "discussion compact",
                "type": "paragraph",
                "basedOn": "Normal",
            },
        },
        {
            "command": "add",
            "parent": "/styles",
            "type": "style",
            "props": {
                "id": "DiscussionHeading",
                "name": "discussion heading",
                "type": "paragraph",
                "basedOn": "Normal",
            },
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
                # 通用中文排版契约：Normal 是所有段落样式的基样式，在此启用
                # 避头尾并标记中文语言，未显式覆盖的样式一并继承。
                "kinsoku": "true",
                "lang.ea": _EA_LANGUAGE,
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
        {
            "command": "set",
            "path": "/styles/DiscussionCompact",
            "props": {
                "font": th.font_name,
                "font.ea": th.cjk_font_name,
                "size": "8pt",
                "size.cs": "8pt",
                "lineSpacing": "1x",
                "spaceBefore": "0pt",
                "spaceAfter": "2pt",
                "firstLineIndent": "0pt",
                "firstLineChars": 0,
                # 紧凑表单段落不继承 Normal 的两端对齐：中文无空格时
                # justify 会把整行字距均匀拉开，形成稀疏难看的排版。
                "align": "left",
            },
        },
        {
            "command": "set",
            "path": "/styles/DiscussionHeading",
            "props": {
                "font": th.heading_font_name,
                "font.ea": th.heading_cjk_font_name,
                "size": _DISCUSSION_HEADING_SIZE,
                "size.cs": _DISCUSSION_HEADING_SIZE,
                "color": th.heading,
                "lineSpacing": "1x",
                "spaceBefore": "2pt",
                "spaceAfter": "1pt",
                "firstLineIndent": "0pt",
                "firstLineChars": 0,
                "align": "left",
                "keepNext": th.heading_keep_next,
            },
        },
    ]
    for style_id, size, title in (
        ("Heading1", th.heading_size, True),
        ("Heading2", th.heading2_size, False),
        ("Heading3", th.heading3_size, False),
        ("Heading4", th.heading3_size, False),
        ("Heading5", th.heading3_size, False),
        ("Heading6", th.heading3_size, False),
    ):
        font, cjk = (
            (th.title_font_name, th.title_cjk_font_name)
            if title
            else (th.heading_font_name, th.heading_cjk_font_name)
        )
        commands.append(
            {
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
            }
        )
    return commands


def compile_document(document: ExportDocument, th: PrintTheme) -> CompiledDocument:
    commands = [*_styles_and_page(th), *_numbering_templates(th)]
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
                commands,
                block,
                level=0,
                p_index=p_index,
                num_ids=num_ids,
                th=th,
            )
        elif isinstance(block, Table):
            table_index += 1
            _write_table(commands, block, table_index, th)
        elif isinstance(block, HorizontalRule):
            p_index += 1
            path = _add_body_paragraph(commands, p_index)
            commands.append(
                {
                    "command": "set",
                    "path": path,
                    "props": {
                        # Fourth descriptor is w:pBdr/w:bottom@w:space in points.
                        # Keep the empty rule paragraph compact and independent
                        # from Normal's 1.5x line spacing and 2-char first indent.
                        "pbdr.bottom": "single;6;BFBFBF;6",
                        "spaceBefore": "10pt",
                        "spaceAfter": "12pt",
                        "lineSpacing": "1x",
                        "firstLineIndent": "0pt",
                        "firstLineChars": 0,
                    },
                }
            )
        else:  # pragma: no cover - 类型系统已穷尽 Block
            raise TypeError(f"unsupported block: {type(block).__name__}")
    if document.footer:
        commands.append(
            {
                "command": "add",
                "parent": "/",
                "type": "footer",
                "props": {
                    "type": "default",
                    "text": document.footer,
                    "size": "8pt",
                    "align": "center",
                },
            }
        )
    return tuple(commands)
