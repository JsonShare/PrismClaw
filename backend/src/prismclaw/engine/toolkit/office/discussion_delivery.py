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


# PDF 几何门只读取矢量路径坐标，不依赖 PDF 文本层：宿主渲染器缺少中文字体时
# 会输出豆腐块字形且 8pt 表头/正文的 ToUnicode 抽取缺失，文本定位会误杀合法
# DOCX。候选表单元格约 107-118pt 宽、17-26pt 高；意见区为 451pt 整行宽、
# 约 47pt 高的三个空框，这些边框/底纹路径在任意字体环境下都稳定存在。
_CANDIDATE_CELL_WIDTH = (80.0, 140.0)
_CANDIDATE_ROW_HEIGHT = (8.0, 60.0)
_NOTES_ROW_WIDTH_MIN = 400.0
_NOTES_ROW_HEIGHT = (25.0, 80.0)
_ROW_CENTER_TOLERANCE = 5.0
_COLUMN_LEFT_TOLERANCE = 2.0
_NOTES_ROW_GAP = 3.0
_MIN_NOTES_SPAN = 100.0
_REGION_GAP = 8.0
_PAGE_BOTTOM_GUARD = 36.0


def _page_rectangles(page: Any) -> list[tuple[float, float, float, float]]:
    """去重后的全部矢量路径包围盒 (left, bottom, right, top)。"""
    rects: set[tuple[float, float, float, float]] = set()
    for obj in page.get_objects():
        if obj.type != 2:  # FPDF_PAGEOBJ_PATH
            continue
        left, bottom, right, top = obj.get_bounds()
        rect = (
            round(float(left), 1),
            round(float(bottom), 1),
            round(float(right), 1),
            round(float(top), 1),
        )
        if rect[2] - rect[0] > 1 and rect[3] - rect[1] > 1:
            rects.add(rect)
    return sorted(rects)


def _cluster_row_bands(
    rects: list[tuple[float, float, float, float]],
    *,
    width_range: tuple[float, float],
    height_range: tuple[float, float],
) -> list[dict[str, Any]]:
    """把同一条表格行内的单元格矩形按纵向中心聚类为行带。"""
    width_low, width_high = width_range
    height_low, height_high = height_range
    cells = [
        rect
        for rect in rects
        if width_low <= rect[2] - rect[0] <= width_high
        and height_low <= rect[3] - rect[1] <= height_high
    ]
    clusters: list[dict[str, Any]] = []
    for rect in sorted(cells, key=lambda item: -(item[1] + item[3]) / 2):
        center = (rect[1] + rect[3]) / 2
        for cluster in clusters:
            if abs(center - cluster["center"]) <= _ROW_CENTER_TOLERANCE:
                cluster["rects"].append(rect)
                cluster["center"] = (
                    cluster["center"] * (len(cluster["rects"]) - 1) + center
                ) / len(cluster["rects"])
                break
        else:
            clusters.append({"center": center, "rects": [rect]})
    bands: list[dict[str, Any]] = []
    for cluster in sorted(clusters, key=lambda item: -item["center"]):
        bands.append(
            {
                "center": cluster["center"],
                "lefts": sorted({rect[0] for rect in cluster["rects"]}),
                "rects": cluster["rects"],
                "bottom": min(rect[1] for rect in cluster["rects"]),
                "top": max(rect[3] for rect in cluster["rects"]),
            }
        )
    return bands


def _candidate_grid_geometry(
    rects: list[tuple[float, float, float, float]],
    row_number: int,
) -> tuple[bool, float | None]:
    """候选表必须恰好渲染“表头 + N 个候选行”共 N+1 个四列行带，且列起点一致。"""
    bands = [
        band
        for band in _cluster_row_bands(
            rects,
            width_range=_CANDIDATE_CELL_WIDTH,
            height_range=_CANDIDATE_ROW_HEIGHT,
        )
        if len(band["lefts"]) == 4 and len(band["rects"]) >= 4
    ]
    if len(bands) != row_number + 1:
        return False, None
    canonical_lefts = bands[0]["lefts"]
    for band in bands[1:]:
        if any(
            abs(actual - expected) > _COLUMN_LEFT_TOLERANCE
            for actual, expected in zip(band["lefts"], canonical_lefts, strict=True)
        ):
            return False, None
    return True, min(band["bottom"] for band in bands)


def _notes_grid_geometry(
    rects: list[tuple[float, float, float, float]],
) -> tuple[bool, float | None]:
    """意见区必须是三个紧密堆叠的整行宽空框，总书写高度达标且未越出页底。"""
    rows = sorted(
        {
            (round(rect[1], 1), round(rect[3], 1))
            for rect in rects
            if rect[2] - rect[0] >= _NOTES_ROW_WIDTH_MIN
            and _NOTES_ROW_HEIGHT[0] <= rect[3] - rect[1] <= _NOTES_ROW_HEIGHT[1]
        },
        key=lambda item: -item[1],
    )
    if len(rows) != 3:
        return False, None
    for (bottom_a, _top_a), (_bottom_b, top_b) in zip(rows, rows[1:], strict=False):
        if abs(bottom_a - top_b) > _NOTES_ROW_GAP:
            return False, None
    top_edge = rows[0][1]
    bottom_edge = rows[-1][0]
    if top_edge - bottom_edge < _MIN_NOTES_SPAN or bottom_edge < _PAGE_BOTTOM_GUARD:
        return False, None
    return True, top_edge


def _pdf_layout(
    pdf_bytes: bytes,
    row_number: int,
) -> tuple[int, bool, bool]:
    """返回页数、候选表行带几何是否完整、意见书写区几何是否完整。

    纯矢量验收：不读取任何 PDF 文本，因此与渲染器的中文字体/ToUnicode
    完整性无关，在生产 Linux 容器与缺中文字体的宿主 macOS 上结论一致。
    四列文本内容的精确核对由 OOXML 回读的 ``last_candidate`` 检查承担。
    """
    import io

    import pypdfium2 as pdfium

    document = pdfium.PdfDocument(io.BytesIO(pdf_bytes))
    page_count = len(document)
    if page_count != 1:
        document.close()
        return page_count, False, False
    page = document[0]
    try:
        rects = _page_rectangles(page)
        candidate_ok, candidate_bottom = _candidate_grid_geometry(rects, row_number)
        notes_ok, notes_top = _notes_grid_geometry(rects)
        # 候选表必须位于意见区上方，两者之间是章节标题与预置意见文本行。
        if (
            candidate_ok
            and notes_ok
            and candidate_bottom is not None
            and notes_top is not None
            and candidate_bottom <= notes_top + _REGION_GAP
        ):
            candidate_ok = False
            notes_ok = False
        return 1, candidate_ok, notes_ok
    finally:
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

    notes_ok = "讨论意见" in text and any(
        len(rows) >= 3 and all(len(cells) == 1 and not cells[0].strip() for cells in rows)
        for rows in table_cells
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
        page_count, pdf_last_ok, pdf_notes_ok = _pdf_layout(pdf, len(data.candidates))
    except ConvertError as exc:
        checks.append(_check("pdf_render", False, exc.kind))
        return DiscussionVerification("unverifiable", tuple(checks), detail=f"pdf_{exc.kind}")
    except Exception as exc:
        checks.append(_check("pdf_parse", False, type(exc).__name__))
        return DiscussionVerification("unverifiable", tuple(checks), detail="pdf_unparseable")

    checks.append(
        _check(
            "pdf_last_candidate",
            pdf_last_ok,
            "candidate grid row bands and region ordering verified by vector geometry",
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
