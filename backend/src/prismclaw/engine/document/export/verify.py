"""直接读取生成的 OOXML，验证内容而不是相信 OfficeCLI 的成功退出码。"""

from __future__ import annotations

import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from .model import (
    Break,
    Cell,
    ExportDocument,
    HorizontalRule,
    ListBlock,
    Paragraph,
    Table,
    normalize_link,
)
from .office import ExportError

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
W14 = "http://schemas.microsoft.com/office/word/2010/wordml"
PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
XML = "http://www.w3.org/XML/1998/namespace"
NS = {"w": W, "r": R, "w14": W14, "rel": PKG_REL}

_CODE_FILL = "F2F2F2"
_STYLE_TO_SOURCE = {
    "Normal": "body",
    "Heading1": "heading1",
    "Heading2": "heading2",
    "Heading3": "heading3",
    "Heading4": "heading4",
    "Heading5": "heading5",
    "Heading6": "heading6",
    "CodeBlock": "code",
    "Quote": "quote",
    "DiscussionCompact": "discussion_compact",
}


class VerificationError(ExportError):
    """OOXML 回读结构或内容与源 IR 不一致。"""


@dataclass(frozen=True)
class Numbering:
    formats: dict[int, dict[int, str]]
    starts: dict[int, dict[int, int]]
    texts: dict[int, dict[int, str]]


def _qn(prefix: str, name: str) -> str:
    return f"{{{NS[prefix]}}}{name}"


def _attr(element: ET.Element, prefix: str, name: str) -> str | None:
    return element.get(_qn(prefix, name))


def _positive_decimal(element: ET.Element, prefix: str, name: str, context: str) -> int:
    raw = _attr(element, prefix, name)
    if raw is None or not raw.isascii() or not raw.isdigit() or int(raw) < 1:
        raise VerificationError(f"{context}: w:{name} must be a positive integer, got {raw!r}")
    return int(raw)


def _child(element: ET.Element, path: str) -> ET.Element | None:
    return element.find(path, NS)


def _required_child(element: ET.Element, path: str, context: str) -> ET.Element:
    found = _child(element, path)
    if found is None:
        raise VerificationError(f"{context}: missing {path}")
    return found


def _read_relationships(xml: bytes) -> dict[str, str]:
    root = ET.fromstring(xml)
    return {
        rel.get("Id", ""): rel.get("Target", "")
        for rel in root.findall("rel:Relationship", NS)
        if rel.get("Id")
    }


def _read_numbering(xml: bytes) -> Numbering:
    root = ET.fromstring(xml)
    abstracts: dict[int, dict[int, tuple[str, int, str]]] = {}
    for abstract in root.findall("w:abstractNum", NS):
        abstract_id = int(_attr(abstract, "w", "abstractNumId") or "-1")
        levels: dict[int, tuple[str, int, str]] = {}
        for level_node in abstract.findall("w:lvl", NS):
            ilvl = int(_attr(level_node, "w", "ilvl") or "0")
            fmt_node = _required_child(
                level_node,
                "w:numFmt",
                f"abstract {abstract_id}",
            )
            fmt = _attr(fmt_node, "w", "val")
            start_node = _child(level_node, "w:start")
            start = int(_attr(start_node, "w", "val") or "1") if start_node is not None else 1
            text_node = _required_child(
                level_node,
                "w:lvlText",
                f"abstract {abstract_id} level {ilvl}",
            )
            text = _attr(text_node, "w", "val") or ""
            levels[ilvl] = (fmt or "", start, text)
        abstracts[abstract_id] = levels

    formats: dict[int, dict[int, str]] = {}
    starts: dict[int, dict[int, int]] = {}
    texts: dict[int, dict[int, str]] = {}
    for num in root.findall("w:num", NS):
        num_id = int(_attr(num, "w", "numId") or "-1")
        abstract_ref = _required_child(num, "w:abstractNumId", f"num {num_id}")
        abstract_id = int(_attr(abstract_ref, "w", "val") or "-1")
        levels = abstracts.get(abstract_id, {})
        formats[num_id] = {level: fmt for level, (fmt, _, _) in levels.items()}
        starts[num_id] = {level: start for level, (_, start, _) in levels.items()}
        texts[num_id] = {level: text for level, (_, _, text) in levels.items()}
        for override in num.findall("w:lvlOverride", NS):
            override_level = int(_attr(override, "w", "ilvl") or "0")
            start_node = _child(override, "w:startOverride")
            if start_node is not None:
                starts[num_id][override_level] = int(
                    _attr(start_node, "w", "val") or str(starts[num_id].get(override_level, 1))
                )
    return Numbering(formats, starts, texts)


def _paragraph_style(paragraph: ET.Element, context: str) -> str:
    p_pr = _child(paragraph, "w:pPr")
    if p_pr is None:
        return "body"
    style_nodes = p_pr.findall("w:pStyle", NS)
    if len(style_nodes) > 1:
        raise VerificationError(f"{context}: duplicate pStyle")
    style_node = style_nodes[0] if style_nodes else None
    style_id = _attr(style_node, "w", "val") if style_node is not None else "Normal"
    style_id = style_id or "Normal"
    if style_id not in _STYLE_TO_SOURCE:
        raise VerificationError(f"{context}: unknown paragraph style {style_id!r}")
    return _STYLE_TO_SOURCE[style_id]


def _paragraph_numbering(paragraph: ET.Element) -> tuple[int, int] | None:
    num_pr = paragraph.find("w:pPr/w:numPr", NS)
    if num_pr is None:
        return None
    num_id_node = _child(num_pr, "w:numId")
    level_node = _child(num_pr, "w:ilvl")
    if num_id_node is None:
        raise VerificationError("numPr is missing required numId")
    return (
        int(_attr(num_id_node, "w", "val") or "0"),
        int(_attr(level_node, "w", "val") or "0") if level_node is not None else 0,
    )


def _on_off(r_pr: ET.Element | None, name: str) -> bool:
    if r_pr is None:
        return False
    node = _child(r_pr, f"w:{name}")
    if node is None:
        return False
    return _attr(node, "w", "val") not in ("0", "false", "off")


def _run_format(run: ET.Element) -> tuple[Any, ...]:
    r_pr = _child(run, "w:rPr")
    underline = _child(r_pr, "w:u") if r_pr is not None else None
    underline_value = _attr(underline, "w", "val") if underline is not None else None
    shading = _child(r_pr, "w:shd") if r_pr is not None else None
    fill = (_attr(shading, "w", "fill") or "").upper() if shading is not None else ""
    fonts = _child(r_pr, "w:rFonts") if r_pr is not None else None
    font = (_attr(fonts, "w", "ascii") or "").lower() if fonts is not None else ""
    return (
        _on_off(r_pr, "b"),
        _on_off(r_pr, "i"),
        _on_off(r_pr, "strike"),
        underline_value,
        fill,
        font == "consolas",
    )


def _paragraph_content(
    paragraph: ET.Element,
    relationships: dict[str, str],
    context: str,
) -> dict[str, Any]:
    """按 XML 子节点顺序读取文本、换行、链接、格式和复选框。"""
    chunks: list[str] = []
    links: list[tuple[int, int, str]] = []
    formats: list[tuple[str, tuple[Any, ...]]] = []
    checked: bool | None = None
    position = 0

    def append_text(text: str) -> None:
        nonlocal position
        chunks.append(text)
        position += len(text)

    def read_checkbox(checkbox: ET.Element) -> None:
        nonlocal checked
        if checked is not None:
            raise VerificationError(f"{context}: duplicate checkbox")
        state = _child(checkbox, "w14:checked")
        value = _attr(state, "w14", "val") if state is not None else None
        if value not in ("0", "1"):
            raise VerificationError(f"{context}: invalid checkbox state {value!r}")
        checked = value == "1"

    def walk(element: ET.Element) -> None:
        tag = element.tag
        if tag == _qn("w", "hyperlink"):
            rel_id = _attr(element, "r", "id")
            anchor = _attr(element, "w", "anchor")
            if rel_id:
                target = relationships.get(rel_id)
                if not target:
                    raise VerificationError(f"{context}: hyperlink missing relationship {rel_id!r}")
            elif anchor:
                target = f"#{anchor}"
            else:
                raise VerificationError(f"{context}: hyperlink has neither URL nor anchor")
            start = position
            for child in element:
                walk(child)
            links.append((start, position, normalize_link(target)))
            return
        if tag == _qn("w", "r"):
            run_format = _run_format(element)
            for child in element:
                if child.tag == _qn("w", "t"):
                    text = child.text or ""
                    if (text[:1].isspace() or text[-1:].isspace()) and child.get(
                        f"{{{XML}}}space"
                    ) != "preserve":
                        raise VerificationError(
                            f"{context}: whitespace text lacks xml:space=preserve"
                        )
                    if text:
                        append_text(text)
                        formats.append((text, run_format))
                elif child.tag == _qn("w", "br"):
                    break_type = _attr(child, "w", "type")
                    if break_type not in (None, "textWrapping"):
                        raise VerificationError(f"{context}: unexpected break type {break_type!r}")
                    append_text("\v")
                elif child.tag == _qn("w", "tab"):
                    append_text("\t")
            return
        if tag == _qn("w14", "checkbox"):
            read_checkbox(element)
            return
        if tag == _qn("w", "sdt"):
            checkbox = element.find(".//w14:checkbox", NS)
            if checkbox is not None:
                # SDT 同时携带状态属性与可见的 ☒/☐；只读状态，不计入正文。
                read_checkbox(checkbox)
                return
        if tag == _qn("w", "br"):
            break_type = _attr(element, "w", "type")
            if break_type not in (None, "textWrapping"):
                raise VerificationError(f"{context}: unexpected break type {break_type!r}")
            append_text("\v")
            return
        if tag == _qn("w", "t"):
            append_text(element.text or "")
            return
        if tag == _qn("w", "tab"):
            append_text("\t")
            return
        for child in element:
            walk(child)

    # pPr 中可能有样式/编号，但没有正文文本；跳过它，避免把属性当内容。
    for child in paragraph:
        if child.tag != _qn("w", "pPr"):
            walk(child)
    return {
        "style": _paragraph_style(paragraph, context),
        "text": "".join(chunks),
        "links": links,
        "formats": formats,
        "align": _paragraph_align(paragraph),
        "checked": checked,
    }


def _paragraph_align(paragraph: ET.Element) -> str | None:
    p_pr = _child(paragraph, "w:pPr")
    jc = _child(p_pr, "w:jc") if p_pr is not None else None
    value = _attr(jc, "w", "val") if jc is not None else None
    return {"both": "justify"}.get(value or "", value)


def _list_paragraph_count(block: ListBlock) -> int:
    return sum(
        sum(1 for content in item.content if isinstance(content, Paragraph))
        + sum(
            _list_paragraph_count(content)
            for content in item.content
            if isinstance(content, ListBlock)
        )
        for item in block.items
    )


def _expected_body_kinds(document: ExportDocument) -> list[str]:
    kinds: list[str] = []
    for block in document.blocks:
        if isinstance(block, Table):
            kinds.append("tbl")
        elif isinstance(block, ListBlock):
            kinds.extend(["p"] * _list_paragraph_count(block))
        else:
            kinds.append("p")
    return kinds


def _actual_body_kinds(body: ET.Element) -> list[str]:
    kinds: list[str] = []
    for child in body:
        if child.tag == _qn("w", "sectPr"):
            continue
        if child.tag == _qn("w", "p"):
            kinds.append("p")
        elif child.tag == _qn("w", "tbl"):
            kinds.append("tbl")
        else:
            kinds.append(child.tag.rsplit("}", 1)[-1])
    return kinds


def _body_paragraphs(body: ET.Element) -> list[ET.Element]:
    return [child for child in body if child.tag == _qn("w", "p")]


def _tables(body: ET.Element) -> list[ET.Element]:
    return [child for child in body if child.tag == _qn("w", "tbl")]


def _expected_paragraph(paragraph: Paragraph) -> dict[str, Any]:
    links: list[tuple[int, int, str]] = []
    formats: list[tuple[str, tuple[Any, ...]]] = []
    position = 0
    for part in paragraph.parts:
        if isinstance(part, Break):
            position += 1
            continue
        if part.href:
            links.append((position, position + len(part.text), normalize_link(part.href)))
        fill = part.highlight or (_CODE_FILL if "code" in part.marks else "")
        formats.append(
            (
                part.text.replace("\t", ""),
                (
                    "bold" in part.marks,
                    "italic" in part.marks,
                    "strike" in part.marks,
                    "single" if "underline" in part.marks or part.href else None,
                    fill,
                    "code" in part.marks,
                ),
            )
        )
        position += len(part.text)
    text = "".join("\v" if isinstance(part, Break) else part.text for part in paragraph.parts)
    return {
        "style": paragraph.style,
        "text": text,
        "links": links,
        "formats": formats,
        "align": paragraph.align,
    }


def _normalize_links(
    links: list[tuple[int, int, str]],
) -> list[tuple[int, int, str]]:
    merged: list[tuple[int, int, str]] = []
    for start, end, target in links:
        if merged and merged[-1][1] == start and merged[-1][2] == target:
            previous_start, _, previous_target = merged[-1]
            merged[-1] = (previous_start, end, previous_target)
        else:
            merged.append((start, end, target))
    return merged


def _normalize_formats(
    parts: list[tuple[str, tuple[Any, ...]]],
) -> list[tuple[str, tuple[Any, ...]]]:
    merged: list[tuple[str, tuple[Any, ...]]] = []
    for text, fmt in parts:
        if not text:
            continue
        if merged and merged[-1][1] == fmt:
            merged[-1] = (merged[-1][0] + text, fmt)
        else:
            merged.append((text, fmt))
    return merged


def _verify_plain_paragraph(paragraph: ET.Element, actual: dict[str, Any], context: str) -> None:
    if _paragraph_numbering(paragraph) is not None:
        raise VerificationError(f"{context}: unexpected numbering on non-list paragraph")
    if actual["checked"] is not None:
        raise VerificationError(f"{context}: unexpected checkbox on non-task paragraph")


def _verify_paragraph(
    actual: dict[str, Any],
    expected: Paragraph,
    context: str,
    *,
    leading_spacer: bool = False,
    force_bold: bool = False,
) -> None:
    expected_values = _expected_paragraph(expected)
    if force_bold:
        expected_values["formats"] = [
            (text, (True, *formats[1:])) for text, formats in expected_values["formats"]
        ]
    actual_links = _normalize_links(actual["links"])
    expected_links = _normalize_links(expected_values["links"])
    actual_formats = _normalize_formats(actual["formats"])
    expected_formats = _normalize_formats(expected_values["formats"])
    actual_values = dict(actual)
    # 编译器在原生复选框后插入一个 NBSP 做视觉间隔；它不属于源文档正文。
    # _normalize_formats 会把同格式的 NBSP 与首段合并，需同时从 formats 里剔除。
    if leading_spacer:
        actual_values["text"] = actual_values["text"].removeprefix("\u00a0")
        if actual_formats and actual_formats[0][0].startswith("\u00a0"):
            first_text, first_format = actual_formats[0]
            remainder = first_text.removeprefix("\u00a0")
            actual_formats = ([(remainder, first_format)] if remainder else []) + list(
                actual_formats[1:]
            )
    for key in ("style", "text", "align"):
        if actual_values[key] != expected_values[key]:
            raise VerificationError(
                f"{context}: {key} mismatch: "
                f"expected {expected_values[key]!r}, got {actual_values[key]!r}"
            )
    if actual_links != expected_links:
        raise VerificationError(
            f"{context}: links mismatch: expected {expected_links!r}, got {actual_links!r}"
        )
    if actual_formats != expected_formats:
        raise VerificationError(
            f"{context}: formats mismatch: expected {expected_formats!r}, got {actual_formats!r}"
        )


def _verify_list(
    paragraphs: list[ET.Element],
    cursor: int,
    block: ListBlock,
    numbering: Numbering,
    relationships: dict[str, str],
    path: str,
    level: int,
    used_num_ids: set[int],
    expected_num_id: int | None = None,
) -> int:
    if level > 8:
        raise VerificationError(f"{path}: list level {level} exceeds OOXML limit")
    for item_index, item in enumerate(block.items, 1):
        item_path = f"{path}/item[{item_index}]"
        first_paragraph = True
        paragraph_index = 0
        child_index = 0
        for content in item.content:
            if isinstance(content, ListBlock):
                child_index += 1
                cursor = _verify_list(
                    paragraphs,
                    cursor,
                    content,
                    numbering,
                    relationships,
                    f"{item_path}/child[{child_index}]",
                    level + 1,
                    used_num_ids,
                )
                continue
            paragraph_index += 1
            context = f"{item_path}/paragraph[{paragraph_index}]"
            if cursor >= len(paragraphs):
                raise VerificationError(f"{context}: missing body paragraph")
            paragraph = paragraphs[cursor]
            cursor += 1
            actual = _paragraph_content(paragraph, relationships, context)
            _verify_paragraph(
                actual,
                content,
                context,
                leading_spacer=bool(block.task and first_paragraph),
            )
            num = _paragraph_numbering(paragraph)
            if block.task:
                expected_checked = item.checked if first_paragraph else None
                if actual["checked"] != expected_checked:
                    raise VerificationError(
                        f"{context}: checkbox expected {expected_checked}, got {actual['checked']}"
                    )
                if num is not None:
                    raise VerificationError(
                        f"{context}: task paragraph must not use auto numbering"
                    )
            elif first_paragraph:
                if num is None:
                    raise VerificationError(f"{context}: missing numPr")
                num_id, actual_level = num
                if expected_num_id is None:
                    if num_id in used_num_ids:
                        raise VerificationError(
                            f"{context}: numId {num_id} is reused by another list instance"
                        )
                    used_num_ids.add(num_id)
                    expected_num_id = num_id
                elif num_id != expected_num_id:
                    raise VerificationError(
                        f"{context}: numId {num_id} != list instance {expected_num_id}"
                    )
                if actual_level != level:
                    raise VerificationError(
                        f"{context}: list level expected {level}, got {actual_level}"
                    )
                expected_format = "bullet" if not block.ordered else "chineseLegalSimplified"
                actual_format = numbering.formats.get(num_id, {}).get(level)
                if actual_format != expected_format:
                    raise VerificationError(
                        f"{context}: numId {num_id} level {level} format {actual_format!r} "
                        f"!= {expected_format!r}"
                    )
                expected_text = (
                    "•" if not block.ordered else ("%1、" if level == 0 else f"%{level + 1}.")
                )
                actual_text = numbering.texts.get(num_id, {}).get(level)
                if actual_text != expected_text:
                    raise VerificationError(
                        f"{context}: marker text expected {expected_text!r}, got {actual_text!r}"
                    )
                actual_start = numbering.starts.get(num_id, {}).get(level)
                if actual_start != block.start:
                    raise VerificationError(
                        f"{context}: level {level} start expected {block.start}, got {actual_start}"
                    )
            elif num is not None:
                raise VerificationError(f"{context}: continuation paragraph repeats numPr")
            if not block.task and actual["checked"] is not None:
                raise VerificationError(f"{context}: unexpected checkbox on non-task list item")
            first_paragraph = False
    return cursor


def _expected_grid_twips(table: Table) -> tuple[int, ...] | None:
    if table.layout == "discussion_candidates":
        return (1440, 2700, 2700, 2160)
    if not any(table.widths):
        return None
    requested = [round(width * 15) if width else 0 for width in table.widths]
    missing = sum(width == 0 for width in requested)
    if missing:
        share, remainder = divmod(9026 - sum(requested), missing)
        iterator = iter(range(missing))
        requested = [
            width or share + (1 if next(iterator) < remainder else 0) for width in requested
        ]
    return tuple(requested)


def _verify_table_geometry(
    table: ET.Element,
    expected: Table,
    path: str,
) -> tuple[int, ...] | None:
    grid = _child(table, "w:tblGrid")
    if grid is None:
        raise VerificationError(f"{path}: missing w:tblGrid")
    columns = grid.findall("w:gridCol", NS)
    if len(columns) != expected.column_count:
        raise VerificationError(
            f"{path}/tblGrid: expected {expected.column_count} columns, got {len(columns)}"
        )
    widths = _expected_grid_twips(expected)
    if widths is not None:
        actual = [_attr(column, "w", "w") for column in columns]
        wanted = [str(width) for width in widths]
        if actual != wanted:
            raise VerificationError(f"{path}/tblGrid: expected widths {wanted}, got {actual}")
    return widths


def _verify_cell_geometry(
    cell: ET.Element,
    expected: Cell,
    path: str,
    widths: tuple[int, ...] | None,
    grid_cursor: int,
    *,
    require_cell_width: bool,
) -> None:
    properties = _child(cell, "w:tcPr")
    span = None if properties is None else _child(properties, "w:gridSpan")
    actual_span = _positive_decimal(span, "w", "val", f"{path}/gridSpan") if span is not None else 1
    if actual_span != expected.colspan:
        raise VerificationError(f"{path}: gridSpan expected {expected.colspan}, got {actual_span}")

    merge = None if properties is None else _child(properties, "w:vMerge")
    raw_merge = None if merge is None else _attr(merge, "w", "val")
    if raw_merge == "":
        raise VerificationError(f"{path}/vMerge: w:val must be restart or continue")
    merge_value = "continue" if merge is not None and raw_merge is None else raw_merge
    expected_merge = (
        None if expected.rowspan == 1 else "continue" if expected.rowspan is None else "restart"
    )
    if merge_value != expected_merge:
        raise VerificationError(f"{path}: vMerge expected {expected_merge!r}, got {merge_value!r}")

    if widths is not None:
        width = None if properties is None else _child(properties, "w:tcW")
        if width is None and not require_cell_width:
            return
        actual_width = None if width is None else _attr(width, "w", "w")
        actual_type = None if width is None else _attr(width, "w", "type")
        expected_width = sum(widths[grid_cursor : grid_cursor + expected.colspan])
        if actual_width != str(expected_width) or actual_type != "dxa":
            raise VerificationError(
                f"{path}: tcW expected {expected_width}/dxa, got {actual_width}/{actual_type}"
            )


def _verify_table(
    table: ET.Element,
    expected: Table,
    relationships: dict[str, str],
    path: str,
) -> None:
    grid_widths = _verify_table_geometry(table, expected, path)
    rows = table.findall("w:tr", NS)
    if len(rows) != len(expected.rows):
        raise VerificationError(f"{path}: expected {len(expected.rows)} rows, got {len(rows)}")
    for row_index, (row, expected_row) in enumerate(zip(rows, expected.rows, strict=True), 1):
        row_path = f"{path}/tr[{row_index}]"
        cells = row.findall("w:tc", NS)
        if len(cells) != len(expected_row.cells):
            raise VerificationError(
                f"{row_path}: expected {len(expected_row.cells)} cells, got {len(cells)}"
            )
        tr_pr = _child(row, "w:trPr")
        header = tr_pr is not None and _child(tr_pr, "w:tblHeader") is not None
        expected_header = any(cell.header for cell in expected_row.cells)
        if header != expected_header:
            raise VerificationError(f"{row_path}: header expected {expected_header}, got {header}")
        grid_cursor = 0
        for cell_index, (cell, expected_cell) in enumerate(
            zip(cells, expected_row.cells, strict=True), 1
        ):
            cell_path = f"{row_path}/tc[{cell_index}]"
            _verify_cell_geometry(
                cell,
                expected_cell,
                cell_path,
                grid_widths,
                grid_cursor,
                require_cell_width=expected.layout != "discussion_candidates",
            )
            grid_cursor += expected_cell.colspan
            paragraphs = cell.findall("w:p", NS)
            if len(paragraphs) != len(expected_cell.paragraphs):
                missing_path = f"{cell_path}/p[{len(paragraphs) + 1}]"
                raise VerificationError(
                    f"{missing_path}: expected {len(expected_cell.paragraphs)} paragraphs, "
                    f"got {len(paragraphs)}"
                )
            for p_index, (paragraph, expected_paragraph) in enumerate(
                zip(paragraphs, expected_cell.paragraphs, strict=True), 1
            ):
                context = f"{cell_path}/p[{p_index}]"
                actual = _paragraph_content(paragraph, relationships, context)
                _verify_paragraph(
                    actual,
                    expected_paragraph,
                    context,
                    force_bold=expected_cell.header,
                )
                _verify_plain_paragraph(paragraph, actual, context)


def verify_docx(path: Path, document: ExportDocument) -> None:
    try:
        with zipfile.ZipFile(path) as zf:
            xml = zf.read("word/document.xml")
            rels = _read_relationships(zf.read("word/_rels/document.xml.rels"))
            numbering = _read_numbering(zf.read("word/numbering.xml"))
    except (KeyError, zipfile.BadZipFile, ET.ParseError, OSError, ValueError) as exc:
        raise VerificationError(f"cannot read OOXML {path}: {exc}") from exc

    try:
        document_root = ET.fromstring(xml)
    except ET.ParseError as exc:
        raise VerificationError(f"cannot parse word/document.xml: {exc}") from exc
    body = _required_child(document_root, "w:body", "document")
    expected_kinds = _expected_body_kinds(document)
    actual_kinds = _actual_body_kinds(body)
    if actual_kinds != expected_kinds:
        position = next(
            (
                index
                for index, (expected, actual) in enumerate(
                    zip(expected_kinds, actual_kinds, strict=False),
                    1,
                )
                if expected != actual
            ),
            min(len(expected_kinds), len(actual_kinds)) + 1,
        )
        raise VerificationError(
            f"/body child[{position}]: expected block order {expected_kinds}, got {actual_kinds}"
        )
    paragraphs = _body_paragraphs(body)
    tables = _tables(body)
    cursor = 0
    table_cursor = 0
    used_num_ids: set[int] = set()
    for block_index, block in enumerate(document.blocks, 1):
        if isinstance(block, Paragraph):
            context = f"/body/p[{cursor + 1}] block {block_index}"
            if cursor >= len(paragraphs):
                raise VerificationError(f"{context}: missing paragraph")
            paragraph_node = paragraphs[cursor]
            actual = _paragraph_content(paragraph_node, rels, context)
            _verify_paragraph(actual, block, context)
            _verify_plain_paragraph(paragraph_node, actual, context)
            cursor += 1
        elif isinstance(block, ListBlock):
            cursor = _verify_list(
                paragraphs,
                cursor,
                block,
                numbering,
                rels,
                f"block[{block_index}]",
                0,
                used_num_ids,
            )
        elif isinstance(block, Table):
            table_cursor += 1
            if table_cursor > len(tables):
                raise VerificationError(f"/body/tbl[{table_cursor}]: missing table")
            _verify_table(tables[table_cursor - 1], block, rels, f"/body/tbl[{table_cursor}]")
        elif isinstance(block, HorizontalRule):
            context = f"/body/p[{cursor + 1}] hr block {block_index}"
            if cursor >= len(paragraphs):
                raise VerificationError(f"{context}: missing horizontal rule paragraph")
            actual = _paragraph_content(paragraphs[cursor], rels, context)
            _verify_plain_paragraph(paragraphs[cursor], actual, context)
            if actual["text"] or actual["links"] or actual["checked"] is not None:
                raise VerificationError(f"{context}: horizontal rule contains inline content")
            p_pr = _child(paragraphs[cursor], "w:pPr")
            p_bdr = _child(p_pr, "w:pBdr") if p_pr is not None else None
            if p_bdr is None or _child(p_bdr, "w:bottom") is None:
                raise VerificationError(f"{context}: missing bottom border")
            cursor += 1
        else:
            raise VerificationError(f"block {block_index}: unsupported IR block {type(block)}")

    if cursor != len(paragraphs):
        raise VerificationError(
            f"body: expected {cursor} top-level paragraphs, got {len(paragraphs)}"
        )
    if table_cursor != len(tables):
        raise VerificationError(f"body: expected {table_cursor} tables, got {len(tables)}")
