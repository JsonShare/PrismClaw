"""讨论单生成后的语义、OOXML 与 PDF 验收。"""

from __future__ import annotations

import re
import subprocess
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from prismclaw.engine.document.export.model import ExportDocument
from prismclaw.lib.office.convert import ConvertError, convert, soffice_path

from .discussion_sheet import (
    CANDIDATE_HEADERS,
    DiscussionSheetInput,
    delivery_anchors,
    parse_discussion_sheet,
)

VERIFIER = "discussion-sheet-v1"
REQUIRED_CHECKS = (
    "ir_roundtrip",
    "candidate_headers",
    "candidate_rows",
    "writable_notes",
    "last_candidate",
    "pdf_last_candidate",
    "pdf_notes",
    "one_page",
)
_NS = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}


@dataclass(frozen=True)
class DiscussionVerification:
    status: str
    checks: tuple[dict[str, str], ...]
    page_count: int | None = None
    detail: str = ""

    @property
    def accepted(self) -> bool:
        return self.status == "passed"

    def as_metadata(self) -> dict[str, Any]:
        return {
            "verifier": VERIFIER,
            "status": self.status,
            "checks": list(self.checks),
            "page_count": self.page_count,
            "detail": self.detail,
        }


def valid_receipt(verification: object, context: object) -> bool:
    """完成内核使用的回执判定；讨论单不需要任务 profile 上下文。"""
    if not isinstance(verification, dict) or verification.get("verifier") != VERIFIER:
        return False
    page_count = verification.get("page_count")
    if verification.get("status") != "passed" or (type(page_count) is not int or page_count != 1):
        return False
    checks = verification.get("checks")
    if not isinstance(checks, list):
        return False
    names: set[str] = set()
    for check in checks:
        if not isinstance(check, dict):
            return False
        name = check.get("name")
        if not isinstance(name, str) or not name or name in names:
            return False
        if check.get("status") != "met":
            return False
        names.add(name)
    return names == set(REQUIRED_CHECKS)


def renderer_available() -> bool:
    """验证渲染器可执行，而不是仅存在一个失效的 PATH 条目。"""
    exe = soffice_path()
    if exe is None:
        return False
    try:
        result = subprocess.run([exe, "--version"], capture_output=True, timeout=5, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def _check(name: str, passed: bool, detail: str = "") -> dict[str, str]:
    return {"name": name, "status": "met" if passed else "failed", "detail": detail}


def _document_text(path: Path) -> tuple[str, list[list[list[str]]]]:
    with zipfile.ZipFile(path) as archive:
        root = ET.fromstring(archive.read("word/document.xml"))
    paragraphs = [
        "".join(node.text or "" for node in paragraph.findall(".//w:t", _NS))
        for paragraph in root.findall(".//w:p", _NS)
    ]
    table_cells: list[list[list[str]]] = []
    for table in root.findall(".//w:tbl", _NS):
        rows = []
        for row in table.findall("./w:tr", _NS):
            rows.append(
                [
                    "".join(node.text or "" for node in cell.findall(".//w:t", _NS))
                    for cell in row.findall("./w:tc", _NS)
                ]
            )
        table_cells.append(rows)
    return "\n".join(paragraphs), table_cells


def _pdf_layout(
    pdf_bytes: bytes,
    row_number: int,
    anchors: tuple[str, str, str],
) -> tuple[int, tuple[str, ...] | None, bool]:
    """返回页数、末行四列和意见区检查；锚点必须来自本次生成的 IR。"""
    import io

    import pypdfium2 as pdfium

    document = pdfium.PdfDocument(io.BytesIO(pdf_bytes))
    page_count = len(document)
    if page_count != 1:
        document.close()
        return page_count, None, False
    page = document[0]
    text_page = page.get_textpage()
    try:
        candidate_anchor, notes_anchor, end_anchor = anchors

        def positions(needle: str) -> list[int]:
            searcher = text_page.search(needle)
            found: list[int] = []
            try:
                while True:
                    hit = searcher.get_next()
                    if hit is None:
                        break
                    found.append(hit[0])
            finally:
                searcher.close()
            return found

        def box(index: int) -> tuple[float, float, float, float]:
            x0, y0, x1, y1 = text_page.get_charbox(index)
            return float(x0), float(y0), float(x1), float(y1)

        def unique_position(needle: str) -> int | None:
            found = positions(needle)
            return found[0] if len(found) == 1 else None

        candidate_heading = unique_position(candidate_anchor)
        notes_heading = unique_position(notes_anchor)
        end_mark = unique_position(end_anchor)
        if candidate_heading is None or notes_heading is None or end_mark is None:
            return 1, None, False
        candidate_y = box(candidate_heading)[1]
        notes_y = box(notes_heading)[1]
        end_y = box(end_mark)[1]
        if not (end_y < notes_y < candidate_y):
            return 1, None, False

        def header_positions(header: str) -> list[int]:
            return [
                index
                for index in positions(header)
                if notes_y + 5 < box(index)[1] < candidate_y - 5
            ]

        header_matches = [header_positions(header) for header in CANDIDATE_HEADERS]
        if not all(header_matches):
            return 1, None, False
        # 真实表头位于候选标题与意见标题之间；每列取该区域最上方匹配。
        other_headers = [
            max(values, key=lambda index: box(index)[1]) for values in header_matches[1:]
        ]
        header_y = min(box(index)[1] for index in other_headers)
        if any(abs(box(index)[1] - header_y) > 5 for index in other_headers):
            return 1, None, False
        first_header_candidates = [
            index for index in header_matches[0] if abs(box(index)[1] - header_y) <= 5
        ]
        if len(first_header_candidates) != 1:
            return 1, None, False
        header_index = first_header_candidates[0]
        column_x = [box(header_index)[0]] + [box(index)[0] for index in other_headers]
        if any(right <= left for left, right in zip(column_x, column_x[1:], strict=False)):
            return 1, None, False

        chars: list[tuple[int, float, float, str]] = []
        for index in range(text_page.count_chars()):
            value = text_page.get_text_range(index, 1)
            if not value.strip():
                continue
            x0, y0, _, _ = box(index)
            if notes_y + 5 < y0 < header_y - 1:
                chars.append((index, x0, y0, value))

        first_col = [item for item in chars if item[1] < column_x[1] - 4]
        lines: list[list[tuple[int, float, float, str]]] = []
        for item in sorted(first_col, key=lambda entry: -entry[2]):
            if not lines or abs(item[2] - lines[-1][0][2]) > 5:
                lines.append([item])
            else:
                lines[-1].append(item)
        row_top: float | None = None
        for line in lines:
            text = compact_pdf("".join(item[3] for item in sorted(line, key=lambda v: v[1])))
            if text.startswith(f"{row_number}."):
                if row_top is not None:
                    return 1, None, False
                row_top = max(item[2] for item in line)
        if row_top is None or not notes_y < row_top:
            return 1, None, False

        bounds = (0.0, column_x[1] - 4, column_x[2] - 4, column_x[3] - 4, page.get_width())
        cells: list[str] = []
        for left, right in zip(bounds, bounds[1:], strict=False):
            selected = [
                item for item in chars if left <= item[1] < right and item[2] <= row_top + 5
            ]
            visual_lines: list[list[tuple[int, float, float, str]]] = []
            for item in sorted(selected, key=lambda entry: -entry[2]):
                if not visual_lines or abs(item[2] - visual_lines[-1][0][2]) > 4:
                    visual_lines.append([item])
                else:
                    visual_lines[-1].append(item)
            cells.append(
                compact_pdf(
                    "".join(
                        item[3]
                        for line in visual_lines
                        for item in sorted(line, key=lambda entry: entry[1])
                    )
                )
            )
        notes_space_ok = end_y < notes_y - 55
        return 1, tuple(cells), notes_space_ok
    finally:
        text_page.close()
        page.close()
        document.close()


def compact_pdf(value: str) -> str:
    return re.sub(r"\s+", "", value)


def verify_discussion_delivery(
    *,
    docx_path: Path,
    document: ExportDocument,
    data: DiscussionSheetInput,
) -> DiscussionVerification:
    """返回验收结果；任何渲染异常都不伪装成 passed。"""
    data = parse_discussion_sheet(data)
    from prismclaw.engine.document.export.verify import verify_docx

    checks: list[dict[str, str]] = []
    if not renderer_available():
        return DiscussionVerification(
            "unverifiable",
            (_check("renderer_available", False, "missing"),),
            detail="pdf_missing",
        )
    try:
        verify_docx(docx_path, document)
        anchors = delivery_anchors(document)
        checks.append(_check("ir_roundtrip", True))
        text, table_cells = _document_text(docx_path)
    except Exception as exc:
        checks.append(_check("ir_roundtrip", False, type(exc).__name__))
        return DiscussionVerification("failed", tuple(checks), detail=str(exc)[:300])

    def compact(value: str) -> str:
        return re.sub(r"\s+", "", value)

    candidate_table = next(
        (
            rows
            for rows in table_cells
            if rows
            and len(rows[0]) == 4
            and all(
                compact(cell) == header
                for cell, header in zip(rows[0], CANDIDATE_HEADERS, strict=True)
            )
        ),
        [],
    )
    header_ok = bool(candidate_table)
    checks.append(_check("candidate_headers", header_ok))
    expected_rows = len(data.candidates) + 1
    rows_ok = len(candidate_table) == expected_rows and all(
        len(row) == 4 and all(cell.strip() for cell in row) for row in candidate_table[1:]
    )
    checks.append(_check("candidate_rows", rows_ok))

    notes_ok = (
        "讨论意见" in text
        and "讨论意见区结束" in text
        and any(
            len(rows) >= 3 and all(len(cells) == 1 and not cells[0].strip() for cells in rows)
            for rows in table_cells
        )
    )
    checks.append(_check("writable_notes", notes_ok))
    last = data.candidates[-1]
    expected_last_cells = (
        f"{len(data.candidates)}. {last.name}",
        last.supporting_clues,
        last.evidence_gaps,
        last.next_tests,
    )
    last_row = candidate_table[-1] if len(candidate_table) > 1 else []
    last_ok = len(last_row) == 4 and all(
        re.sub(r"\s+", "", expected) in re.sub(r"\s+", "", actual)
        for expected, actual in zip(expected_last_cells, last_row, strict=True)
    )
    checks.append(_check("last_candidate", last_ok))

    if not all(check["status"] == "met" for check in checks):
        return DiscussionVerification(
            "failed", tuple(checks), detail="discussion structure verification failed"
        )

    try:
        pdf = convert(docx_path, "pdf", timeout=60)
        page_count, last_cells, pdf_notes_ok = _pdf_layout(pdf, len(data.candidates), anchors)
    except ConvertError as exc:
        checks.append(_check("pdf_render", False, exc.kind))
        return DiscussionVerification("unverifiable", tuple(checks), detail=f"pdf_{exc.kind}")
    except Exception as exc:
        checks.append(_check("pdf_parse", False, type(exc).__name__))
        return DiscussionVerification("unverifiable", tuple(checks), detail="pdf_unparseable")

    pdf_last_ok = (
        last_cells is not None
        and len(last_cells) == 4
        and all(
            compact(expected) in compact(actual)
            for expected, actual in zip(expected_last_cells, last_cells, strict=True)
        )
    )
    checks.append(
        _check(
            "pdf_last_candidate",
            pdf_last_ok,
            "last row located by coordinates; all four cells required",
        )
    )
    checks.append(_check("pdf_notes", pdf_notes_ok))
    one_page = page_count == 1
    checks.append(_check("one_page", one_page, f"actual={page_count}"))
    if not one_page or not pdf_last_ok or not pdf_notes_ok:
        return DiscussionVerification(
            "failed",
            tuple(checks),
            page_count=page_count,
            detail="page_or_clipping_check_failed",
        )
    return DiscussionVerification(
        "passed",
        tuple(checks),
        page_count=page_count,
    )
