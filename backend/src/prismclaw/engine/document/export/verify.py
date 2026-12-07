"""直接读取生成的 OOXML，验证内容而不是相信 OfficeCLI 的成功退出码。"""

from __future__ import annotations

import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from .model import (
    ExportDocument,
    HorizontalRule,
    ListBlock,
    Paragraph,
    Table,
    normalize_link,
    paragraph_fingerprint,
)
from .office import ExportError

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
W14 = "http://schemas.microsoft.com/office/word/2010/wordml"
PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
NS = {"w": W, "r": R, "w14": W14, "rel": PKG_REL}

_STYLE_TO_SOURCE = {
    "Normal": "body",
    "Heading1": "heading1",
    "Heading2": "heading2",
    "Heading3": "heading3",
    "CodeBlock": "code",
    "Quote": "quote",
}


class VerificationError(ExportError):
    """OOXML 回读结构或内容与源 IR 不一致。"""


@dataclass(frozen=True)
class Numbering:
    formats: dict[int, dict[int, str]]
    starts: dict[int, dict[int, int]]


def _qn(prefix: str, name: str) -> str:
    return f"{{{NS[prefix]}}}{name}"


def _attr(element: ET.Element, prefix: str, name: str) -> str | None:
    return element.get(_qn(prefix, name))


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
    abstracts: dict[int, dict[int, tuple[str, int]]] = {}
    for abstract in root.findall("w:abstractNum", NS):
        abstract_id = int(_attr(abstract, "w", "abstractNumId") or "-1")
        levels: dict[int, tuple[str, int]] = {}
        for level in abstract.findall("w:lvl", NS):
            ilvl = int(_attr(level, "w", "ilvl") or "0")
            fmt = _attr(_required_child(level, "w:numFmt", f"abstract {abstract_id}"), "w", "val")
            start_node = _child(level, "w:start")
            start = int(_attr(start_node, "w", "val") or "1") if start_node is not None else 1
            levels[ilvl] = (fmt or "", start)
        abstracts[abstract_id] = levels

    formats: dict[int, dict[int, str]] = {}
    starts: dict[int, dict[int, int]] = {}
    for num in root.findall("w:num", NS):
        num_id = int(_attr(num, "w", "numId") or "-1")
        abstract_ref = _required_child(num, "w:abstractNumId", f"num {num_id}")
        abstract_id = int(_attr(abstract_ref, "w", "val") or "-1")
        levels = abstracts.get(abstract_id, {})
        formats[num_id] = {level: fmt for level, (fmt, _) in levels.items()}
        starts[num_id] = {level: start for level, (_, start) in levels.items()}
        for override in num.findall("w:lvlOverride", NS):
            level = int(_attr(override, "w", "ilvl") or "0")
            start_node = _child(override, "w:startOverride")
            if start_node is not None:
                starts[num_id][level] = int(
                    _attr(start_node, "w", "val") or str(starts[num_id].get(level, 1))
                )
    return Numbering(formats, starts)


def _paragraph_style(paragraph: ET.Element) -> str:
    p_pr = _child(paragraph, "w:pPr")
    if p_pr is None:
        return "body"
    style_node = _child(p_pr, "w:pStyle")
    style_id = _attr(style_node, "w", "val") if style_node is not None else "Normal"
    return _STYLE_TO_SOURCE.get(style_id or "Normal", "body")


def _paragraph_numbering(paragraph: ET.Element) -> tuple[int, int] | None:
    num_pr = paragraph.find("w:pPr/w:numPr", NS)
    if num_pr is None:
        return None
    num_id_node = _child(num_pr, "w:numId")
    level_node = _child(num_pr, "w:ilvl")
    if num_id_node is None:
        return None
    return (
        int(_attr(num_id_node, "w", "val") or "0"),
        int(_attr(level_node, "w", "val") or "0") if level_node is not None else 0,
    )


def _paragraph_content(
    paragraph: ET.Element,
    relationships: dict[str, str],
    context: str,
) -> dict[str, Any]:
    """读取文本、段内换行、链接和复选框；忽略编号自动文本与 run 切分。"""
    chunks: list[str] = []
    links: list[str] = []
    checked: bool | None = None

    def walk(element: ET.Element) -> None:
        nonlocal checked
        tag = element.tag
        if tag == _qn("w", "hyperlink"):
            rel_id = _attr(element, "r", "id")
            target = relationships.get(rel_id or "")
            if not target:
                raise VerificationError(f"{context}: hyperlink missing relationship {rel_id!r}")
            normalized = normalize_link(target)
            if not links or links[-1] != normalized:
                links.append(normalized)
            for child in element:
                walk(child)
            return
        if tag == _qn("w14", "checkbox"):
            state = _child(element, "w14:checked")
            value = _attr(state, "w14", "val") if state is not None else None
            if value not in ("0", "1"):
                raise VerificationError(f"{context}: invalid checkbox state {value!r}")
            checked = value == "1"
            return
        if tag == _qn("w", "sdt") and element.find(".//w14:checkbox", NS) is not None:
            # SDT 同时携带状态属性与可见的 ☒/☐；只读取状态，不把符号计入正文。
            checkbox = element.find(".//w14:checkbox", NS)
            state = _child(checkbox, "w14:checked") if checkbox is not None else None
            value = _attr(state, "w14", "val") if state is not None else None
            if value not in ("0", "1"):
                raise VerificationError(f"{context}: invalid checkbox state {value!r}")
            checked = value == "1"
            return
        if tag == _qn("w", "br"):
            if _attr(element, "w", "type") in (None, "textWrapping"):
                chunks.append("\v")
            return
        if tag == _qn("w", "t"):
            chunks.append(element.text or "")
            return
        if tag == _qn("w", "tab"):
            chunks.append("\t")
            return
        for child in element:
            walk(child)

    # pPr 中可能有样式/编号，但没有正文文本；跳过它，避免把属性当内容。
    for child in paragraph:
        if child.tag != _qn("w", "pPr"):
            walk(child)
    return {
        "style": _paragraph_style(paragraph),
        "text": "".join(chunks),
        "links": links,
        "checked": checked,
    }


def _list_paragraph_count(block: ListBlock) -> int:
    return sum(
        sum(1 for content in item.content if isinstance(content, Paragraph))
        + sum(
            _list_paragraph_count(content)
            for content in item.content if isinstance(content, ListBlock)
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


def _verify_paragraph(
    actual: dict[str, Any],
    expected: dict[str, Any],
    context: str,
) -> None:
    for key in ("style", "text", "links"):
        if actual[key] != expected[key]:
            raise VerificationError(
                f"{context}: {key} mismatch: expected {expected[key]!r}, got {actual[key]!r}"
            )


def _verify_list(
    paragraphs: list[ET.Element],
    cursor: int,
    block: ListBlock,
    numbering: Numbering,
    relationships: dict[str, str],
    path: str,
    level: int,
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
                    paragraphs, cursor, content, numbering, relationships,
                    f"{item_path}/child[{child_index}]", level + 1,
                )
                continue
            paragraph_index += 1
            context = f"{item_path}/paragraph[{paragraph_index}]"
            if cursor >= len(paragraphs):
                raise VerificationError(f"{context}: missing body paragraph")
            paragraph = paragraphs[cursor]
            cursor += 1
            actual = _paragraph_content(paragraph, relationships, context)
            _verify_paragraph(actual, _expected_paragraph(content), context)
            num = _paragraph_numbering(paragraph)
            if block.task:
                expected_checked = item.checked if first_paragraph else None
                if actual["checked"] != expected_checked:
                    raise VerificationError(
                        f"{context}: checkbox expected {expected_checked}, "
                        f"got {actual['checked']}"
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
                actual_start = numbering.starts.get(num_id, {}).get(level)
                if actual_start != block.start:
                    raise VerificationError(
                        f"{context}: level {level} start expected {block.start}, "
                        f"got {actual_start}"
                    )
            elif num is not None:
                raise VerificationError(f"{context}: continuation paragraph repeats numPr")
            first_paragraph = False
    return cursor


def _expected_paragraph(paragraph: Paragraph) -> dict[str, Any]:
    return paragraph_fingerprint(paragraph)


def _verify_table(
    table: ET.Element,
    expected: Table,
    relationships: dict[str, str],
    path: str,
) -> None:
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
            raise VerificationError(
                f"{row_path}: header expected {expected_header}, got {header}"
            )
        for cell_index, (cell, expected_cell) in enumerate(
            zip(cells, expected_row.cells, strict=True), 1
        ):
            cell_path = f"{row_path}/tc[{cell_index}]"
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
                _verify_paragraph(actual, _expected_paragraph(expected_paragraph), context)


def verify_docx(path: Path, document: ExportDocument) -> None:
    try:
        with zipfile.ZipFile(path) as zf:
            xml = zf.read("word/document.xml")
            rels = _read_relationships(zf.read("word/_rels/document.xml.rels"))
            numbering = _read_numbering(zf.read("word/numbering.xml"))
    except (KeyError, zipfile.BadZipFile, ET.ParseError, OSError, ValueError) as exc:
        raise VerificationError(f"cannot read OOXML {path}: {exc}") from exc

    body = _required_child(ET.fromstring(xml), "w:body", "document")
    expected_kinds = _expected_body_kinds(document)
    actual_kinds = _actual_body_kinds(body)
    if actual_kinds != expected_kinds:
        position = next(
            (index for index, (expected, actual) in enumerate(
                zip(expected_kinds, actual_kinds, strict=False), 1,
            ) if expected != actual),
            min(len(expected_kinds), len(actual_kinds)) + 1,
        )
        raise VerificationError(
            f"/body child[{position}]: expected block order {expected_kinds}, "
            f"got {actual_kinds}"
        )
    paragraphs = _body_paragraphs(body)
    tables = _tables(body)
    cursor = 0
    table_cursor = 0
    for block_index, block in enumerate(document.blocks, 1):
        if isinstance(block, Paragraph):
            context = f"/body/p[{cursor + 1}] block {block_index}"
            if cursor >= len(paragraphs):
                raise VerificationError(f"{context}: missing paragraph")
            actual = _paragraph_content(paragraphs[cursor], rels, context)
            _verify_paragraph(actual, _expected_paragraph(block), context)
            cursor += 1
        elif isinstance(block, ListBlock):
            cursor = _verify_list(
                paragraphs, cursor, block, numbering, rels, f"block[{block_index}]", 0,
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
