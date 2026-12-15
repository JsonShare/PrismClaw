#!/usr/bin/env python3
"""Inventory DOCX assets and extract layout facts without modifying documents.

This is an audit tool, not a production renderer. It deliberately reports
facts and unsupported structures; absence of explicit direct formatting is
not treated as a defect because styles/theme/docDefaults may supply it.
"""

from __future__ import annotations

import argparse
import collections
import hashlib
import json
import sys
import time
import zipfile
from pathlib import Path
from typing import Any

from lxml import etree

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
NS = {"w": W, "r": R}


def Q(name: str) -> str:
    return f"{{{W}}}{name}"


def _int_attr(node: etree._Element | None, name: str) -> int | None:
    if node is None:
        return None
    value = node.get(Q(name))
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:
        return None


def _bool_attr(node: etree._Element | None, name: str = "val") -> bool | None:
    if node is None:
        return None
    value = node.get(Q(name))
    if value is None:
        return True
    return value.lower() not in {"0", "false", "off", "none"}


def _attrs(node: etree._Element | None, names: tuple[str, ...]) -> dict[str, Any]:
    if node is None:
        return {}
    return {name: node.get(Q(name)) for name in names if node.get(Q(name)) is not None}


def _rel_count(archive: zipfile.ZipFile, prefix: str) -> int:
    return sum(
        1
        for name in archive.namelist()
        if name.startswith(prefix) and not name.endswith("/")
    )


def inspect_docx(path: Path, root: Path) -> dict[str, Any]:
    started = time.monotonic()
    result: dict[str, Any] = {
        "path": path.relative_to(root).as_posix(),
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "bytes": path.stat().st_size,
        "status": "scanned",
        "unsupported": [],
    }
    try:
        with zipfile.ZipFile(path) as archive:
            bad = archive.testzip()
            if bad:
                raise ValueError(f"corrupt zip member: {bad}")
            names = set(archive.namelist())
            document = etree.fromstring(archive.read("word/document.xml"))
            styles = (
                etree.fromstring(archive.read("word/styles.xml"))
                if "word/styles.xml" in names
                else None
            )
            theme_names = sorted(n for n in names if n.startswith("word/theme/theme"))
            font_table = "word/fontTable.xml" in names
            settings = (
                etree.fromstring(archive.read("word/settings.xml"))
                if "word/settings.xml" in names
                else None
            )

            paragraphs = document.xpath("//w:p", namespaces=NS)
            tables = document.xpath("//w:tbl", namespaces=NS)
            rows = document.xpath("//w:tr", namespaces=NS)
            cells = document.xpath("//w:tc", namespaces=NS)
            runs = document.xpath("//w:r", namespaces=NS)
            sections = document.xpath("//w:sectPr", namespaces=NS)

            page_sizes: list[dict[str, Any]] = []
            margins: list[dict[str, Any]] = []
            for sect in sections:
                pg_sz = sect.find("w:pgSz", NS)
                pg_mar = sect.find("w:pgMar", NS)
                size = _attrs(pg_sz, ("w", "h", "orient", "code"))
                margin = _attrs(
                    pg_mar,
                    ("top", "right", "bottom", "left", "header", "footer", "gutter"),
                )
                if size and size not in page_sizes:
                    page_sizes.append(size)
                if margin and margin not in margins:
                    margins.append(margin)

            east_asia: collections.Counter[str] = collections.Counter()
            ascii_fonts: collections.Counter[str] = collections.Counter()
            east_asia_theme: collections.Counter[str] = collections.Counter()
            sizes: collections.Counter[str] = collections.Counter()
            paragraph_styles: collections.Counter[str] = collections.Counter()
            direct_spacing = 0
            direct_indent = 0
            snap_to_grid_false = 0
            for rfonts in document.xpath("//w:rFonts", namespaces=NS):
                for counter, attr in (
                    (east_asia, "eastAsia"),
                    (ascii_fonts, "ascii"),
                    (east_asia_theme, "eastAsiaTheme"),
                ):
                    value = rfonts.get(Q(attr))
                    if value:
                        counter[value] += 1
            for sz in document.xpath("//w:sz", namespaces=NS):
                value = sz.get(Q("val"))
                if value:
                    sizes[value] += 1
            for ppr in document.xpath("//w:pPr", namespaces=NS):
                style = ppr.find("w:pStyle", NS)
                if style is not None and style.get(Q("val")):
                    paragraph_styles[style.get(Q("val"))] += 1
                if ppr.find("w:spacing", NS) is not None:
                    direct_spacing += 1
                if ppr.find("w:ind", NS) is not None:
                    direct_indent += 1
                snap = ppr.find("w:snapToGrid", NS)
                if snap is not None and _bool_attr(snap, "val") is False:
                    snap_to_grid_false += 1

            table_layouts = collections.Counter(
                node.get(Q("type")) or "missing"
                for node in document.xpath("//w:tblPr/w:tblLayout", namespaces=NS)
            )
            table_widths = collections.Counter(
                (node.get(Q("type")) or "missing")
                for node in document.xpath("//w:tblPr/w:tblW", namespaces=NS)
            )
            grid_columns = [
                len(tbl.xpath("./w:tblGrid/w:gridCol", namespaces=NS)) for tbl in tables
            ]
            tc_width_types = collections.Counter(
                node.get(Q("type")) or "missing"
                for node in document.xpath("//w:tcPr/w:tcW", namespaces=NS)
            )
            structure = {
                "paragraphs": len(paragraphs),
                "runs": len(runs),
                "tables": len(tables),
                "rows": len(rows),
                "cells": len(cells),
                "sections": len(sections),
                "gridspan": len(document.xpath("//w:gridSpan", namespaces=NS)),
                "vmerge": len(document.xpath("//w:vMerge", namespaces=NS)),
                "nested_tables": len(document.xpath("//w:tc//w:tbl", namespaces=NS)),
                "drawings": len(document.xpath("//w:drawing", namespaces=NS)),
                "pict": len(document.xpath("//w:pict", namespaces=NS)),
                "textboxes": len(document.xpath("//w:txbxContent", namespaces=NS)),
                "footnotes": "word/footnotes.xml" in names,
                "endnotes": "word/endnotes.xml" in names,
                "comments": "word/comments.xml" in names,
                "headers": _rel_count(archive, "word/header"),
                "footers": _rel_count(archive, "word/footer"),
            }
            revisions = {
                "ins": len(document.xpath("//w:ins", namespaces=NS)),
                "del": len(document.xpath("//w:del", namespaces=NS)),
                "move_from": len(document.xpath("//w:moveFrom", namespaces=NS)),
                "move_to": len(document.xpath("//w:moveTo", namespaces=NS)),
                "property_changes": len(
                    document.xpath(
                        "//w:pPrChange|//w:rPrChange|//w:tblPrChange", namespaces=NS
                    )
                ),
            }
            numbering = {
                "num_pr": len(document.xpath("//w:numPr", namespaces=NS)),
                "num_ids": sorted(
                    {
                        node.get(Q("val"))
                        for node in document.xpath("//w:numPr/w:numId", namespaces=NS)
                        if node.get(Q("val")) is not None
                    }
                ),
                "has_numbering_xml": "word/numbering.xml" in names,
            }
            fields = collections.Counter(
                (node.text or "").strip().split(" ", 1)[0].upper()
                for node in document.xpath("//w:instrText", namespaces=NS)
                if (node.text or "").strip()
            )
            compat = {}
            if settings is not None:
                compat = {
                    "track_revisions": settings.find("w:trackRevisions", NS)
                    is not None,
                    "update_fields": _bool_attr(settings.find("w:updateFields", NS)),
                    "compat_settings": len(
                        settings.xpath("./w:compat/w:compatSetting", namespaces=NS)
                    ),
                    "do_not_expand_shift_return": settings.find(
                        "w:doNotExpandShiftReturn", NS
                    )
                    is not None,
                }
            doc_grid = []
            for sect in sections:
                grid = sect.find("w:docGrid", NS)
                values = _attrs(grid, ("type", "linePitch", "charSpace"))
                if values and values not in doc_grid:
                    doc_grid.append(values)

            # Styles facts: enough to locate inheritance, not a full cascade engine.
            style_facts: dict[str, Any] = {"count": 0, "default_paragraph": None}
            if styles is not None:
                style_nodes = styles.xpath("//w:style", namespaces=NS)
                style_facts["count"] = len(style_nodes)
                default = styles.find("w:docDefaults/w:pPrDefault/w:pPr", NS)
                if default is not None:
                    spacing = default.find("w:spacing", NS)
                    ind = default.find("w:ind", NS)
                    style_facts["doc_default_spacing"] = _attrs(
                        spacing, ("before", "after", "line", "lineRule")
                    )
                    style_facts["doc_default_indent"] = _attrs(
                        ind, ("firstLine", "firstLineChars", "left", "hanging")
                    )
                for style in style_nodes:
                    if style.get(Q("type")) == "paragraph" and _bool_attr(
                        style.find("w:default", NS)
                    ):
                        style_facts["default_paragraph"] = style.get(Q("styleId"))
                        break

            if structure["textboxes"]:
                result["unsupported"].append("textbox geometry not calculated")
            if revisions["ins"] or revisions["del"]:
                result["unsupported"].append(
                    "revision-view geometry requires rendering"
                )
            if structure["sections"] != 1:
                result["unsupported"].append(
                    "multi-section header/footer semantics not evaluated"
                )

            result.update(
                {
                    "page_sizes_twips": page_sizes,
                    "margins_twips": margins,
                    "doc_grid": doc_grid,
                    "structure": structure,
                    "revisions": revisions,
                    "numbering": numbering,
                    "fields": dict(fields),
                    "settings": compat,
                    "styles": style_facts,
                    "fonts": {
                        "eastAsia_direct": dict(east_asia.most_common(20)),
                        "ascii_direct": dict(ascii_fonts.most_common(20)),
                        "eastAsia_theme_direct": dict(east_asia_theme.most_common(20)),
                        "half_point_sizes_direct": dict(sizes.most_common(20)),
                        "paragraph_styles": dict(paragraph_styles.most_common(20)),
                        "direct_spacing_paragraphs": direct_spacing,
                        "direct_indent_paragraphs": direct_indent,
                        "snap_to_grid_false": snap_to_grid_false,
                        "font_table": font_table,
                        "themes": theme_names,
                    },
                    "tables": {
                        "layout_types": dict(table_layouts),
                        "width_types": dict(table_widths),
                        "cell_width_types": dict(tc_width_types),
                        "grid_columns": grid_columns[:100],
                        "grid_columns_truncated": len(grid_columns) > 100,
                        "cant_split_rows": len(
                            document.xpath("//w:cantSplit", namespaces=NS)
                        ),
                        "tbl_header_rows": len(
                            document.xpath("//w:tblHeader", namespaces=NS)
                        ),
                    },
                }
            )
    except Exception as exc:  # Audit must record bad assets, not abort the batch.
        result["status"] = "error"
        result["error"] = f"{type(exc).__name__}: {exc}"
    result["elapsed_ms"] = round((time.monotonic() - started) * 1000, 2)
    return result


def classify(path: str, root: Path) -> str:
    parts = Path(path).parts
    if parts[:2] == ("backend", ".prismclaw"):
        if len(parts) >= 3 and parts[2] == "legal-templates":
            return "central-legal-template"
        if len(parts) >= 4 and parts[2] == "experts":
            return f"expert:{parts[3]}"
        return "other-prismclaw-asset"
    if parts and (parts[0].startswith(".tmp-") or parts[0] == "tmp"):
        return "temporary-test-output"
    if parts[:2] == (".trae", "research"):
        return "research-archive"
    if parts[:2] == (".trae", "tmp"):
        return "temporary-audit-archive"
    if "tests" in parts or "test-data" in parts:
        return "test-fixture"
    return "other"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--scope", choices=["all", "production", "central"], default="production"
    )
    args = parser.parse_args()
    root = args.root.resolve()
    if args.scope == "central":
        files = sorted((root / "backend/.prismclaw/legal-templates").rglob("*.docx"))
    else:
        files = sorted(
            p
            for p in root.rglob("*.docx")
            if ".venv" not in p.parts
            and "node_modules" not in p.parts
            and ".git" not in p.parts
            and not (
                args.scope == "production"
                and p.relative_to(root).parts[0].startswith(".tmp-")
            )
            # Generated audit evidence is not an input asset cohort. Research
            # and archived material remain included but are classified separately.
            and not (
                p.relative_to(root).parts[:3]
                == (".trae", "specs", "document-layout-audit")
            )
        )

    records = []
    started = time.monotonic()
    for index, path in enumerate(files, start=1):
        record = inspect_docx(path, root)
        record["asset_class"] = classify(record["path"], root)
        records.append(record)
        if index % 50 == 0:
            print(f"scanned {index}/{len(files)}", file=sys.stderr)

    by_class = collections.Counter(r["asset_class"] for r in records)
    by_status = collections.Counter(r["status"] for r in records)
    unique_hashes = {r["sha256"] for r in records if r["status"] == "scanned"}
    summary = {
        "total": len(records),
        "by_class": dict(by_class),
        "by_status": dict(by_status),
        "unique_sha256": len(unique_hashes),
        "elapsed_s": round(time.monotonic() - started, 2),
        "notes": [
            "Counts are asset files, not independent template designs.",
            "Direct formatting absence is not a defect; styles/theme inheritance must be evaluated.",
            "No visual rendering or page-count conclusion is made by this structural scan.",
        ],
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(
            {"summary": summary, "files": records}, ensure_ascii=False, indent=2
        ),
        encoding="utf-8",
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 1 if by_status.get("error") else 0


if __name__ == "__main__":
    raise SystemExit(main())
