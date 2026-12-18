#!/usr/bin/env python3
"""Independent PrismDoc JSON -> ExportDocument -> DOCX/CSS layout probe.

Audit-only: constructs synthetic documents, calls the existing exporter, and
records source/IR/OOXML facts plus static frontend cascade facts. It does not
render pages or treat declared degradation as an unexpected defect.

Run with conda pyclaw:
    conda run -n pyclaw python backend/tests/engine/document/prismdoc_layout_probe.py
"""

from __future__ import annotations

import argparse
import collections
import dataclasses
import hashlib
import io
import json
import platform
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[4]
BACKEND_SRC = ROOT / "backend" / "src"
if str(BACKEND_SRC) not in sys.path:
    sys.path.insert(0, str(BACKEND_SRC))

from prismclaw.engine.document.export.compile import compile_document  # noqa: E402
from prismclaw.engine.document.export.model import (  # noqa: E402
    parse_document,
)
from prismclaw.engine.document.export.ooxml import to_docx  # noqa: E402
from prismclaw.engine.document.export.theme import get_theme  # noqa: E402
from prismclaw.schema.shared.exceptions import UnsupportedContentError  # noqa: E402

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
NS = {"w": W}


def qname(name: str) -> str:
    return f"{{{W}}}{name}"


OUT_DIR = ROOT / ".trae/specs/document-layout-audit/evidence"


def text(value: str, *marks: dict[str, Any]) -> dict[str, Any]:
    node: dict[str, Any] = {"type": "text", "text": value}
    if marks:
        node["marks"] = list(marks)
    return node


def paragraph(*children: dict[str, Any], **attrs: Any) -> dict[str, Any]:
    node: dict[str, Any] = {"type": "paragraph", "content": list(children)}
    if attrs:
        node["attrs"] = attrs
    return node


def heading(level: int, value: str) -> dict[str, Any]:
    return {
        "type": "heading",
        "attrs": {"level": level},
        "content": [text(value)],
    }


def item(*content: dict[str, Any], kind: str = "listItem", **attrs: Any) -> dict[str, Any]:
    node: dict[str, Any] = {"type": kind, "content": list(content)}
    if attrs:
        node["attrs"] = attrs
    return node


def listing(kind: str, *items: dict[str, Any], **attrs: Any) -> dict[str, Any]:
    node: dict[str, Any] = {"type": kind, "content": list(items)}
    if attrs:
        node["attrs"] = attrs
    return node


def cell(
    value: str | list[dict[str, Any]],
    *,
    header: bool = False,
    attrs: dict[str, Any] | None = None,
) -> dict[str, Any]:
    content = value if isinstance(value, list) else [paragraph(text(value))]
    node: dict[str, Any] = {
        "type": "tableHeader" if header else "tableCell",
        "content": content,
    }
    if attrs:
        node["attrs"] = attrs
    return node


def row(*cells: dict[str, Any]) -> dict[str, Any]:
    return {"type": "tableRow", "content": list(cells)}


def table(*rows: dict[str, Any]) -> dict[str, Any]:
    return {"type": "table", "content": list(rows)}


def document(*blocks: dict[str, Any]) -> dict[str, Any]:
    return {"type": "doc", "content": list(blocks)}


def cases() -> dict[str, dict[str, Any]]:
    headings = document(
        *[heading(level, f"H{level} 标题 / Heading {level}") for level in range(1, 7)]
    )
    mixed = document(
        paragraph(
            text("中文与 English 混排，"),
            text("粗体", {"type": "bold"}),
            text("、"),
            text("code", {"type": "code"}),
            text("、第二行"),
            {"type": "hardBreak"},
            text("hardBreak 后仍然属于同一段；"),
            text("  preserve spaces  ", {"type": "italic"}),
        )
    )
    ordinary = document(
        paragraph(text("普通段一：PrismDoc JSON 直达 OOXML，不经过 Markdown。")),
        paragraph(text("普通段二：ABC 123，标点与空格保留。"), textAlign="justify"),
    )
    nested = listing(
        "orderedList",
        item(
            paragraph(text("第四项首段，应带 start=4 的编号。")),
            paragraph(text("列表项续段：不应重复编号，但仍是独立段落。")),
            listing(
                "bulletList",
                item(paragraph(text("嵌套无序项 A"))),
                item(paragraph(text("嵌套无序项 B"))),
            ),
            listing(
                "orderedList",
                item(paragraph(text("嵌套有序项，start=7"))),
                start=7,
            ),
        ),
        item(paragraph(text("第五项"))),
        start=4,
    )
    layout_attrs = table(
        row(
            cell("表头 A", header=True, attrs={"colspan": 2, "colwidth": [3000, 3000]}),
            cell("表头 B", header=True),
            cell("表头 C", header=True),
        ),
        row(
            cell("rowspan 属性", attrs={"rowspan": 2}),
            cell([paragraph(text("单元格第一段")), paragraph(text("单元格续段"))]),
            cell("C2"),
        ),
        row(cell("A3"), cell("B3"), cell("C3", attrs={"colwidth": [1800]})),
    )
    # Real merged tables commonly have fewer tc elements in a colspan/rowspan row.
    ragged_merged = table(
        row(
            cell("逻辑跨两列", attrs={"colspan": 2}),
            cell("第三列"),
        ),
        row(cell("A2"), cell("B2"), cell("C2")),
    )
    long_rows = [
        row(
            cell("序号", header=True),
            cell("事项", header=True),
            cell("说明", header=True),
            cell("状态", header=True),
        )
    ]
    for index in range(1, 41):
        description = f"第 {index} 行：用于观察跨页、行拆分与表头重复的合成说明。"
        if index % 5 == 0:
            description += " 这是较长的单元格文本，会增加行高并可能推动跨页；English layout text."
        long_rows.append(
            row(
                cell(str(index)),
                cell(f"长表事项 {index}"),
                cell(description),
                cell("待复核"),
            )
        )
    long_table = table(*long_rows)
    images = document(
        {"type": "image", "attrs": {"src": "synthetic.png", "alt": "块级示意图"}},
        paragraph(
            text("行内前"),
            {"type": "image", "attrs": {"alt": "行内图"}},
            text("行内后"),
        ),
    )
    quote_code = document(
        {
            "type": "blockquote",
            "content": [
                paragraph(text("引用第一段：引用内容保留。")),
                paragraph(text("引用第二段：用于观察段距与缩进。")),
            ],
        },
        {
            "type": "codeBlock",
            "content": [text("def hello(name):\n    return f'Hello {name}'")],
        },
    )
    long_blocks: list[dict[str, Any]] = []
    for index in range(1, 37):
        if index in (1, 10, 20, 30):
            long_blocks.append(heading(2, f"长文小节 {index}"))
        long_blocks.append(
            paragraph(
                text(
                    f"第 {index:02d} 段。" + "中英混排 The quick brown fox 跳过合成文本，"
                    "用于形成可跨页的长文档并检查标题 keepNext、段落缩进、行距和孤行控制。" * 2
                )
            )
        )
    long_document = document(*long_blocks)
    return {
        "headings_h1_h6": {"source": headings, "export_docx": True},
        "mixed_text_hard_break": {"source": mixed, "export_docx": True},
        "ordinary_paragraphs": {"source": ordinary, "export_docx": True},
        "nested_list_start_continuation": {
            "source": document(nested),
            "export_docx": True,
        },
        "table_colspan_rowspan_colwidth_attrs_only": {
            "source": document(layout_attrs),
            "export_docx": True,
            "note": "Rectangular tc count isolates attribute dropping; not geometrically valid "
            "merged grid.",
        },
        "table_merged_ragged_rows": {
            "source": document(ragged_merged),
            "export_docx": False,
            "note": "Typical colspan row has fewer tc elements; expected by current ragged-row "
            "contract to fail.",
        },
        "long_table_40_rows": {"source": document(long_table), "export_docx": True},
        "image_block_and_inline": {"source": images, "export_docx": True},
        "quote_and_code": {"source": quote_code, "export_docx": True},
        "long_document_cross_page_candidate": {
            "source": long_document,
            "export_docx": True,
        },
    }


def inventory(node: Any) -> dict[str, Any]:
    counts: collections.Counter[str] = collections.Counter()
    attrs: dict[str, collections.Counter[str]] = {}

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            typ = value.get("type")
            if isinstance(typ, str):
                counts[typ] += 1
                node_attrs = value.get("attrs")
                if isinstance(node_attrs, dict):
                    interesting = {
                        key: node_attrs[key]
                        for key in (
                            "level",
                            "start",
                            "colspan",
                            "rowspan",
                            "colwidth",
                            "checked",
                        )
                        if key in node_attrs
                    }
                    if interesting:
                        attrs.setdefault(typ, collections.Counter())[
                            json.dumps(
                                interesting,
                                ensure_ascii=False,
                                sort_keys=True,
                            )
                        ] += 1
            for key, child in value.items():
                if key != "marks":  # Marks are formatting, not content nodes.
                    walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)

    walk(node)
    return {
        "node_counts": dict(sorted(counts.items())),
        "interesting_attr_values": {key: dict(values) for key, values in sorted(attrs.items())},
    }


def retention_summary(
    source: dict[str, Any], ir: Any, ooxml: dict[str, Any] | None
) -> dict[str, Any]:
    """Compare independent source leaf counts with IR and actual OOXML counts."""
    source_counts = inventory(source)["node_counts"]
    ir_counts: collections.Counter[str] = collections.Counter()

    def walk_ir(value: Any) -> None:
        if isinstance(value, tuple | list):
            for item in value:
                walk_ir(item)
        elif dataclasses.is_dataclass(value):
            ir_counts[type(value).__name__] += 1
            for field in dataclasses.fields(value):
                if field.name not in {
                    "degraded",
                    "footer",
                    "layout",
                    "style",
                    "align",
                    "checked",
                    "ordered",
                    "start",
                    "task",
                    "header",
                    "marks",
                    "href",
                    "highlight",
                }:
                    walk_ir(getattr(value, field.name))

    walk_ir(ir)
    structure = ooxml.get("structure", {}) if ooxml else {}
    text_newlines = 0

    def count_newlines(value: Any) -> None:
        nonlocal text_newlines
        if isinstance(value, dict):
            if value.get("type") == "text" and isinstance(value.get("text"), str):
                text_newlines += value["text"].count("\n") + value["text"].count("\r")
            for child in value.values():
                count_newlines(child)
        elif isinstance(value, list):
            for child in value:
                count_newlines(child)

    count_newlines(source)
    return {
        "source_node_counts": source_counts,
        "ir_dataclass_counts": dict(sorted(ir_counts.items())),
        "ooxml_structure_subset": {
            key: structure.get(key)
            for key in (
                "all_paragraphs",
                "tables",
                "rows",
                "cells",
                "hard_breaks",
                "drawings",
                "numPr_paragraphs",
            )
            if key in structure
        },
        "source_vs_ooxml_leaf_counts": {
            "text_nodes": source_counts.get("text", 0),
            "hardBreak_source": source_counts.get("hardBreak", 0),
            "text_newlines_source": text_newlines,
            "expected_ooxml_breaks": source_counts.get("hardBreak", 0) + text_newlines,
            "hard_breaks_ooxml": structure.get("hard_breaks"),
            "tableRow_source": source_counts.get("tableRow", 0),
            "tableRow_ooxml": structure.get("rows"),
            "tableCell_and_header_source": (
                source_counts.get("tableCell", 0) + source_counts.get("tableHeader", 0)
            ),
            "tc_ooxml": structure.get("cells"),
            "image_source": source_counts.get("image", 0),
            "drawing_ooxml": structure.get("drawings"),
            "note": "Text/run counts are not one-to-one after mark splitting and hyperlinks. "
            "to_docx's independent verifier compares ordered text/format fingerprints; these "
            "counts are supplemental.",
        },
    }


def dataclass_json(value: Any) -> Any:
    if dataclasses.is_dataclass(value):
        return {
            "ir_type": type(value).__name__,
            **{
                field.name: dataclass_json(getattr(value, field.name))
                for field in dataclasses.fields(value)
            },
        }
    if isinstance(value, tuple | list):
        return [dataclass_json(item) for item in value]
    if isinstance(value, frozenset | set):
        return sorted(value)
    return value


def _attr(element: ET.Element | None, name: str) -> str | None:
    return None if element is None else element.get(qname(name))


def _on_off(element: ET.Element | None) -> bool | None:
    if element is None:
        return None
    return _attr(element, "val") not in {"0", "false", "off", "none"}


def _named_attrs(element: ET.Element | None, names: tuple[str, ...]) -> dict[str, str]:
    if element is None:
        return {}
    return {name: value for name in names if (value := _attr(element, name)) is not None}


def read_rpr(rpr: ET.Element | None) -> dict[str, Any]:
    if rpr is None:
        return {}
    fonts = rpr.find("w:rFonts", NS)
    size = rpr.find("w:sz", NS)
    size_cs = rpr.find("w:szCs", NS)
    color = rpr.find("w:color", NS)
    underline = rpr.find("w:u", NS)
    shading = rpr.find("w:shd", NS)
    values = {
        "rFonts": _named_attrs(
            fonts, ("ascii", "hAnsi", "eastAsia", "asciiTheme", "eastAsiaTheme")
        ),
        "sz_half_points": _attr(size, "val"),
        "szCs_half_points": _attr(size_cs, "val"),
        "color": _attr(color, "val"),
        "bold": _on_off(rpr.find("w:b", NS)),
        "italic": _on_off(rpr.find("w:i", NS)),
        "strike": _on_off(rpr.find("w:strike", NS)),
        "underline": _attr(underline, "val"),
        "fill": _attr(shading, "fill"),
    }
    return {key: value for key, value in values.items() if value not in (None, {})}


def read_ppr(ppr: ET.Element | None) -> dict[str, Any]:
    if ppr is None:
        return {}
    spacing = ppr.find("w:spacing", NS)
    ind = ppr.find("w:ind", NS)
    jc = ppr.find("w:jc", NS)
    num_pr = ppr.find("w:numPr", NS)
    result: dict[str, Any] = {
        "jc": _attr(jc, "val"),
        "spacing": _named_attrs(spacing, ("before", "after", "line", "lineRule")),
        "ind": _named_attrs(ind, ("left", "right", "firstLine", "firstLineChars", "hanging")),
        "keepNext": _on_off(ppr.find("w:keepNext", NS)),
        "keepLines": _on_off(ppr.find("w:keepLines", NS)),
        "pageBreakBefore": _on_off(ppr.find("w:pageBreakBefore", NS)),
        "widowControl": _on_off(ppr.find("w:widowControl", NS)),
        "snapToGrid": _on_off(ppr.find("w:snapToGrid", NS)),
    }
    if num_pr is not None:
        result["numPr"] = {
            "numId": _attr(num_pr.find("w:numId", NS), "val"),
            "ilvl": _attr(num_pr.find("w:ilvl", NS), "val"),
        }
    return {key: value for key, value in result.items() if value not in (None, {})}


def merge_props(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = merge_props(merged[key], value)
        elif value is not None:
            merged[key] = value
    return merged


def paragraph_text(paragraph: ET.Element) -> str:
    chunks: list[str] = []
    for node in paragraph.iter():
        if node.tag == qname("t"):
            chunks.append(node.text or "")
        elif node.tag == qname("br"):
            chunks.append("\v")
    return "".join(chunks)


def inspect_docx(data: bytes) -> dict[str, Any]:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        document = ET.fromstring(archive.read("word/document.xml"))
        styles = ET.fromstring(archive.read("word/styles.xml"))
        numbering = (
            ET.fromstring(archive.read("word/numbering.xml"))
            if "word/numbering.xml" in archive.namelist()
            else None
        )

    style_nodes = styles.findall("w:style", NS)
    style_defs: dict[str, Any] = {}
    for style in style_nodes:
        style_id = _attr(style, "styleId")
        if not style_id:
            continue
        style_defs[style_id] = {
            "type": _attr(style, "type"),
            "basedOn": _attr(style.find("w:basedOn", NS), "val"),
            "pPr": read_ppr(style.find("w:pPr", NS)),
            "rPr": read_rpr(style.find("w:rPr", NS)),
        }
    defaults_ppr = styles.find("w:docDefaults/w:pPrDefault/w:pPr", NS)
    defaults_rpr = styles.find("w:docDefaults/w:rPrDefault/w:rPr", NS)
    resolved_styles: dict[str, Any] = {}

    def resolve_style(style_id: str, seen: frozenset[str] = frozenset()) -> dict[str, Any]:
        if style_id in resolved_styles:
            return resolved_styles[style_id]
        if style_id in seen or style_id not in style_defs:
            return {"pPr": {}, "rPr": {}}
        definition = style_defs[style_id]
        base = (
            resolve_style(definition["basedOn"], seen | {style_id})
            if definition.get("basedOn")
            else {"pPr": {}, "rPr": {}}
        )
        resolved = {
            "pPr": merge_props(base["pPr"], definition["pPr"]),
            "rPr": merge_props(base["rPr"], definition["rPr"]),
        }
        resolved_styles[style_id] = resolved
        return resolved

    for style_id in (
        "Normal",
        "Heading1",
        "Heading2",
        "Heading3",
        "Heading4",
        "Heading5",
        "Heading6",
        "CodeBlock",
        "Quote",
        "DiscussionCompact",
    ):
        if style_id in style_defs:
            resolve_style(style_id)

    body = document.find("w:body", NS)
    body_paragraphs: list[dict[str, Any]] = []
    if body is not None:
        for index, paragraph in enumerate(body.findall("w:p", NS), 1):
            ppr = paragraph.find("w:pPr", NS)
            style_id = (
                _attr(ppr.find("w:pStyle", NS) if ppr is not None else None, "val") or "Normal"
            )
            first_run_rpr = paragraph.find("w:r/w:rPr", NS)
            resolved = resolve_style(style_id)
            body_paragraphs.append(
                {
                    "body_p_index": index,
                    "text": paragraph_text(paragraph)[:180],
                    "style": style_id,
                    "direct_pPr": read_ppr(ppr),
                    "effective_pPr": merge_props(resolved["pPr"], read_ppr(ppr)),
                    "effective_first_run_rPr": merge_props(
                        resolved["rPr"],
                        read_rpr(first_run_rpr),
                    ),
                }
            )

    table_run_sizes: collections.Counter[str] = collections.Counter()
    table_run_fonts: collections.Counter[str] = collections.Counter()
    table_paragraph_styles: collections.Counter[str] = collections.Counter()
    for paragraph in document.findall(".//w:tbl//w:p", NS):
        ppr = paragraph.find("w:pPr", NS)
        style_id = _attr(ppr.find("w:pStyle", NS) if ppr is not None else None, "val") or "Normal"
        table_paragraph_styles[style_id] += 1
        resolved = resolve_style(style_id)
        for run in paragraph.findall("w:r", NS):
            effective = merge_props(resolved["rPr"], read_rpr(run.find("w:rPr", NS)))
            size = effective.get("sz_half_points")
            if size:
                table_run_sizes[size] += 1
            fonts = effective.get("rFonts", {})
            font = fonts.get("eastAsia") or fonts.get("ascii")
            if font:
                table_run_fonts[font] += 1

    tables: list[dict[str, Any]] = []
    for table_index, tbl in enumerate(document.findall(".//w:tbl", NS), 1):
        tbl_pr = tbl.find("w:tblPr", NS)
        layout = tbl_pr.find("w:tblLayout", NS) if tbl_pr is not None else None
        width = tbl_pr.find("w:tblW", NS) if tbl_pr is not None else None
        grid_widths = [_attr(col, "w") for col in tbl.findall("w:tblGrid/w:gridCol", NS)]
        rows = tbl.findall("w:tr", NS)
        cells = tbl.findall("w:tr/w:tc", NS)
        first_row = rows[0] if rows else None
        first_row_pr = first_row.find("w:trPr", NS) if first_row is not None else None
        first_row_runs = first_row.findall(".//w:r", NS) if first_row is not None else []
        first_row_bold_nodes = [run.find("w:rPr/w:b", NS) for run in first_row_runs]
        tables.append(
            {
                "table_index": table_index,
                "rows": len(rows),
                "cells": len(cells),
                "grid_columns": len(grid_widths),
                "grid_col_widths_twips": grid_widths[:12],
                "tblLayout": _attr(layout, "type"),
                "tblW": _named_attrs(width, ("w", "type")),
                "header_rows_with_tblHeader": sum(
                    row.find("w:trPr/w:tblHeader", NS) is not None for row in rows
                ),
                "rows_with_cantSplit": sum(
                    row.find("w:trPr/w:cantSplit", NS) is not None for row in rows
                ),
                "first_row_header": first_row_pr is not None
                and first_row_pr.find("w:tblHeader", NS) is not None,
                "first_row_run_bold_values": dict(
                    collections.Counter(
                        "absent" if node is None else str(_on_off(node))
                        for node in first_row_bold_nodes
                    )
                ),
                "gridSpan_count": len(tbl.findall(".//w:gridSpan", NS)),
                "vMerge_count": len(tbl.findall(".//w:vMerge", NS)),
                "tcW_values": dict(
                    collections.Counter(
                        str(_attr(tc.find("w:tcPr/w:tcW", NS), "w")) for tc in cells
                    )
                ),
                "cell_fill_values": dict(
                    collections.Counter(
                        str(_attr(tc.find("w:tcPr/w:shd", NS), "fill")) for tc in cells
                    )
                ),
                "cell_paragraphs": len(tbl.findall(".//w:tc/w:p", NS)),
            }
        )

    numbering_facts: dict[str, Any] = {"nums": [], "abstract_count": 0}
    if numbering is not None:
        numbering_facts["abstract_count"] = len(numbering.findall("w:abstractNum", NS))
        for num in numbering.findall("w:num", NS):
            num_id = _attr(num, "numId")
            overrides = []
            for override in num.findall("w:lvlOverride", NS):
                overrides.append(
                    {
                        "ilvl": _attr(override, "ilvl"),
                        "startOverride": _attr(override.find("w:startOverride", NS), "val"),
                    }
                )
            numbering_facts["nums"].append(
                {
                    "numId": num_id,
                    "abstractNumId": _attr(num.find("w:abstractNumId", NS), "val"),
                    "start_overrides": overrides,
                }
            )
        numbering_facts["level_formats"] = [
            {
                "abstractNumId": _attr(abstract, "abstractNumId"),
                "levels": [
                    {
                        "ilvl": _attr(level, "ilvl"),
                        "numFmt": _attr(level.find("w:numFmt", NS), "val"),
                        "lvlText": _attr(level.find("w:lvlText", NS), "val"),
                        "ind": _named_attrs(
                            level.find("w:pPr/w:ind", NS),
                            ("left", "hanging", "firstLine"),
                        ),
                    }
                    for level in abstract.findall("w:lvl", NS)
                ],
            }
            for abstract in numbering.findall("w:abstractNum", NS)
        ]

    sect = document.find(".//w:sectPr", NS)
    pg_sz = sect.find("w:pgSz", NS) if sect is not None else None
    pg_mar = sect.find("w:pgMar", NS) if sect is not None else None
    return {
        "sha256": hashlib.sha256(data).hexdigest(),
        "bytes": len(data),
        "structure": {
            "all_paragraphs": len(document.findall(".//w:p", NS)),
            "body_top_level_paragraphs": len(body_paragraphs),
            "tables": len(document.findall(".//w:tbl", NS)),
            "rows": len(document.findall(".//w:tr", NS)),
            "cells": len(document.findall(".//w:tc", NS)),
            "hard_breaks": len(document.findall(".//w:br", NS)),
            "drawings": len(document.findall(".//w:drawing", NS)),
            "pict": len(document.findall(".//w:pict", NS)),
            "hyperlinks": len(document.findall(".//w:hyperlink", NS)),
            "numPr_paragraphs": len(document.findall(".//w:pPr/w:numPr", NS)),
            "sdt_checkboxes": len(
                document.findall(
                    ".//w14:checkbox",
                    {
                        "w": W,
                        "w14": "http://schemas.microsoft.com/office/word/2010/wordml",
                    },
                )
            ),
        },
        "section": {
            "pgSz": _named_attrs(pg_sz, ("w", "h", "orient")),
            "pgMar": _named_attrs(pg_mar, ("top", "right", "bottom", "left", "header", "footer")),
        },
        "docDefaults": {
            "pPr": read_ppr(defaults_ppr),
            "rPr": read_rpr(defaults_rpr),
        },
        "styles": {
            "definitions": {key: style_defs[key] for key in resolved_styles if key in style_defs},
            "resolved_explicit": resolved_styles,
        },
        "body_paragraphs": body_paragraphs,
        "table_effective_runs": {
            "size_half_points_counts": dict(table_run_sizes),
            "fonts_counts": dict(table_run_fonts),
            "paragraph_styles": dict(table_paragraph_styles),
        },
        "tables_detail": tables,
        "numbering": numbering_facts,
        "pagination_limits": "OOXML facts only; no layout engine was run and no page count "
        "inferred.",
    }


def css_blocks(path: Path) -> list[dict[str, Any]]:
    source = path.read_text(encoding="utf-8")
    source = re.sub(
        r"/\*.*?\*/",
        lambda match: "\n" * match.group(0).count("\n"),
        source,
        flags=re.S,
    )
    blocks: list[dict[str, Any]] = []
    for match in re.finditer(r"([^{}]+)\{([^{}]*)\}", source, re.S):
        selector = " ".join(match.group(1).split())
        line = source.count("\n", 0, match.start()) + 1
        declarations: dict[str, str] = {}
        for declaration in match.group(2).split(";"):
            if ":" not in declaration:
                continue
            prop, value = declaration.split(":", 1)
            declarations[prop.strip()] = " ".join(value.split())
        blocks.append({"line": line, "selector": selector, "declarations": declarations})
    return blocks


def line_number(source: str | Path, needle: str) -> int | None:
    if isinstance(source, Path):
        source = source.read_text(encoding="utf-8")
    for index, line in enumerate(source.splitlines(), 1):
        if needle in line:
            return index
    return None


def frontend_facts() -> dict[str, Any]:
    editor_path = ROOT / "frontend/src/components/file/docEditor/PrismDocEditor.tsx"
    toolbar_path = ROOT / "frontend/src/components/file/docEditor/PrismDocToolbar.tsx"
    panel_path = ROOT / "frontend/src/components/file/docEditor/PrismDocPanel.tsx"
    css_path = ROOT / "frontend/src/components/file/docEditor/prismdoc-page.css"
    tokens_path = ROOT / "frontend/src/components/file/docEditor/prismdoc-tokens.generated.css"
    editor = editor_path.read_text(encoding="utf-8")
    toolbar = toolbar_path.read_text(encoding="utf-8")
    blocks = css_blocks(css_path)
    tokens = css_blocks(tokens_path)
    token_decls = next(
        (block["declarations"] for block in tokens if block["selector"] == ".prismdoc-editor"),
        {},
    )

    global_print: list[dict[str, Any]] = []
    for path in sorted((ROOT / "frontend/src").rglob("*")):
        if path.suffix not in {".css", ".scss", ".ts", ".tsx"} or not path.is_file():
            continue
        try:
            source = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for number, line in enumerate(source.splitlines(), 1):
            if "@page" in line or "@media print" in line or "window.print" in line:
                global_print.append(
                    {
                        "path": path.relative_to(ROOT).as_posix(),
                        "line": number,
                        "text": line.strip()[:220],
                    }
                )

    heading_module = ROOT / "frontend/node_modules/@tiptap/extension-heading/dist/index.js"
    heading_defaults: dict[str, Any] = {"available": heading_module.is_file()}
    if heading_module.is_file():
        heading_source = heading_module.read_text(encoding="utf-8")
        levels_match = re.search(r"levels:\s*\[([\s\S]*?)\]", heading_source)
        heading_defaults.update(
            {
                "path": heading_module.relative_to(ROOT).as_posix(),
                "levels": [int(value) for value in re.findall(r"\d+", levels_match.group(1))]
                if levels_match
                else None,
            }
        )

    table_section = editor[
        editor.index("function tableNode") : editor.index("type SelectionEditor")
    ]
    return {
        "files": {
            path.relative_to(ROOT).as_posix(): {
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            }
            for path in (editor_path, toolbar_path, panel_path, css_path, tokens_path)
        },
        "tokens": token_decls,
        "prismdoc_css_rules": blocks,
        "tiptap": {
            "starter_kit_unconfigured": bool(re.search(r"extensions:\s*\[\s*StarterKit,", editor)),
            "toolbar_heading_levels": [
                int(value)
                for value in re.search(r"levels=\{\[([^\]]+)\]\}", toolbar).group(1).split(",")
            ]
            if re.search(r"levels=\{\[([^\]]+)\]\}", toolbar)
            else None,
            "heading_extension_defaults": heading_defaults,
            "table_node_lines": {
                "tableNode": line_number(editor, "function tableNode"),
                "TABLE_NODES": line_number(editor, "const TABLE_NODES"),
            },
            "table_cell_addAttributes_present": "addAttributes" in table_section,
            "table_declared_attributes": [],
            "image_import_present": bool(re.search(r"import\s+Image\s+from", editor)),
            "image_string_present": "Image" in editor,
            "text_align_types": "TextAlign.configure({ types: ['paragraph', 'heading'] })"
            in editor,
        },
        "print_facts": {
            "prismdoc_page_css_has_page_or_print": any(
                "@page" in block["selector"] or "@media print" in block["selector"]
                for block in blocks
            ),
            "global_print_occurrences": global_print,
            "interpretation": "Only occurrences in PrismDoc files belong to this editor; chat "
            "export @page is a separate chain. Absence of a PrismDoc print button/style is N/A, "
            "not a defect.",
        },
        "export_uses_server_head_after_settle": {
            "doExport_line": line_number(panel_path, "const doExport"),
            "settle_before_export_line": line_number(
                panel_path, "const settled = await settleDraft"
            ),
            "export_api_line": line_number(panel_path, "const result = await exportDocument"),
            "evidence": "PrismDocPanel.tsx doExport calls settleDraft(props.docId) before "
            "exportDocument; backend export endpoint calls store.read_content(). This probe "
            "invokes the same backend exporter directly and does not simulate UI save timing.",
        },
    }


def tiptap_schema_roundtrip(samples: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """No-browser ProseMirror/Tiptap model check using the installed packages.

    The four table node specs mirror PrismDocEditor.tsx; React editor startup,
    decorations and browser rendering are intentionally outside this probe.
    """
    node = shutil.which("node")
    if not node:
        return {"status": "skipped", "reason": "node not found"}
    javascript = r"""
import { Node, getSchema } from '@tiptap/core'
import { Node as PMNode } from '@tiptap/pm/model'
import StarterKit from '@tiptap/starter-kit'
const samples = __SAMPLES__
function tableNode(name, tag, content, group) {
  return Node.create({
    name, ...(group ? { group } : {}), content,
    parseHTML: () => [{ tag }],
    renderHTML: ({ HTMLAttributes }) => [tag, HTMLAttributes, 0],
  })
}
const extensions = [
  StarterKit,
  tableNode('table', 'table', 'tableRow+', 'block'),
  tableNode('tableRow', 'tr', '(tableHeader | tableCell)+'),
  tableNode('tableHeader', 'th', 'paragraph+'),
  tableNode('tableCell', 'td', 'paragraph+'),
]
const schema = getSchema(extensions)
const output = {}
for (const [name, source] of Object.entries(samples)) {
  try {
    output[name] = { ok: true, json: PMNode.fromJSON(schema, source).toJSON() }
  } catch (error) {
    output[name] = { ok: false, error: `${error.name}: ${error.message}` }
  }
}
console.log(JSON.stringify(output))
""".replace("__SAMPLES__", json.dumps(samples, ensure_ascii=False))
    try:
        completed = subprocess.run(
            [node, "--input-type=module", "-"],
            cwd=ROOT / "frontend",
            input=javascript,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"status": "error", "error": f"{type(exc).__name__}: {exc}"}
    if completed.returncode != 0:
        return {
            "status": "error",
            "returncode": completed.returncode,
            "stderr": completed.stderr[-2000:],
        }
    try:
        outcomes = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        return {
            "status": "error",
            "error": str(exc),
            "stdout": completed.stdout[-2000:],
        }
    for name, outcome in outcomes.items():
        outcome["source_inventory"] = inventory(samples[name])
        if outcome.get("ok"):
            outcome["output_inventory"] = inventory(outcome["json"])
            source_attrs = outcome["source_inventory"]["interesting_attr_values"]
            output_attrs = outcome["output_inventory"]["interesting_attr_values"]
            outcome["interesting_attrs_preserved"] = source_attrs == output_attrs
    return {
        "status": "ok",
        "node_version": subprocess.run(
            [node, "--version"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        ).stdout.strip(),
        "scope": "Installed Tiptap/ProseMirror schema; table specs mirrored from PrismDocEditor."
        "tsx. No React mount or browser E2E.",
        "outcomes": outcomes,
    }


def assessment(
    frontend: dict[str, Any],
    results: list[dict[str, Any]],
    tiptap_roundtrip: dict[str, Any],
) -> list[dict[str, Any]]:
    rules = frontend["prismdoc_css_rules"]
    findings: list[dict[str, Any]] = []

    missing_levels = [
        level
        for level in (4, 5, 6)
        if not any(f".prismdoc-editor > h{level}" in rule["selector"] for rule in rules)
    ]
    if missing_levels:
        findings.append(
            {
                "id": "prismdoc-h4-h6-screen-role-rules-absent",
                "status": "confirmed-static-fact",
                "kind": "screen_ooxml_mapping_gap",
                "levels": missing_levels,
                "evidence": "No direct PrismDoc h4/h5/h6 rule; h2/h3 only share heading font, "
                "indent, justification. Tailwind preflight makes heading size/weight inherit, so "
                "h4-h6 inherit editor body size 18.6667px (~14pt) and body font; the p-only "
                "first-line-indent/justify rules do not target them. OOXML Heading4-6 are 14pt but "
                "use SimHei, 28pt first-line indent, justify and keepNext.",
                "source": "frontend/src/components/file/docEditor/prismdoc-page.css:38-55,73-81; "
                "backend/src/prismclaw/engine/document/export/compile.py:435-470",
                "not_a_size_mismatch": "Both screen inheritance and OOXML use approximately 14pt "
                "for h4-h6; the confirmed gap is heading role styling, not heading font size.",
                "visual_impact": "Historical/agent h4-h6 JSON is parseable and exportable; toolbar "
                "only offers h1-h3. Browser computed style was not measured.",
            }
        )

    table_css = next((rule for rule in rules if rule["selector"] == ".prismdoc-editor table"), {})
    table_size_inherit = table_css.get("declarations", {}).get("font-size") == "inherit"
    table_run_sizes: set[str] = set()
    for result in results:
        ooxml = result.get("ooxml") or {}
        counts = ooxml.get("table_effective_runs", {}).get("size_half_points_counts", {})
        if result["case"] == "long_table_40_rows":
            table_run_sizes.update(counts)
    if table_size_inherit and table_run_sizes:
        findings.append(
            {
                "id": "prismdoc-table-font-size-screen-ooxml-mismatch",
                "status": "confirmed-numeric-mismatch",
                "kind": "screen_ooxml_mapping_gap",
                "css_table_font_size": "inherit -> editor body "
                + frontend["tokens"].get("--pdoc-body-size", "?")
                + " at CSS 96dpi (~14pt); th/td add no font-size",
                "ooxml_table_run_sz_half_points": sorted(table_run_sizes),
                "ooxml_table_font_pt": sorted(
                    {int(value) / 2 for value in table_run_sizes if value.isdigit()}
                ),
                "body_ooxml_pt": 14,
                "note": "CSS th/td have no font-size declaration; OOXML compiler uses 10.5pt table "
                "text. This is a numeric mapping mismatch, not by itself proof of clipping or a "
                "visual severity.",
                "source": "prismdoc-page.css:113-132; compile.py:30,112-122",
            }
        )

    header_css = next((rule for rule in rules if rule["selector"] == ".prismdoc-editor th"), {})
    header_weight = header_css.get("declarations", {}).get("font-weight")
    header_bold_values: dict[str, int] = {}
    for result in results:
        if result["case"] == "long_table_40_rows":
            tables = result.get("ooxml", {}).get("tables_detail", [])
            if tables:
                header_bold_values = tables[0].get("first_row_run_bold_values", {})
    if header_weight == "600" and header_bold_values == {"absent": 4}:
        findings.append(
            {
                "id": "prismdoc-table-header-bold-screen-ooxml-mismatch",
                "status": "confirmed-ooxml-absence",
                "kind": "screen_ooxml_mapping_gap",
                "css_th_font_weight": header_weight,
                "ooxml_first_header_row_run_bold_nodes": header_bold_values,
                "note": "No table-header character style or bold command is emitted; header fill "
                "and tr tblHeader are present. Normal style has no bold=true. This does not deny "
                "repeated header rows.",
                "source": "prismdoc-page.css:128; compile.py:251-275,299-315; theme.py "
                "heading/body tokens",
            }
        )

    code_css = next((rule for rule in rules if rule["selector"] == ".prismdoc-editor pre"), {})
    code_size_px = code_css.get("declarations", {}).get("font-size")
    code_sizes: set[str] = set()
    for result in results:
        if result["case"] == "quote_and_code":
            for paragraph in result.get("ooxml", {}).get("body_paragraphs", []):
                if paragraph["style"] == "CodeBlock":
                    size = paragraph.get("effective_first_run_rPr", {}).get("sz_half_points")
                    if size:
                        code_sizes.add(size)
    if code_size_px and code_sizes:
        findings.append(
            {
                "id": "prismdoc-code-font-size-screen-ooxml-mismatch",
                "status": "confirmed-numeric-mismatch",
                "kind": "screen_ooxml_mapping_gap",
                "css_pre_font_size": code_size_px + " (~9pt at 96dpi)",
                "css_pre_code_effective_size": "0.92em relative to pre due to .prismdoc-editor "
                "code, approximately 11.04px (~8.28pt); pre code resets padding/background only, "
                "not font-size",
                "ooxml_code_sz_half_points": sorted(code_sizes),
                "ooxml_code_pt": sorted(
                    {int(value) / 2 for value in code_sizes if value.isdigit()}
                ),
                "note": "CodeBlock JSON renders pre>code; actual browser computed size was not "
                "measured. Font families/fills also differ by design; only static size "
                "declarations are reported here.",
                "source": "prismdoc-page.css:92-110; compile.py:398-408",
            }
        )

    top_ol = next((rule for rule in rules if rule["selector"] == ".prismdoc-editor > ol"), {})
    top_before = next(
        (rule for rule in rules if rule["selector"] == ".prismdoc-editor > ol > li::before"),
        {},
    )
    continuation = next(
        (rule for rule in rules if rule["selector"] == ".prismdoc-editor > ol > li > p"),
        {},
    )
    if top_ol and top_before:
        findings.append(
            {
                "id": "prismdoc-nested-ordered-marker-selector-scope",
                "status": "confirmed-static-selector-scope",
                "kind": "requires-visual-confirmation",
                "evidence": "Chinese ::before and list-style:none are scoped to top-level ."
                "prismdoc-editor > ol; generic ul only restores bullets. Tailwind preflight "
                "removes list-style for ol/ul globally. Backend emits nested numPr/numbering.",
                "source": "prismdoc-page.css:57-76; chineseOrderedList.ts:24-38; compile.py:"
                "204-240",
                "not_claimed": "No browser rendering or E2E was run, so marker invisibility is not "
                "promoted to a visually confirmed defect.",
            }
        )
    if continuation:
        findings.append(
            {
                "id": "prismdoc-list-continuation-paragraph-display-inline",
                "status": "confirmed-static-rule",
                "kind": "requires-visual-confirmation",
                "evidence": "Every direct p under a top-level li is display:inline, including "
                "continuation paragraphs; Word writes each continuation as a separate body "
                "paragraph and only the first gets numPr.",
                "source": "prismdoc-page.css:75; compile.py:156-200",
                "not_claimed": "Actual line wrapping must be checked in a browser; no visual "
                "defect severity is asserted.",
            }
        )

    outcomes = tiptap_roundtrip.get("outcomes", {})
    table_outcome = outcomes.get("table_colspan_rowspan_colwidth_attrs_only", {})
    if table_outcome.get("ok") and table_outcome.get("interesting_attrs_preserved") is False:
        findings.append(
            {
                "id": "prismdoc-tiptap-table-layout-attrs-filtered",
                "status": "confirmed-model-roundtrip",
                "kind": "node_json_preservation_gap",
                "source_attrs": table_outcome.get("source_inventory", {}).get(
                    "interesting_attr_values"
                ),
                "output_attrs": table_outcome.get("output_inventory", {}).get(
                    "interesting_attr_values"
                ),
                "evidence": "At the original audit baseline, ProseMirror Node.fromJSON -> toJSON "
                "retained table/text but removed colspan/rowspan/colwidth; the current PrismDoc "
                "cell schema declares these attributes, and the real-editor interaction regression "
                "verifies their preservation.",
                "source": "Historical S0 observation; current schema: "
                "frontend/src/components/file/docEditor/PrismDocEditor.tsx; regression: "
                "frontend/tests/prismdoc-interaction-browser.test.mjs",
                "export_timing_boundary": "The export button settles pending edits before reading "
                "server HEAD. If a commit includes an affected table node, filtered attrs can "
                "reach the server. UI timing is covered separately by the real-editor interaction "
                "regression.",
                "backend_contract": "Valid colspan/rowspan/colwidth values are expanded into OOXML "
                "gridSpan/vMerge and grid/cell widths; no table_layout degradation is emitted. "
                "Ragged, overlapping, out-of-range or over-wide grids raise "
                "UnsupportedContentError. Frontend attr filtering and backend grid validation "
                "remain separate concerns.",
            }
        )
    image_outcome = outcomes.get("image_block_and_inline", {})
    if image_outcome and not image_outcome.get("ok"):
        findings.append(
            {
                "id": "prismdoc-tiptap-image-node-not-registered",
                "status": "confirmed-model-roundtrip",
                "kind": "historical-content-boundary",
                "error": image_outcome.get("error"),
                "evidence": "The editor extensions do not register Image; minimal schema fromJSON "
                "rejected image. Backend parse/export accepts historical block/inline image as "
                "visible text placeholder with degraded=['image'].",
                "source": "PrismDocEditor.tsx:193-207; model.py:182-218,431-435",
                "not_claimed": "This does not show current Markdown-generated documents contain "
                "images or measure real incidence.",
            }
        )
    return findings


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--skip-export",
        action="store_true",
        help="Only parse/compile and inspect static CSS",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=OUT_DIR,
        help="Evidence directory inside the repository (default: %(default)s)",
    )
    args = parser.parse_args()
    out_dir = args.output_dir.resolve()
    if ROOT not in out_dir.parents:
        raise SystemExit("output directory must be inside the repository")
    out_dir.mkdir(parents=True, exist_ok=True)

    officecli = shutil.which("officecli")
    officecli_version = None
    if officecli:
        try:
            officecli_version = subprocess.run(
                [officecli, "--version"],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            ).stdout.strip()
        except (OSError, subprocess.TimeoutExpired) as exc:
            officecli_version = f"error: {type(exc).__name__}"

    results: list[dict[str, Any]] = []
    theme = get_theme("light")
    for case_name, spec in cases().items():
        source = spec["source"]
        ir: Any = None
        result: dict[str, Any] = {
            "case": case_name,
            "note": spec.get("note"),
            "source_sha256": hashlib.sha256(
                json.dumps(source, ensure_ascii=False, sort_keys=True).encode("utf-8")
            ).hexdigest(),
            "source_inventory": inventory(source),
            "parse": {"ok": False, "degraded": [], "unsupported_content_thrown": False},
            "compile": {"attempted": False, "ok": False},
            "export": {
                "attempted": False,
                "ok": False,
                "unsupported_content_thrown": False,
            },
        }
        try:
            ir = parse_document(source)
            result["parse"].update(
                {
                    "ok": True,
                    "degraded": list(ir.degraded),
                    "block_count": len(ir.blocks),
                    "ir": dataclass_json(ir),
                }
            )
            result["compile"]["attempted"] = True
            try:
                commands = compile_document(ir, theme)
                result["compile"].update(
                    {
                        "ok": True,
                        "command_count": len(commands),
                        "command_types": dict(
                            collections.Counter(
                                str(command.get("type") or command.get("command"))
                                for command in commands
                            )
                        ),
                    }
                )
            except Exception as exc:  # Audit records every failure kind.
                result["compile"]["error"] = f"{type(exc).__name__}: {exc}"
        except UnsupportedContentError as exc:
            result["parse"].update(
                {
                    "error": f"{type(exc).__name__}: {exc}",
                    "unsupported_content_thrown": True,
                    "node_preservation": "parse aborted; no ExportDocument or DOCX for this source",
                }
            )
        except Exception as exc:
            result["parse"]["error"] = f"{type(exc).__name__}: {exc}"

        if not args.skip_export and spec["export_docx"] and result["parse"]["ok"]:
            result["export"]["attempted"] = True
            try:
                data, export_degraded = to_docx(source, theme="light")
                docx_path = out_dir / f"{case_name}.docx"
                docx_path.write_bytes(data)
                result["export"].update(
                    {
                        "ok": True,
                        "degraded": export_degraded,
                        "docx": docx_path.relative_to(ROOT).as_posix(),
                        "builtin_verify": "to_docx returned only after verify_docx succeeded",
                    }
                )
                result["ooxml"] = inspect_docx(data)
            except UnsupportedContentError as exc:
                result["export"].update(
                    {
                        "error": f"{type(exc).__name__}: {exc}",
                        "unsupported_content_thrown": True,
                    }
                )
            except Exception as exc:
                result["export"]["error"] = f"{type(exc).__name__}: {exc}"
        elif not spec["export_docx"]:
            result["export"]["skipped_reason"] = "negative/ragged case; no DOCX expected"
        elif args.skip_export:
            result["export"]["skipped_reason"] = "--skip-export"
        elif not result["parse"]["ok"]:
            result["export"]["skipped_reason"] = "parse failed"
        result["node_retention"] = (
            retention_summary(
                source,
                ir,
                result.get("ooxml"),
            )
            if result["parse"]["ok"] and ir is not None
            else {
                "status": "parse unavailable; no IR retention comparison",
            }
        )
        results.append(result)

    frontend = frontend_facts()
    tiptap_roundtrip = tiptap_schema_roundtrip(
        {
            name: spec["source"]
            for name, spec in cases().items()
            if name
            in {
                "nested_list_start_continuation",
                "table_colspan_rowspan_colwidth_attrs_only",
                "image_block_and_inline",
            }
        }
    )
    report = {
        "schema_version": 1,
        "probe": "backend/tests/engine/document/prismdoc_layout_probe.py",
        "scope": "Synthetic nodes; JSON/IR/OOXML/static CSS facts only. No browser E2E, print "
        "emulation, page rendering, or visual pass/fail.",
        "environment": {
            "python": sys.executable,
            "python_version": platform.python_version(),
            "platform": platform.platform(),
            "officecli": officecli,
            "officecli_version": officecli_version,
            "export_theme": "light",
        },
        "frontend_static": frontend,
        "tiptap_schema_roundtrip": tiptap_roundtrip,
        "cases": results,
        "confirmed_observations": assessment(frontend, results, tiptap_roundtrip),
        "declared_limits_not_new_defects": [
            "image becomes [图片：alt] plus degraded=['image']; no image binary/drawing is "
            "promised.",
            "Valid colspan/rowspan/colwidth values are preserved as gridSpan/vMerge and grid/cell "
            "widths; table_layout is not a current degradation code.",
            "Ragged, overlapping, out-of-range or over-wide merged grids raise "
            "UnsupportedContentError rather than being silently flattened or guessed.",
            "Default long tables record row/header properties only; actual pagination requires a "
            "layout engine and is not inferred from XML.",
            "PrismDoc has no own @page/print styles in the inspected editor; the chat "
            "MessageBubble @page belongs to another chain, so absent PrismDoc printing is N/A.",
        ],
    }
    report_path = out_dir / "prismdoc-probe.json"
    report_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    summary = {
        "report": report_path.relative_to(ROOT).as_posix(),
        "cases": len(results),
        "parse_ok": sum(item["parse"]["ok"] for item in results),
        "export_ok": sum(item["export"]["ok"] for item in results),
        "unsupported": [
            item["case"]
            for item in results
            if item["parse"]["unsupported_content_thrown"]
            or item["export"].get("unsupported_content_thrown")
        ],
        "export_errors": [
            item["case"]
            for item in results
            if item["export"]["attempted"] and not item["export"]["ok"]
        ],
        "findings": [item["id"] for item in report["confirmed_observations"]],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
