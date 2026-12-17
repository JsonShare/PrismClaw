"""文档审阅最终交付物：结构化 findings → 原件副本上的可落痕产物。

判断与执行分离：本模块只做确定性的锚点解析与产物生成。LLM 只提供
``findings.json``，不产出成品文件、不手写 OOXML；原件全程只读。

输入形式由原件后缀唯一决定，不依赖 findings 里的声明：

  docx    → Word 原生审阅修订版（w:ins / w:del）
  pdf     → 高亮 + 批注卡片版（非原生修订）
  md / txt → 粘贴文本物化件，没有原件副本，只产出审阅报告

一次审查 = 一个 audit job。调用方用 ``DeliveryRequest`` 显式给出原件、
findings、outbox 与 report 路径；audit_id 由提交工具生成，本模块不生成、
不猜测、不解析时间戳。本模块只被进程内调用，不提供 CLI 入口。
"""

from __future__ import annotations

import hashlib
import io
import json
import math
import re
import unicodedata
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import regex

from prismclaw.engine.toolkit.document_review.errors import FindingsError
from prismclaw.engine.toolkit.office.docx_review_native import (
    build_docx_review_artifact,
    read_docx_agent_text,
)
from prismclaw.schema.agent.review_errors import ReviewError

if TYPE_CHECKING:
    # 仅用于类型标注：pypdf 在函数内延迟导入，模块级导入会拖慢启动。
    from pypdf import PageObject
    from pypdfium2 import PdfDocument, PdfPage, PdfTextPage

_PARA_RE = re.compile(r"^\[([^\]]+)\]\s?(.*)$")
_PARA_DISPLAY_PREFIX_RE = re.compile(r"^(?:\(h\d+\)|•|-|\(table, row \d+, col \d+\))\s?")
# 半透明：实色块容易被读作「删除／否决」，也会遮住正文与手写空间。
_HIGHLIGHT_OPACITY = 0.4
# 编辑类动作 = 需要 original_text 的动作；replace/delete 可由 anchor.quote 派生。
_EDIT_ACTIONS = frozenset({"replace", "insert", "delete"})
_STATUS_LABELS = {
    "not_found": "原文片段未在原件中命中",
    "invalid_original_text": "original_text 不是 anchor.quote 内唯一且可完整映射的编辑子串",
    "ambiguous": "原文片段或实际编辑区间多处命中/相互重叠，无法唯一定位",
    "no_text_layer": "原件无可提取文本层（扫描件）",
    "geometry_unavailable": "已定位但无可用几何，未生成高亮",
    "bridge_failed": "修订桥执行失败，该条未生成落痕",
    "unsupported_story": "原文位于当前不支持自动修订的页眉页脚、文本框或其他 story",
    "unsupported_cross_paragraph": "quote 跨段落，当前不支持跨段修订",
    "unsupported": "当前格式或引用边界不支持该落痕动作；具体建议见审阅报告",
}


@dataclass(frozen=True)
class TextMap:
    """按 Unicode 字素建立 normalized 文本到原文区间的映射。

    一个字素是不可拆分的编辑单元。NFKC 可能把多个码点合成一个字素
    （``e + U+0301``），也可能把一个字素展开成多个字符（``ﬁ``、``㈱``）；
    因此映射必须以整字素为单位，不能逐码点 normalize 后猜测边界。
    """

    normalized: str
    unit_ids: tuple[int, ...]
    source_spans: tuple[tuple[int, int], ...]

    @classmethod
    def build(cls, text: str) -> TextMap:
        parts: list[str] = []
        unit_ids: list[int] = []
        source_spans: list[tuple[int, int]] = []
        graphemes = list(regex.finditer(r"\X", text))
        first = 0
        last = len(graphemes)
        # quote 的首尾空白不承担区分度；编辑范围的首尾空白由 _edit_span
        # 根据 original_text 单独扩展，避免规范化时被静默丢弃。
        while first < last and graphemes[first].group().isspace():
            first += 1
        while last > first and graphemes[last - 1].group().isspace():
            last -= 1
        for match in graphemes[first:last]:
            raw = match.group()
            folded = "".join(
                char for char in unicodedata.normalize("NFKC", raw) if not char.isspace()
            )
            if not folded:
                continue
            unit_id = len(source_spans)
            parts.append(folded)
            unit_ids.extend([unit_id] * len(folded))
            source_spans.append((match.start(), match.end()))
        return cls("".join(parts), tuple(unit_ids), tuple(source_spans))

    def source_span(self, start: int, end: int) -> tuple[int, int] | None:
        """映射完整字素区间；切在 NFKC 展开单元内部时拒绝。"""
        if start < 0 or end > len(self.unit_ids) or start >= end:
            return None
        first_unit, last_unit = self.unit_ids[start], self.unit_ids[end - 1]
        if start > 0 and self.unit_ids[start - 1] == first_unit:
            return None
        if end < len(self.unit_ids) and self.unit_ids[end] == last_unit:
            return None
        return self.source_spans[first_unit][0], self.source_spans[last_unit][1]

    def find_all(
        self, needle: str, start: int = 0, end: int | None = None
    ) -> list[tuple[int, int]]:
        """返回区间内全部重叠的 normalized 命中。"""
        if not needle:
            return []
        limit = len(self.normalized) if end is None else end
        hits: list[tuple[int, int]] = []
        index = self.normalized.find(needle, start, limit)
        while index >= 0:
            hits.append((index, index + len(needle)))
            index = self.normalized.find(needle, index + 1, limit)
        return hits


def _normalize(text: str) -> str:
    return TextMap.build(text).normalized


@dataclass(frozen=True)
class TextHit:
    """一个 story 内的 quote 命中；source_span 为 None 表示切开了完整字素。"""

    paragraph: dict[str, str]
    source_span: tuple[int, int] | None
    normalized_span: tuple[int, int]


@dataclass(frozen=True)
class DocumentText:
    """可定位段落，以及未纳入 paraId 定位的 story 文本。"""

    paragraphs: list[dict[str, str]]
    unsupported_texts: tuple[str, ...] = ()


@dataclass(frozen=True)
class DeliveryRequest:
    """一次审查交付的显式入参；路径由提交工具按 audit job 组装。"""

    source: Path
    findings: dict[str, Any]
    outbox: Path
    report: Path
    source_path: str
    presentation: dict[str, Any]
    report_suffix: str
    source_ref: str = ""
    author: str = "PrismClaw"


def _read_paragraphs(base_bytes: bytes) -> DocumentText:
    """读取修订桥可定位的正文/表格段落，并检测桥未暴露的 story。

    桥的 agent text 只包含带 paraId 的正文段落。为避免把“未读到”误判为
    全文唯一，直接检查 DOCX 包中的页眉页脚、文本框、脚注尾注等独立 story。
    """
    paragraphs: list[dict[str, str]] = []
    text = read_docx_agent_text(base_bytes).text
    for line in text.splitlines():
        match = _PARA_RE.match(line)
        if match:
            paragraph_text = _PARA_DISPLAY_PREFIX_RE.sub("", match.group(2), count=1)
            paragraphs.append({"id": match.group(1).strip(), "text": paragraph_text})
    return DocumentText(
        paragraphs=paragraphs,
        unsupported_texts=_docx_unsupported_texts(base_bytes),
    )


def _docx_unsupported_texts(base_bytes: bytes) -> tuple[str, ...]:
    """提取当前 paraId 定位未覆盖 story 的非空段落文本。"""
    import zipfile
    from xml.etree import ElementTree as ET

    w = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    story_prefixes = (
        "word/header",
        "word/footer",
        "word/footnotes",
        "word/endnotes",
        "word/comments",
    )
    texts: list[str] = []
    try:
        with zipfile.ZipFile(io.BytesIO(base_bytes)) as archive:
            for name in archive.namelist():
                if name.startswith(story_prefixes):
                    roots = [ET.fromstring(archive.read(name))]
                elif name == "word/document.xml":
                    root = ET.fromstring(archive.read(name))
                    # 文本框嵌套在正文 XML 中，但桥的段落映射不保证覆盖它。
                    roots = [node for node in root.iter(f"{w}txbxContent")]
                else:
                    continue
                for root in roots:
                    for paragraph in root.iter(f"{w}p"):
                        text = "".join(node.text or "" for node in paragraph.iter(f"{w}t"))
                        if text.strip():
                            texts.append(text)
    except (zipfile.BadZipFile, ET.ParseError, KeyError) as exc:
        raise FindingsError("DOCX 包结构无效，无法确认 quote 定位范围") from exc
    return tuple(texts)


def _find_text_hits(quote: str, paragraphs: list[dict[str, str]]) -> list[TextHit]:
    """收集所有段落中的全部重叠命中，绝不为每段只保留第一次。"""
    if not quote:
        return []
    hits: list[TextHit] = []
    for paragraph in paragraphs:
        mapper = TextMap.build(paragraph["text"])
        for start, end in mapper.find_all(quote):
            hits.append(TextHit(paragraph, mapper.source_span(start, end), (start, end)))
    return hits


def _cross_paragraph_quote(quote: str, paragraphs: list[dict[str, str]]) -> bool:
    """仅在没有段内命中时，判断 quote 是否只存在于跨段拼接中。"""
    if not quote or len(paragraphs) < 2:
        return False
    chunks = [_normalize(paragraph["text"]) for paragraph in paragraphs]
    boundaries: set[int] = set()
    total = 0
    for chunk in chunks[:-1]:
        total += len(chunk)
        boundaries.add(total)
    joined = "".join(chunks)
    start = joined.find(quote)
    while start >= 0:
        end = start + len(quote)
        if any(start < boundary < end for boundary in boundaries):
            return True
        start = joined.find(quote, start + 1)
    return False


def _resolve_hit_status(
    hits: list[TextHit], unsupported_hits: list[TextHit]
) -> tuple[str, TextHit | None]:
    """所有 story 的命中统一计数；只有唯一且可映射的正文命中可编辑。"""
    total = len(hits) + len(unsupported_hits)
    if total > 1:
        return ("ambiguous" if hits else "unsupported_story"), None
    if unsupported_hits:
        return "unsupported_story", None
    if not hits:
        return "not_found", None
    hit = hits[0]
    if hit.source_span is None:
        return "unsupported", None
    return "located", hit


def _outer_space_counts(text: str) -> tuple[int, int]:
    graphemes = list(regex.finditer(r"\X", text))
    leading = 0
    for match in graphemes:
        if not match.group().isspace():
            break
        leading += 1
    trailing = 0
    for match in reversed(graphemes[leading:]):
        if not match.group().isspace():
            break
        trailing += 1
    return leading, trailing


def _quote_source_span(quote: str, hit: TextHit) -> tuple[int, int] | None:
    """恢复 quote 核心及其声明的首尾空白在原文中的完整范围。"""
    if hit.source_span is None:
        return None
    leading, trailing = _outer_space_counts(quote)
    return _extend_space(hit.paragraph["text"], *hit.source_span, leading, trailing, strict=False)


def _extend_space(
    paragraph: str,
    start: int,
    end: int,
    leading: int,
    trailing: int,
    *,
    strict: bool = True,
) -> tuple[int, int] | None:
    """扩展首尾空白；strict=False 时仅扩展实际存在的 quote 外层空白。"""
    graphemes = list(regex.finditer(r"\X", paragraph))
    starts = {match.start(): index for index, match in enumerate(graphemes)}
    ends = {match.end(): index for index, match in enumerate(graphemes)}
    start_index = starts.get(start)
    end_index = ends.get(end)
    if start_index is None or end_index is None:
        return None
    for _ in range(leading):
        if start_index == 0 or not graphemes[start_index - 1].group().isspace():
            if strict:
                return None
            break
        start_index -= 1
    for _ in range(trailing):
        if end_index + 1 >= len(graphemes) or not graphemes[end_index + 1].group().isspace():
            if strict:
                return None
            break
        end_index += 1
    return graphemes[start_index].start(), graphemes[end_index].end()


def _resolve_edit_span(
    original: str, hit: TextHit, quote_span: tuple[int, int]
) -> tuple[str, tuple[int, int] | None]:
    """返回编辑状态与原文 span，并恢复 original_text 的显式首尾空白。"""
    if hit.source_span is None:
        return "invalid_original_text", None
    paragraph = hit.paragraph["text"]
    mapper = TextMap.build(paragraph)
    normalized = _normalize(original)
    candidates = mapper.find_all(normalized, *hit.normalized_span)
    if not candidates:
        return "invalid_original_text", None
    if len(candidates) > 1:
        return "ambiguous", None
    core_span = mapper.source_span(*candidates[0])
    if core_span is None:
        return "invalid_original_text", None

    leading, trailing = _outer_space_counts(original)
    if leading or trailing:
        extended = _extend_space(paragraph, *core_span, leading, trailing)
        if extended is None:
            return "invalid_original_text", None
        core_span = extended
    if core_span[0] < quote_span[0] or core_span[1] > quote_span[1]:
        return "invalid_original_text", None
    return "located", core_span


def _mark_item_stage(
    item: dict[str, Any],
    *,
    search: str,
    anchor: str | None = None,
    target: str | None = None,
) -> None:
    item["search_status"] = search
    item["anchor_status"] = anchor or search
    item["target_status"] = target


def _resolve_docx(finding: dict[str, Any], document: DocumentText) -> dict[str, Any]:
    """全文命中集合决定状态；只有恰好一个 hit 才产生 paraId/span。"""
    quote = _normalize(finding["anchor"]["quote"])
    item: dict[str, Any] = {
        "id": finding["id"],
        "finding": finding,
        "para_id": None,
        "paragraph_text": None,
        "status": "no_text_layer" if not document.paragraphs else "not_found",
        "hit_count": 0,
    }
    multiline = "\n" in finding["anchor"]["quote"] or "\r" in finding["anchor"]["quote"]
    hits = _find_text_hits(quote, document.paragraphs)
    unsupported_paragraphs = [{"id": "", "text": text} for text in document.unsupported_texts]
    unsupported_hits = _find_text_hits(quote, unsupported_paragraphs)
    item["hit_count"] = len(hits) + len(unsupported_hits)
    status, hit = _resolve_hit_status(hits, unsupported_hits)
    cross_paragraph_found = False
    if status == "not_found":
        if multiline:
            status = "unsupported_cross_paragraph"
        elif not document.paragraphs and not unsupported_paragraphs:
            status = "no_text_layer"
        elif _cross_paragraph_quote(quote, document.paragraphs):
            status = "unsupported_cross_paragraph"
            cross_paragraph_found = True
        elif _cross_paragraph_quote(quote, unsupported_paragraphs):
            status = "unsupported_story"
            cross_paragraph_found = True
    item["status"] = status
    if hit is None:
        search = "candidate_found" if item["hit_count"] or cross_paragraph_found else status
        _mark_item_stage(
            item,
            search=search,
            anchor=status,
            target="not_ready" if search == "candidate_found" else None,
        )
        return item

    _mark_item_stage(item, search="candidate_found", anchor="resolved")
    quote_span = _quote_source_span(finding["anchor"]["quote"], hit)
    item.update(
        para_id=hit.paragraph["id"],
        paragraph_text=hit.paragraph["text"],
        quote_span=quote_span,
    )
    if finding["action"] in _EDIT_ACTIONS:
        if quote_span is None:
            item["status"] = "invalid_original_text"
            _mark_item_stage(
                item, search="candidate_found", anchor="resolved", target=item["status"]
            )
            return item
        edit_status, edit_span = _resolve_edit_span(finding["original_text"], hit, quote_span)
        if edit_status != "located" or edit_span is None:
            item["status"] = edit_status
            _mark_item_stage(item, search="candidate_found", anchor="resolved", target=edit_status)
            return item
        item["edit_span"] = edit_span
    item["status"] = "located"
    _mark_item_stage(item, search="candidate_found", anchor="resolved", target="ready")
    return item


def _char_matrix_angle(textpage: PdfTextPage, char_index: int) -> float | None:
    raw_page = getattr(textpage, "raw", None)
    if raw_page is None:
        return None
    from pypdfium2.raw import FS_MATRIX, FPDFText_GetMatrix

    matrix = FS_MATRIX()
    if not FPDFText_GetMatrix(raw_page, char_index, matrix):
        return None
    return math.atan2(float(matrix.b), float(matrix.a))


def _char_origin(textpage: PdfTextPage, char_index: int) -> tuple[float, float] | None:
    import ctypes

    raw_page = getattr(textpage, "raw", None)
    if raw_page is None:
        return None
    from pypdfium2.raw import FPDFText_GetCharOrigin

    x, y = ctypes.c_double(), ctypes.c_double()
    if not FPDFText_GetCharOrigin(raw_page, char_index, ctypes.byref(x), ctypes.byref(y)):
        return None
    return x.value, y.value


def _horizontal_page_lines(
    source_page: PageObject | None,
) -> tuple[tuple[float, float, float], ...]:
    """Return stroked horizontal lines in page coordinates.

    This is intentionally limited to direct page-content paths. XObjects,
    curves and fills remain unsupported, so their gaps fail closed.
    """
    if source_page is None or int(source_page.get("/Rotate", 0)) % 360 != 0:
        # Content-stream coordinates are not visual coordinates on rotated
        # pages. Disable this optional evidence instead of matching the wrong
        # gap; ordinary text search remains available.
        return ()
    from pypdf import Transformation
    from pypdf.errors import PdfReadError
    from pypdf.generic import ContentStream

    try:
        content = ContentStream(source_page.get_contents(), source_page.pdf)
        ctm = Transformation()
        stack: list[Transformation] = []
        current: list[tuple[float, float]] = []
        lines: list[tuple[float, float, float]] = []
        for operands, operator in content.operations:
            try:
                values = [float(value) for value in operands]
            except (TypeError, ValueError):
                values = []
            if operator == b"q":
                stack.append(ctm)
            elif operator == b"Q" and stack:
                ctm = stack.pop()
            elif operator == b"cm" and len(values) == 6:
                # Transformation 要的是 6 元组，values 是 list[float]：
                # 先解包成 6 个具名分量，类型才和 len(values) == 6 的检查对得上。
                a, b, c, d, e, f = values
                ctm = ctm.transform(Transformation((a, b, c, d, e, f)))
            elif operator == b"m" and len(values) == 2:
                current = [ctm.apply_on((values[0], values[1]))]
            elif operator == b"l" and len(values) == 2:
                current.append(ctm.apply_on((values[0], values[1])))
            elif operator in (b"S", b"s") and len(current) >= 2:
                for first, second in zip(current, current[1:], strict=False):
                    if abs(first[1] - second[1]) > 1.0:
                        continue
                    if abs(first[0] - second[0]) <= 2.0:
                        continue
                    lines.append(
                        (
                            min(first[0], second[0]),
                            max(first[0], second[0]),
                            (first[1] + second[1]) / 2,
                        )
                    )
                current = []
            elif operator in (b"n", b"f", b"F", b"f*"):
                current = []
        return tuple(lines)
    except (KeyError, TypeError, ValueError, OSError, PdfReadError):
        return ()


def _underlines_gap(
    page_lines: tuple[tuple[float, float, float], ...],
    left: float,
    right: float,
    baseline: float,
    height: float,
) -> bool:
    gap_width = right - left
    if gap_width <= 0:
        return True
    height = max(8.0, height)
    intervals: list[tuple[float, float]] = []
    for line_left, line_right, line_y in page_lines:
        if not -0.5 * height <= baseline - line_y <= 1.5 * height:
            continue
        # The rule must belong to this gap. A page-wide table/border line is
        # not a license to concatenate distant columns.
        if line_left < left - 0.75 * height or line_right > right + 0.75 * height:
            continue
        overlap_left = max(left, line_left)
        overlap_right = min(right, line_right)
        if overlap_right > overlap_left:
            intervals.append((overlap_left, overlap_right))
    intervals.sort()
    covered = 0.0
    # 用一个可空元组承载"当前合并区间"，两端一起窄化。拆成两个变量时
    # ``current_right is None`` 只能窄化一端，另一端在 if/elif 分支里仍是
    # ``float | None``，减号两侧类型就不成立。
    merged: tuple[float, float] | None = None
    for interval_left, interval_right in intervals:
        if merged is None:
            merged = (interval_left, interval_right)
            continue
        merged_left, merged_right = merged
        if interval_left <= merged_right:
            merged = (merged_left, max(merged_right, interval_right))
        else:
            covered += merged_right - merged_left
            merged = (interval_left, interval_right)
    if merged is not None:
        covered += merged[1] - merged[0]
    # Require a real printed fill line across most of the gap. A short rule or
    # a line on another baseline cannot turn a column jump into legal text.
    return covered >= 0.8 * gap_width


def _native_geometry_is_continuous(
    textpage: PdfTextPage,
    indices: tuple[int, ...],
    raw_lines: list[list[int]] | None = None,
    page_lines: tuple[tuple[float, float, float], ...] = (),
) -> bool:
    """Validate a native hit against conservative visual-line evidence.

    Within one raw line, large positive gaps indicate a column jump. Across
    lines, compare the *full* raw lines' left edges: a quote may start midway
    through its first line, so comparing only selected fragment lefts would
    reject ordinary clauses. Non-consecutive or differently aligned lines are
    not a proven reading path and remain unhighlighted.
    """
    lines = raw_lines if raw_lines is not None else _raw_line_indices(textpage)
    raw_geometry: dict[int, tuple[float, float, float, float] | None] = {}

    def line_geometry(line_index: int) -> tuple[float, float, float, float] | None:
        if line_index in raw_geometry:
            return raw_geometry[line_index]
        boxes = []
        for char_index in lines[line_index]:
            char = textpage.get_text_range(char_index, 1)
            box = _visible_char_box(textpage, char_index, char)
            if box is not None:
                boxes.append(box)
        if not boxes:
            raw_geometry[line_index] = None
            return None
        result = (
            min(box[0] for box in boxes),
            min(box[1] for box in boxes),
            max(box[2] for box in boxes),
            max(box[3] for box in boxes),
        )
        raw_geometry[line_index] = result
        return result

    line_for = {
        char_index: line_index for line_index, line in enumerate(lines) for char_index in line
    }
    selected_by_line: dict[int, list[tuple[int, tuple[float, float, float, float]]]] = {}
    for index in indices:
        char = textpage.get_text_range(index, 1)
        box = _visible_char_box(textpage, index, char)
        line_index = line_for.get(index)
        if box is None or line_index is None:
            continue
        selected_by_line.setdefault(line_index, []).append((index, box))
    if not selected_by_line:
        return False

    lefts = []
    for line_index, selected in selected_by_line.items():
        previous: tuple[float, float, float, float] | None = None
        for _, box in selected:
            if previous is not None:
                height = max(previous[3] - previous[1], box[3] - box[1], 1.0)
                previous_center = (previous[1] + previous[3]) / 2
                current_center = (box[1] + box[3]) / 2
                same_baseline = abs(previous_center - current_center) <= 1.2 * height
                gap = box[0] - previous[2]
                ordinary_gap = gap <= max(3.0, 1.2 * height)
                filled_gap = (
                    not ordinary_gap
                    and same_baseline
                    and gap > 0
                    and _underlines_gap(
                        page_lines,
                        previous[2],
                        box[0],
                        previous_center,
                        height,
                    )
                )
                if not same_baseline or not (ordinary_gap or filled_gap):
                    return False
            previous = box
        geometry = line_geometry(line_index)
        if geometry is None:
            return False
        line_boxes = [
            box
            for char_index in lines[line_index]
            if (char := textpage.get_text_range(char_index, 1))
            and not char.isspace()
            and (box := _visible_char_box(textpage, char_index, char)) is not None
        ]
        heights = sorted(box[3] - box[1] for box in line_boxes)
        height = max(8.0, heights[len(heights) // 2]) if heights else geometry[3] - geometry[1]
        lefts.append((line_index, geometry[0], height, geometry))

    if len(lefts) == 1:
        return True
    line_ids = sorted(row[0] for row in lefts)
    if any(right != left + 1 for left, right in zip(line_ids, line_ids[1:], strict=False)):
        return False
    _, first_left, first_height, first_box = lefts[0]
    _, later_left, later_height, _ = lefts[1]
    aligned_later_lines = all(
        abs(left - later_left) <= max(3.0, 0.45 * max(height, later_height, 1.0))
        for _, left, height, _ in lefts[2:]
    )
    if not aligned_later_lines:
        return False
    if abs(later_left - first_left) <= max(3.0, 0.45 * first_height):
        return True

    # Two specific single-column layouts may change the left edge:
    # 1. a clause first-line indent followed by body-aligned lines;
    # 2. a colon-terminated guide followed by at least two uniformly indented
    #    short options. A hanging indent without those option/guide cues is
    #    still rejected.
    if abs(first_left - later_left) > 6.0 * first_height:
        return False
    list_path = first_left < later_left
    if list_path:
        first_text = "".join(
            textpage.get_text_range(index, 1) for index in lines[line_ids[0]]
        ).strip()
        if not any(mark in first_text for mark in (":", "：")):
            return False
    page_line_rows: list[tuple[tuple[float, float, float, float], float]] = []
    for page_line_index in range(len(lines)):
        box = line_geometry(page_line_index)
        if box is None:
            continue
        line_height = box[3] - box[1]
        if line_height >= 0.7 * first_height:
            page_line_rows.append((box, line_height))
    body_left = first_left if list_path else later_left
    body_lines = [
        (box, height)
        for box, height in page_line_rows
        if abs(box[0] - body_left) <= max(3.0, 0.45 * height)
    ]
    if len(body_lines) < (1 if list_path else 3):
        return False
    if sum(box[2] - box[0] > 12.0 * height for box, height in body_lines) < (0 if list_path else 2):
        return False
    if list_path:
        option_lines = lefts[1:]
        if any(box[2] - box[0] > 40.0 * height for _, _, height, box in option_lines):
            return False
        if any(
            abs(left - later_left) > max(3.0, 0.45 * height) for _, left, height, _ in option_lines
        ):
            return False
        # A quote covering only one option needs the following unselected line
        # to prove that this is a list. If several options are already in the
        # quote, no additional fourth option is required.
        if len(lefts) < 3:
            if line_ids[-1] + 1 >= len(lines):
                return False
            next_option = line_geometry(line_ids[-1] + 1)
            if next_option is None:
                return False
            next_height = max(8.0, next_option[3] - next_option[1])
            if abs(next_option[0] - later_left) > max(3.0, 0.45 * next_height):
                return False
            last_box = lefts[-1][3]
            pitch = last_box[1] - next_option[1]
            scale = max(lefts[-1][2], next_height, 1.0)
            if not 0.5 * scale <= pitch <= max(56.0, 6.0 * scale):
                return False
    for (_, left, height, box), (_, next_left, next_height, next_box) in zip(
        lefts, lefts[1:], strict=False
    ):
        if abs(left - next_left) > max(3.0, 8.0 * max(height, next_height)):
            return False
        pitch = box[1] - next_box[1]
        scale = max(height, next_height, 1.0)
        if not 0.5 * scale <= pitch <= max(56.0, 6.0 * scale):
            return False
    return True


def _quad_from_char_indices(textpage: PdfTextPage, indices: Iterable[int]) -> list[float]:
    """把命中字符按视觉行合成 QuadPoints（每 quad 8 数）。

    分段只看相邻可见字符：倾斜基线逐字漂移，用「与行首差」会把一行越切
    越碎；同基线但中间隔开大空隙（分栏）则必须断开。空格的字形框往往
    退化成一条零高细线，只能作为水平邻接证据，不能刷新垂直基准。
    """
    segments: list[list[tuple[int, tuple[float, float, float, float]]]] = []
    previous: tuple[float, float, float, float] | None = None
    for char_index in indices:
        get_text = getattr(textpage, "get_text_range", None)
        char = get_text(char_index, 1) if callable(get_text) else ""
        box = (
            _visible_char_box(textpage, char_index, char)
            if char and not char.isspace()
            else textpage.get_charbox(char_index)
        )
        if box is None:
            continue
        left, bottom, right, top = box
        if right <= left:
            continue
        if previous is None:
            if top > bottom:
                segments.append([(char_index, box)])
                previous = box
            continue

        prev_bottom, prev_right, prev_top = previous[1:]
        # 以字高而非字宽作为阈值：窄字形（l/i）会让「两字宽」误把正常词距
        # 判成分栏，而分栏空隙通常是数十个字形宽。
        height = max(prev_top - prev_bottom, top - bottom, 1.0)
        adjacent = left - prev_right <= 1.2 * height
        if top - bottom < 0.3 * height:
            # 空格等退化字形：仅当水平相邻且垂直中心接近时并入当前段。
            if adjacent and abs((bottom + top) - (prev_bottom + prev_top)) <= 1.2 * height:
                segments[-1].append((char_index, box))
            continue

        # 相邻字符的垂直中心接近即视为同一行；基线倾斜逐步漂移也在容差内。
        same_row = abs((bottom + top) - (prev_bottom + prev_top)) <= 1.2 * height
        if adjacent and same_row:
            segments[-1].append((char_index, box))
        else:
            segments.append([(char_index, box)])
        previous = box

    quad: list[float] = []
    for parts in sorted(segments, key=lambda s: max(box[3] for _, box in s), reverse=True):
        # Character boxes are axis-aligned even for rotated text. Use the text
        # matrix for the baseline; glyph-center covariance is unreliable for
        # short words because ascenders/descenders look like a slope.
        first_index = parts[0][0]
        last_index = parts[-1][0]
        angle = _char_matrix_angle(textpage, first_index)
        if angle is None:
            first_origin = _char_origin(textpage, first_index)
            last_origin = _char_origin(textpage, last_index)
            if first_origin and last_origin and last_origin[0] != first_origin[0]:
                angle = math.atan2(
                    last_origin[1] - first_origin[1],
                    last_origin[0] - first_origin[0],
                )
            else:
                angle = 0.0
        cosine, sine = math.cos(angle), math.sin(angle)
        projected = [
            (cosine * x + sine * y, -sine * x + cosine * y)
            for _, box in parts
            for x, y in ((box[0], box[1]), (box[2], box[1]), (box[0], box[3]), (box[2], box[3]))
        ]
        u0 = min(u for u, _ in projected)
        u1 = max(u for u, _ in projected)
        v0 = min(v for _, v in projected)
        v1 = max(v for _, v in projected)
        # PDF QuadPoints order is upper-left, upper-right, lower-left, lower-right
        # along the reading direction, with "upper" defined by the baseline normal.
        for u, v in ((u0, v1), (u1, v1), (u0, v0), (u1, v0)):
            quad.extend((cosine * u - sine * v, sine * u + cosine * v))
    return quad


@dataclass(frozen=True)
class PdfTextOrder:
    """Independently matchable reading path and direct raw character indices."""

    text: str
    chars: tuple[int, ...]


def _raw_line_indices(textpage: PdfTextPage) -> list[list[int]]:
    lines: list[list[int]] = []
    current: list[int] = []
    for index in range(textpage.count_chars()):
        char = textpage.get_text_range(index, 1)
        if char in ("\r", "\n"):
            if current:
                lines.append(current)
                current = []
        else:
            # Empty extraction results may still occupy an internal index;
            # retain them here and omit them only when constructing text.
            current.append(index)
    if current:
        lines.append(current)
    return lines


def _visible_char_box(
    textpage: PdfTextPage,
    index: int,
    char: str,
) -> tuple[float, float, float, float] | None:
    if not char or char.isspace() or any(unicodedata.combining(unit) for unit in char):
        return None
    box = textpage.get_charbox(index)
    left, bottom, right, top = box
    if right <= left:
        return None
    if top - bottom < 0.05:
        return None
    if top - bottom < 4.0 and len(char) == 1 and unicodedata.category(char) == "Lo":
        # Some PDF producers attach an underline's bounds to the tight glyph
        # box of an otherwise normal CJK character. The loose font box from
        # the same PDFium character remains consistent with its origin and
        # neighbouring glyphs; do not treat this parser artifact as a column
        # jump or a different baseline.
        try:
            loose = textpage.get_charbox(index, loose=True)
        except (ValueError, TypeError, RuntimeError):
            loose = None
        if loose is not None and loose[3] - loose[1] >= 8.0:
            return cast(tuple[float, float, float, float], loose)
    return cast(tuple[float, float, float, float], box)


def _text_object_id(textpage: PdfTextPage, index: int) -> int | None:
    """Return stable identity for the PDF text object owning a raw character."""
    raw_page = getattr(textpage, "raw", None)
    if raw_page is None:
        return None
    import ctypes

    from pypdfium2.raw import FPDFText_GetTextObject

    obj = FPDFText_GetTextObject(raw_page, index)
    return ctypes.cast(obj, ctypes.c_void_p).value if obj else None


def _text_matrix_origin(textpage: PdfTextPage, index: int) -> tuple[float, float] | None:
    raw_page = getattr(textpage, "raw", None)
    if raw_page is None:
        return None
    from pypdfium2.raw import FS_MATRIX, FPDFText_GetMatrix

    matrix = FS_MATRIX()
    if not FPDFText_GetMatrix(raw_page, index, matrix):
        return None
    return float(matrix.e), float(matrix.f)


def _pdf_operand_bytes(value: object) -> bytes | None:
    """Return the original PDF string bytes, before PDFDocEncoding coercion."""
    if isinstance(value, bytes):
        original = getattr(value, "original_bytes", None)
        if isinstance(original, bytes):
            return original
        return bytes(value)
    if isinstance(value, str):
        original = getattr(value, "original_bytes", None)
        if isinstance(original, bytes):
            return original
        try:
            return value.encode("latin-1")
        except UnicodeEncodeError:
            return None
    return None


def _display_operand_text(operands: list[Any], font: object = None) -> str | None:
    """Decode a Tj/TJ operand with its actual content-stream font.

    pypdf represents some strings as ``TextStringObject`` already decoded via
    PDFDocEncoding.  ToUnicode maps the original character codes, so applying
    the map to ``str(operand)`` corrupts high byte values.  Return ``None`` when
    the raw bytes or font mapping cannot be proven.
    """
    if not operands:
        return ""
    value = operands[0]
    parts = value if isinstance(value, list) else [value]
    chunks: list[str] = []
    for part in parts:
        if isinstance(part, (int, float)) and not isinstance(part, bool):
            continue
        raw = _pdf_operand_bytes(part)
        if raw is None:
            return None
        if font is None:
            return None
        character_map = getattr(font, "character_map", None)
        if not isinstance(character_map, dict):
            return None
        chunks.append("".join(character_map.get(chr(code), chr(code)) for code in raw))
    return "".join(chunks)


def _compact_pdf_text(value: str) -> str:
    return "".join(char for char in _normalize(value) if not char.isspace())


def _tj_has_positioning_adjustment(operands: list[Any]) -> bool:
    """Return True when a TJ array can move the text matrix between glyph runs."""
    if not operands or not isinstance(operands[0], list):
        return False
    return any(
        isinstance(item, (int, float)) and not isinstance(item, bool) and float(item) != 0.0
        for item in operands[0]
    )


def _font_continuation_edges(
    source_page: PageObject,
    pdf_page: PdfPage,
    textpage: PdfTextPage,
) -> frozenset[tuple[int, int]]:
    """Prove adjacent text objects are font-only continuations in one BT.

    Content-stream display operations must correspond one-to-one with PDFium
    text objects.  Otherwise no edge is trusted.  Form XObjects and reordered or
    unsupported content therefore fall back to fail-closed line splitting.
    """
    import ctypes

    from pypdf.generic import ContentStream
    from pypdfium2.raw import (
        FPDF_PAGEOBJ_TEXT,
        FPDFPage_CountObjects,
        FPDFPage_GetObject,
        FPDFPageObj_GetType,
        FPDFTextObj_GetText,
    )

    try:
        from pypdf._font import Font

        resources = source_page.get("/Resources", {}).get_object()
        font_resources = resources.get("/Font", {}).get_object()
        fonts = {
            str(name): Font.from_font_resource(reference.get_object())
            for name, reference in font_resources.items()
        }
        content = ContentStream(source_page.get_contents(), source_page.pdf)
        display_texts: list[str | None] = []
        allowed_display_edges: set[tuple[int, int]] = set()
        in_text = False
        previous_display: int | None = None
        current_font: Font | None = None
        for operands, operator in content.operations:
            if operator == b"BT":
                in_text = True
                previous_display = None
                continue
            if operator == b"ET":
                in_text = False
                previous_display = None
                current_font = None
                continue
            if operator == b"Tf":
                # Font changes (including redundant Tf before every glyph run)
                # are allowed only when both decoded objects verify. Matrix and
                # positioning operators below still break the edge.
                current_font = fonts.get(str(operands[0])) if operands else None
                continue
            if operator == b"TL":
                continue
            if operator in (b"Tj", b"TJ"):
                if not in_text:
                    previous_display = None
                    continue
                current = len(display_texts)
                display_texts.append(_display_operand_text(operands, current_font))
                shifted = _tj_has_positioning_adjustment(operands)
                if previous_display is not None and not shifted:
                    allowed_display_edges.add((previous_display, current))
                # A nonzero adjustment in the current TJ can jump to another
                # column even without Tm/Td. It must not seed a following edge.
                previous_display = None if shifted else current
                continue
            # Includes Tm/Td/TD/T*, graphics state and XObject invocation.
            previous_display = None

        objects: list[tuple[int, str]] = []
        for object_index in range(FPDFPage_CountObjects(pdf_page.raw)):
            obj = FPDFPage_GetObject(pdf_page.raw, object_index)
            if FPDFPageObj_GetType(obj) != FPDF_PAGEOBJ_TEXT:
                continue
            length = FPDFTextObj_GetText(obj, textpage.raw, None, 0)
            if length < 0 or length % 2:
                return frozenset()
            buffer = (ctypes.c_ushort * (length // 2))()
            written = FPDFTextObj_GetText(obj, textpage.raw, buffer, length)
            if written != length:
                return frozenset()
            text = ctypes.string_at(buffer, length).decode("utf-16-le")
            text = text.removesuffix("\x00")
            object_id = ctypes.cast(obj, ctypes.c_void_p).value
            if object_id is None:
                return frozenset()
            objects.append((object_id, text))

        if len(objects) != len(display_texts):
            return frozenset()
        verified = [
            display is not None and _compact_pdf_text(object_text) == _compact_pdf_text(display)
            for (_, object_text), display in zip(objects, display_texts, strict=True)
        ]
        return frozenset(
            (objects[previous][0], objects[current][0])
            for previous, current in allowed_display_edges
            if verified[previous] and verified[current]
        )
    except (KeyError, TypeError, ValueError, UnicodeError):
        return frozenset()


def _visual_lines(
    textpage: PdfTextPage,
    font_edges: frozenset[tuple[int, int]],
) -> list[list[list[int]]]:
    """Split at unexplained gaps and separate unproven objects on one raw line."""
    lines: list[list[list[int]]] = []
    for raw_line in _raw_line_indices(textpage):
        runs: list[list[int]] = []
        current: list[int] = []
        previous_box: tuple[float, float, float, float] | None = None
        previous_object: int | None = None
        previous_origin: tuple[float, float] | None = None
        for index in raw_line:
            char = textpage.get_text_range(index, 1)
            box = _visible_char_box(textpage, index, char)
            object_id = _text_object_id(textpage, index)
            origin = _text_matrix_origin(textpage, index) if box is not None else None
            split = False
            if current and previous_box is not None and box is not None:
                height = max(previous_box[3] - previous_box[1], box[3] - box[1], 1.0)
                split = box[0] - previous_box[2] > max(12.0, 1.5 * height)
            font_continuation = (
                previous_object is not None
                and object_id is not None
                and (previous_object, object_id) in font_edges
            )
            if (
                current
                and object_id is not None
                and previous_object is not None
                and object_id != previous_object
                and not font_continuation
            ):
                # Distinct objects at ordinary word spacing are indistinguishable
                # from columns by geometry alone. Never bridge them speculatively.
                split = True
            if (
                current
                and origin is not None
                and previous_origin is not None
                and math.hypot(
                    origin[0] - previous_origin[0],
                    origin[1] - previous_origin[1],
                )
                > 1.0
                and not font_continuation
            ):
                split = True
            if split:
                runs.append(current)
                current = []
                previous_box = None
                previous_object = None
                previous_origin = None
            current.append(index)
            if object_id is not None and object_id != previous_object:
                # PDFium can attach a space at a object boundary while giving it
                # no visible box/matrix. Do not compare the next glyph's origin
                # with the preceding object after that boundary.
                previous_origin = None
            if box is not None:
                previous_box = box
                previous_origin = origin
            if object_id is not None:
                previous_object = object_id
        if current:
            runs.append(current)
        lines.append(runs)
    return lines


def _run_geometry(
    textpage: PdfTextPage,
    run: list[int],
) -> tuple[float, float, float] | None:
    """Return left origin, baseline and visible height for one raw-line run."""
    visible = [
        (index, box)
        for index in run
        if (box := _visible_char_box(textpage, index, textpage.get_text_range(index, 1)))
        is not None
    ]
    if not visible:
        return None
    first_index, first_box = visible[0]
    origin = _char_origin(textpage, first_index)
    left = origin[0] if origin is not None else first_box[0]
    baseline = origin[1] if origin is not None else (first_box[1] + first_box[3]) / 2
    top = max(box[3] for _, box in visible)
    bottom = min(box[1] for _, box in visible)
    return left, baseline, max(top - bottom, 1.0)


def _reading_sequences(
    textpage: PdfTextPage,
    lines: list[list[list[int]]],
) -> list[list[list[int]]]:
    """Connect only unique, left-aligned continuations on adjacent raw lines.

    Horizontal overlap is not evidence of column membership: long lines can
    cross another column's x-range, and PDFium can place two columns on one raw
    line.  Runs on the same raw line are therefore never concatenated, and a
    line cannot skip an intervening raw line.  Missing or ambiguous geometry
    starts a new sequence instead of producing a speculative highlight.
    """
    sequences: list[list[list[int]]] = []
    # run, geometry, path, direction of the last baseline step (-1/0/1)
    previous: list[
        tuple[
            list[int],
            tuple[float, float, float],
            list[list[int]],
            int,
        ]
    ] = []
    for line in lines:
        current: list[tuple[list[int], tuple[float, float, float]]] = []
        for run in line:
            geometry = _run_geometry(textpage, run)
            if geometry is not None:
                current.append((run, geometry))

        candidates: list[list[int]] = []
        for _, geometry in current:
            left, baseline, height = geometry
            matches: list[int] = []
            for previous_index, (_, previous_geometry, _, _) in enumerate(previous):
                previous_left, previous_baseline, previous_height = previous_geometry
                scale = max(height, previous_height)
                if abs(left - previous_left) > max(3.0, 0.45 * scale):
                    continue
                pitch = abs(baseline - previous_baseline)
                if not 0.5 * scale <= pitch <= max(56.0, 6.0 * scale):
                    continue
                matches.append(previous_index)
            candidates.append(matches)

        chosen: dict[int, int] = {}
        for matches in candidates:
            if len(matches) == 1:
                previous_index = matches[0]
                chosen[previous_index] = chosen.get(previous_index, 0) + 1

        next_previous: list[
            tuple[
                list[int],
                tuple[float, float, float],
                list[list[int]],
                int,
            ]
        ] = []
        for (run, geometry), matches in zip(current, candidates, strict=True):
            connected = False
            if len(matches) == 1:
                previous_index = matches[0]
                if chosen[previous_index] == 1:
                    _, previous_geometry, path, previous_direction = previous[previous_index]
                    delta = geometry[1] - previous_geometry[1]
                    direction = 1 if delta > 0 else -1
                    if previous_direction == 0 or previous_direction == direction:
                        if direction < 0:
                            path.append(run)
                        else:
                            # PDFium emits bottom-to-top raw lines on some /Rotate 90
                            # pages. Preserve reading order without a global y sort.
                            path.insert(0, run)
                        next_previous.append((run, geometry, path, direction))
                        connected = True
            if not connected:
                path = [run]
                sequences.append(path)
                next_previous.append((run, geometry, path, 0))
        previous = next_previous
    return sequences


def _direct_text_order(
    textpage: PdfTextPage,
    runs: list[list[int]],
) -> PdfTextOrder:
    text_parts: list[str] = []
    char_map: list[int] = []
    for line_index, line_chars in enumerate(runs):
        if line_index:
            text_parts.append("\n")
            char_map.append(-1)
        for char_index in line_chars:
            char = textpage.get_text_range(char_index, 1)
            if not char or char in ("\r", "\n"):
                continue
            text_parts.append(char)
            # source_span uses Python string offsets. One PDFium raw index may
            # yield multiple code points, so expand the map to the same length.
            char_map.extend([char_index] * len(char))
    text = "".join(text_parts)
    if len(text) != len(char_map):
        raise FindingsError("PDF character mapping is inconsistent")
    return PdfTextOrder(text, tuple(char_map))


def _pdf_text_orders(
    textpage: PdfTextPage,
    font_edges: frozenset[tuple[int, int]],
) -> tuple[PdfTextOrder, ...]:
    """Return independently matchable, explicitly ordered reading paths."""
    lines = _visual_lines(textpage, font_edges)
    if not lines:
        return ()
    sequences = _reading_sequences(textpage, lines)
    return tuple(_direct_text_order(textpage, sequence) for sequence in sequences)


def _pdf_match_char_span(
    textpage: PdfTextPage,
    order: PdfTextOrder,
    mapper: TextMap,
    start: int,
    end: int,
) -> tuple[int, ...] | None:
    source_span = mapper.source_span(start, end)
    if source_span is None or order.chars is None:
        return None
    first, last = source_span
    selected = tuple(
        dict.fromkeys(raw_index for raw_index in order.chars[first:last] if raw_index >= 0)
    )
    if not selected:
        return None
    # Multiple extracted code points may share one PDFium raw index. Compare
    # unique raw characters, not repeated entries from the source map.
    raw_quote = "".join(textpage.get_text_range(index, 1) for index in dict.fromkeys(selected))
    if _normalize(raw_quote) != mapper.normalized[start:end]:
        return None
    return selected


def _pdf_native_matches(pdf: PdfDocument, quotes: list[str]) -> list[list[dict[str, Any]]]:
    """Return all PDFium-native exact matches as raw character intervals.

    Native search works across text-object boundaries where the bespoke
    reading-order paths can be fragmented. Geometry validation is still a
    separate step; a search hit alone never becomes a highlight.
    """
    all_matches: list[list[dict[str, Any]]] = [[] for _ in quotes]
    for page_index in range(len(pdf)):
        textpage = pdf[page_index].get_textpage()
        for finding_index, quote in enumerate(quotes):
            if not quote:
                continue
            searcher = textpage.search(quote)
            try:
                while True:
                    hit = searcher.get_next()
                    if hit is None:
                        break
                    start, count = hit
                    all_matches[finding_index].append(
                        {
                            "page": page_index,
                            "start": start,
                            "count": count,
                            "mapping_failed": False,
                            "search_stage": "native",
                        }
                    )
            finally:
                searcher.close()
    return all_matches


def _pdf_normalized_page_matches(
    textpage: PdfTextPage,
    quotes: list[str],
) -> list[list[dict[str, Any]]]:
    """Find NFKC/whitespace-normalized quotes in raw PDFium character order.

    Unlike reading-order paths, this does not reorder lines. It only bridges
    extraction whitespace inside the page's own character sequence. Source
    spans must map back to whole raw characters; geometry remains a separate
    fail-closed step.
    """
    raw_chars = [textpage.get_text_range(index, 1) for index in range(textpage.count_chars())]
    source_text = "".join(raw_chars)
    source_to_raw = tuple(index for index, char in enumerate(raw_chars) for _ in char)
    if len(source_to_raw) != len(source_text):
        raise FindingsError("PDF raw character mapping is inconsistent")
    mapper = TextMap.build(source_text)
    all_matches: list[list[dict[str, Any]]] = [[] for _ in quotes]
    for finding_index, quote in enumerate(quotes):
        if not quote:
            continue
        for start, end in mapper.find_all(quote):
            source_span = mapper.source_span(start, end)
            if source_span is None:
                all_matches[finding_index].append(
                    {
                        "start": None,
                        "count": None,
                        "mapping_failed": True,
                        "search_stage": "normalized_raw_page",
                    }
                )
                continue
            first, last = source_span
            selected = tuple(
                dict.fromkeys(
                    source_to_raw[offset]
                    for offset in range(first, last)
                    if raw_chars[source_to_raw[offset]] not in ("\r", "\n")
                )
            )
            if not selected:
                continue
            # A normalized hit may omit whitespace between raw characters.
            # Store the inclusive raw range for native-style diagnostics;
            # geometry uses only visible selected characters, while quads may
            # include extraction newlines without drawing them.
            all_matches[finding_index].append(
                {
                    "start": selected[0],
                    "count": selected[-1] - selected[0] + 1,
                    "char_indices": selected,
                    "mapping_failed": False,
                    "search_stage": "normalized_raw_page",
                }
            )
    return all_matches


def _resolve_pdf(base_bytes: bytes, findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    import pypdf
    import pypdfium2

    try:
        pdf = pypdfium2.PdfDocument(base_bytes)
    except pypdfium2.PdfiumError as exc:
        # 报成「校验 findings」会让用户照着错的方向反复改输入。
        raise FindingsError("原件无法解析（PDF 损坏、加密或不是 PDF）") from exc
    try:
        try:
            source_pdf = pypdf.PdfReader(io.BytesIO(base_bytes), strict=False)
        except (ValueError, TypeError, pypdf.errors.PdfReadError):
            source_pdf = None
        page_maps: list[
            tuple[
                PdfTextPage,
                tuple[tuple[PdfTextOrder, TextMap], ...],
                tuple[tuple[float, float, float], ...],
            ]
        ] = []
        has_text = False
        for page_index in range(len(pdf)):
            pdf_page = pdf[page_index]
            textpage = pdf_page.get_textpage()
            font_edges: frozenset[tuple[int, int]] = frozenset()
            if source_pdf is not None and page_index < len(source_pdf.pages):
                try:
                    font_edges = _font_continuation_edges(
                        source_pdf.pages[page_index],
                        pdf_page,
                        textpage,
                    )
                except Exception:
                    # Content-stream evidence is optional. Unexpected parser or
                    # object-shape failures must not disable ordinary PDF search.
                    font_edges = frozenset()
            groups = tuple(
                (order, TextMap.build(order.text))
                for order in _pdf_text_orders(textpage, font_edges)
            )
            source_page = (
                source_pdf.pages[page_index]
                if source_pdf is not None and page_index < len(source_pdf.pages)
                else None
            )
            page_maps.append((textpage, groups, _horizontal_page_lines(source_page)))
            has_text = has_text or textpage.count_chars() > 0

        raw_quotes = [finding["anchor"]["quote"] for finding in findings]
        normalized_quotes = [_normalize(quote) for quote in raw_quotes]
        native_matches = _pdf_native_matches(pdf, raw_quotes)
        normalized_matches: list[list[dict[str, Any]]] = [[] for _ in findings]
        for page_index, (textpage, _, _) in enumerate(page_maps):
            page_hits = _pdf_normalized_page_matches(textpage, normalized_quotes)
            for finding_index, hits in enumerate(page_hits):
                normalized_matches[finding_index].extend(
                    {**hit, "page": page_index} for hit in hits
                )
        items: list[dict[str, Any]] = []
        for finding, quote, native, normalized in zip(
            findings, normalized_quotes, native_matches, normalized_matches, strict=True
        ):
            item: dict[str, Any] = {
                "id": finding["id"],
                "finding": finding,
                "para_id": None,
                "page": None,
                "quad_points": [],
                "status": "no_text_layer" if not has_text else "not_found",
                "hit_count": 0,
                "delivery_status": "pending",
            }
            if not has_text:
                _mark_item_stage(item, search="no_text_layer", anchor="no_text_layer")
                items.append(item)
                continue

            native_candidates: list[dict[str, Any]] = []
            candidates = native or normalized
            for candidate in candidates:
                page_index = candidate["page"]
                textpage, _, horizontal_lines = page_maps[page_index]
                start = candidate["start"]
                count = candidate["count"]
                # PDFium's count is a raw character interval. Empty or
                # inverted ranges are parser inconsistencies, not absences.
                char_indices = candidate.get("char_indices")
                if char_indices is None and not candidate.get("mapping_failed"):
                    char_indices = (
                        tuple(range(start, start + count))
                        if isinstance(start, int) and isinstance(count, int) and count > 0
                        else None
                    )
                # 在同一条 if 上完成「非 None」收窄与几何校验：拆成 continuous
                # 布尔变量后再用三元式，mypy 无法回推 char_indices 一定非 None。
                if char_indices is not None and _native_geometry_is_continuous(
                    textpage,
                    char_indices,
                    _raw_line_indices(textpage),
                    horizontal_lines,
                ):
                    quads = _quad_from_char_indices(textpage, char_indices)
                    continuous = True
                else:
                    quads = []
                    continuous = False
                native_candidates.append(
                    {
                        **candidate,
                        "quad_points": quads,
                        "mapping_failed": not continuous,
                    }
                )

            # The normalized path preserves overlapping occurrences and
            # full-width/whitespace compatibility. Never merge both lists by
            # rectangle: distinct overlapping quotes can have identical boxes.
            legacy_candidates: list[dict[str, Any]] = []
            for page_index, (textpage, groups, _) in enumerate(page_maps):
                for order, mapper in groups:
                    for start, end in mapper.find_all(quote):
                        char_indices = _pdf_match_char_span(
                            textpage,
                            order,
                            mapper,
                            start,
                            end,
                        )
                        quads = (
                            _quad_from_char_indices(textpage, char_indices)
                            if char_indices is not None
                            else []
                        )
                        legacy_candidates.append(
                            {
                                "page": page_index,
                                "quad_points": quads,
                                "mapping_failed": char_indices is None,
                                "search_stage": "reading_order",
                            }
                        )

            # Preserve normalized hits when present. Native hits remain even
            # when geometry validation rejects them: “found text” and “safe to
            # draw a highlight” are different facts.
            matches = legacy_candidates or native_candidates
            item["hit_count"] = len(matches)
            if len(matches) == 1:
                match = matches[0]
                item["search_stage"] = match.get("search_stage", "native")
                item["page"] = match["page"]
                if match.get("mapping_failed") or not match["quad_points"]:
                    status = "geometry_unavailable"
                    item["status"] = status
                    _mark_item_stage(
                        item, search="candidate_found", anchor=status, target="not_ready"
                    )
                else:
                    item["quad_points"] = match["quad_points"]
                    item["para_id"] = str(match["page"])
                    item["status"] = "located"
                    _mark_item_stage(
                        item, search="candidate_found", anchor="resolved", target="ready"
                    )
            elif matches:
                item["status"] = "ambiguous"
                _mark_item_stage(item, search="ambiguous", anchor="ambiguous")
            else:
                _mark_item_stage(item, search="not_found", anchor="not_found")
            items.append(item)
        return items
    finally:
        pdf.close()


def _resolve_text(base_bytes: bytes, findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """粘贴文本：只核对 anchor.quote 是否真实且唯一，绝不伪造落痕。

    文本没有可打修订或批注的原件副本，因此唯一命中一律记为
    ``unsupported`` 并计入 skipped；未命中 / 多处命中保留定位语义，
    让审阅报告能逐条披露引用是否成立。
    """
    try:
        text = base_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise FindingsError(f"文本原件不是 UTF-8: {exc}") from exc
    mapper = TextMap.build(text)
    normalized = mapper.normalized
    items: list[dict[str, Any]] = []
    for finding in findings:
        hit_count = 0
        if not normalized:
            status = "no_text_layer"
        else:
            quote = _normalize(finding["anchor"]["quote"])
            hit_count = len(mapper.find_all(quote))
            if hit_count == 0:
                status = "not_found"
            elif hit_count > 1:
                status = "ambiguous"
            else:
                status = "unsupported"
        item = {
            "id": finding["id"],
            "finding": finding,
            "para_id": None,
            "status": status,
            "hit_count": hit_count,
        }
        search = "candidate_found" if status == "unsupported" else status
        _mark_item_stage(
            item,
            search=search,
            anchor="resolved" if search == "candidate_found" else status,
            target="not_applicable" if status == "unsupported" else None,
        )
        items.append(item)
    return items


def _require_format(fmt: str) -> _Format:
    """格式查表的唯一入口；未知格式一律拒绝，不做静默兜底。"""
    handler = _FORMATS.get(fmt)
    if handler is None:
        raise FindingsError(f"不支持的原件格式: {fmt}")
    return handler


def build_docx_operations(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """一条有效 finding 对应一个精确修订，同段按原文位置倒序执行。

    每个 search 只是 actual edit span，不包含 anchor quote 的上下文。
    桥没有 occurrence/offset 参数，因此 search 必须在段内唯一；重叠编辑
    无法独立提交，相关条目标 ambiguous，不影响无关 finding。
    """
    candidates: list[tuple[int, int, dict[str, Any]]] = []
    for item in items:
        if item["status"] != "located":
            continue
        action = item["finding"]["action"]
        if action == "comment":
            item["status"] = "unsupported"
            item["target_status"] = "unsupported"
            continue
        span = item.get("edit_span")
        if span is None:
            item["status"] = "invalid_original_text"
            item["target_status"] = "invalid_original_text"
            continue
        candidates.append((*span, item))
    candidates.sort(
        key=lambda entry: (str(entry[2]["para_id"]), entry[0], entry[1], entry[2]["id"])
    )

    conflicted: set[str] = set()
    for index, (start, end, item) in enumerate(candidates):
        para_id = item["para_id"]
        for other_start, other_end, other in candidates[index + 1 :]:
            if other["para_id"] != para_id:
                continue
            if other_start >= end:
                break
            if start < other_end:
                conflicted.update((item["id"], other["id"]))

    planned: list[tuple[str, int, int, dict[str, Any]]] = []
    for start, end, item in candidates:
        finding = item["finding"]
        if item["id"] in conflicted:
            item["status"] = "ambiguous"
            item["target_status"] = "ambiguous"
            continue
        text = item["paragraph_text"]
        search = text[start:end]
        if len(TextMap.build(text).find_all(_normalize(search))) != 1:
            item["status"] = "ambiguous"
            item["target_status"] = "ambiguous"
            continue
        if finding["action"] == "insert":
            operation = {
                "op": "insert_before",
                "ref": item["para_id"],
                "search": search,
                "insertText": finding["recommended_text"],
                "findingId": item["id"],
            }
        else:
            replace_with = "" if finding["action"] == "delete" else finding["recommended_text"]
            operation = {
                "op": "suggest_change",
                "ref": item["para_id"],
                "search": search,
                "replaceWith": replace_with,
                "findingId": item["id"],
            }
        planned.append((str(item["para_id"]), start, end, operation))

    planned.sort(key=lambda entry: (entry[0], -entry[1], -entry[2]))
    return [operation for _, _, _, operation in planned]


def build_docx_deliverable(
    base_bytes: bytes, operations: list[dict[str, Any]], author: str
) -> bytes | None:
    """在原件副本上生成 Word 原生修订；无可执行 operation 时不调用桥。"""
    if not operations:
        return None
    return build_docx_review_artifact(base_bytes, operations, author=author).review_docx_bytes


def _build_docx_isolated(
    base_bytes: bytes, items: list[dict[str, Any]], author: str
) -> bytes | None:
    """在同一文档上逐条应用，并按本次成功 finding 判定是否产生交付物。"""
    operations = build_docx_operations(items)
    if not operations:
        return None
    by_id = {item["id"]: item for item in items}
    try:
        result = build_docx_review_artifact(
            base_bytes, operations, author=author, collect_failures=True
        )
    except ReviewError as exc:
        for operation in operations:
            target = by_id[operation["findingId"]]
            target["status"] = "bridge_failed"
            target["error"] = str(exc)
        return None
    for failure in result.operation_failures:
        target = by_id[failure["findingId"]]
        target["status"] = "bridge_failed"
        target["error"] = failure["error"]
    applied_ids = set(result.applied_finding_ids)
    for operation in operations:
        finding_id = operation["findingId"]
        if finding_id not in applied_ids and by_id[finding_id]["status"] == "located":
            by_id[finding_id]["status"] = "bridge_failed"
            by_id[finding_id]["error"] = "桥未确认该 operation 产生修订"
    return result.review_docx_bytes if applied_ids else None


def _annotation_rect(quad: list[float]) -> tuple[float, float, float, float]:
    xs, ys = quad[0::2], quad[1::2]
    return (min(xs) - 1, min(ys) - 1, max(xs) + 1, max(ys) + 1)


def _suggestion_text(finding: dict[str, Any]) -> str:
    """不带「建议：」前缀的建议内容，供 PDF 卡片与审阅报告共用。"""
    action = finding["action"]
    if action == "delete":
        return "删除指定原文"
    if action == "insert":
        return f"在指定原文前增加「{finding['recommended_text']}」"
    if action == "replace":
        return str(finding["recommended_text"])
    return str(finding["comment"])


def _annotation_note(finding: dict[str, Any], presentation: dict[str, Any]) -> str:
    """一条意见的附注正文；业务标签与上下文来自当前 profile。"""
    annotation = presentation["annotation"]
    badge = annotation["labels"].get(finding.get(annotation["badge_field"]), "")
    context = " · ".join(
        str(finding[field]) for field in annotation["context_fields"] if finding.get(field)
    )
    heading = " · ".join(part for part in (context, finding["id"]) if part)
    return (
        f"【{badge}】{heading}\n"
        f"问题：{finding['issue']}\n"
        f"建议：{_suggestion_text(finding)}\n"
        f"{annotation['footer']}"
    )


def _page_box(page: PageObject) -> tuple[float, float, float, float]:
    """可见区域。取 CropBox：打印与多数阅读器按它裁剪。

    pypdf 在无 /CropBox 时自动回落 MediaBox，故此处无需分支。
    """
    box = page.cropbox
    return (float(box.left), float(box.bottom), float(box.right), float(box.top))


def _corner_icon_rect(
    box: tuple[float, float, float, float],
    *,
    rotation: int = 0,
    size: float = 20.0,
    margin: float = 36.0,
) -> tuple[float, float, float, float]:
    """视觉右上角的图标框。

    /Rotate 生效后，default user space 的「右上角」不再是视觉右上角，
    因此按 rotation 换角：0→右上、90→左上、180→左下、270→右下。
    """
    left, bottom, right, top = box
    horizontal_right = rotation % 360 in (0, 270)
    vertical_top = rotation % 360 in (0, 90)
    x = right - margin - size if horizontal_right else left + margin
    y = top - margin - size if vertical_top else bottom + margin
    return (x, y, x + size, y + size)


def _popup_rect(
    highlight: tuple[float, float, float, float],
    box: tuple[float, float, float, float],
    *,
    width: float = 220.0,
    min_height: float = 110.0,
    gap: float = 4.0,
    margin: float = 12.0,
) -> tuple[float, float, float, float]:
    """弹窗紧贴高亮，避免阅读器把卡片丢到页边后拉一条长引线。

    高亮锚点可能本身就落在 CropBox 之外（被裁剪的隐藏文字），仅靠「翻到
    左侧」救不回来；因此宽度先按页宽收缩，最后必须把矩形夹回页内。
    """
    left, bottom, right, top = box
    page_width = max(right - left - 2 * margin, 1.0)
    page_height = max(top - bottom - 2 * margin, 1.0)
    width = min(width, page_width)
    height = min(max(min_height, highlight[3] - highlight[1]), page_height)

    x0 = highlight[2] + gap
    if x0 + width > right - margin:
        x0 = highlight[0] - gap - width
    x0 = min(max(x0, left + margin), right - margin - width)

    y0 = max(bottom + margin, min(highlight[3], top - margin) - height)
    y0 = min(max(y0, bottom + margin), top - margin - height)
    return (x0, y0, x0 + width, y0 + height)


def build_pdf_deliverable(
    base_bytes: bytes,
    items: list[dict[str, Any]],
    author: str = "",
    *,
    presentation: dict[str, Any],
) -> bytes | None:
    """在原件副本上生成高亮批注；无可落痕项时返回 None。

    一条意见 = 一个 /Highlight（/Contents 直接挂其上）+ 一个配对 /Popup。
    /Popup 是给阅读器的显式锚点声明：卡片位置由我们指定，而非由阅读器
    自行推断——这是「引线不再乱穿正文」的关键。
    """
    from pypdf import PdfReader, PdfWriter
    from pypdf.annotations import Highlight, Popup, Text
    from pypdf.generic import (
        ArrayObject,
        FloatObject,
        NameObject,
        NumberObject,
        TextStringObject,
    )

    def drawable(item: dict[str, Any]) -> bool:
        return item["status"] == "located" and bool(item.get("quad_points"))

    located = [item for item in items if drawable(item)]
    if not located:
        return None

    reader = PdfReader(io.BytesIO(base_bytes))
    writer = PdfWriter()
    # 文档级克隆。逐页 add_page 只搬页树，会丢掉 /Outlines(书签)、
    # /AcroForm(表单与电子签章域)、/Metadata(XMP)、/Lang、/StructTreeRoot
    # ——否则带既有数字签名的文档可能在交付后无法验签。
    writer.clone_document_from_reader(reader)

    # 页内顺序与正文一致：阅读器按写入顺序排列同页卡片。
    located.sort(
        key=lambda item: (
            item["page"],
            -max(item["quad_points"][1::2]),
            min(item["quad_points"][0::2]),
        )
    )

    for item in located:
        finding = item["finding"]
        rect = _annotation_rect(item["quad_points"])
        note = _annotation_note(finding, presentation)
        badge_value = finding[presentation["annotation"]["badge_field"]]
        annot = Highlight(
            rect=rect,
            quad_points=ArrayObject([FloatObject(value) for value in item["quad_points"]]),
            highlight_color=presentation["annotation"]["colors"][badge_value],
            printing=True,
        )
        # 必须 FloatObject：NumberObject 会把 0.4 截断成 0，高亮整片消失。
        annot[NameObject("/CA")] = FloatObject(_HIGHLIGHT_OPACITY)
        annot[NameObject("/Contents")] = TextStringObject(note)
        # pypdf 的 markup 注释不写 /Type；ISO 32000-1 表 164 把 /Annot 标为必需。
        annot[NameObject("/Type")] = NameObject("/Annot")
        subject = note.splitlines()[0]
        annot[NameObject("/Subj")] = TextStringObject(subject)
        # /NM 是审计对账键：apply_report 的 items[].id 靠它与 PDF 注释对应。
        annot[NameObject("/NM")] = TextStringObject(str(finding["id"]))
        if author:
            annot[NameObject("/T")] = TextStringObject(author)
        reference = writer.add_annotation(page_number=item["page"], annotation=annot)

        # 配对弹窗：add_annotation 后 pypdf 自动在 /Highlight 上回写 /Popup，
        # 并让 /Popup 的 /Parent 指回来，无需手写双向引用。
        popup = Popup(
            rect=_popup_rect(rect, _page_box(writer.pages[item["page"]])),
            parent=reference,
            open=False,
        )
        popup[NameObject("/Contents")] = TextStringObject(note)
        popup[NameObject("/F")] = NumberObject(4)
        writer.add_annotation(page_number=item["page"], annotation=popup)

    skipped = [
        f"{item['id']}："
        + (
            "已定位但无可用几何，未生成高亮"
            if item["status"] == "located" and not item.get("quad_points")
            else _STATUS_LABELS.get(item["status"], item["status"])
        )
        for item in items
        if not drawable(item)
    ]
    if skipped:
        page = writer.pages[0]
        summary = Text(
            rect=_corner_icon_rect(_page_box(page), rotation=int(page.rotation or 0)),
            text=f"未能精确定位的意见（详见《{presentation['report']['title']}》）：\n"
            + "\n".join(skipped),
            open=False,
            flags=4,
        )
        # 打印位必须落在标准键 /F 上：pypdf 的 Text 会把 flags 写成非标准
        # /Flags，阅读器不认；同时补 /Type，否则注释字典不符合 ISO 32000-1。
        summary[NameObject("/F")] = NumberObject(4)
        summary[NameObject("/Type")] = NameObject("/Annot")
        summary[NameObject("/NM")] = TextStringObject("__skipped_summary__")
        summary[NameObject("/Subj")] = TextStringObject("未能定位的意见")
        if author:
            summary[NameObject("/T")] = TextStringObject(author)
        writer.add_annotation(page_number=0, annotation=summary)

    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def _pdf_confirmed_annotation_ids(data: bytes) -> set[str] | None:
    """Confirm named highlights have note content without reading that content.

    ``None`` means the generated artifact could not be read back; an empty set
    is a valid result meaning no complete named annotations were present.
    """
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    try:
        reader = PdfReader(io.BytesIO(data), strict=False)
        written: set[str] = set()
        for page in reader.pages:
            for reference in page.get("/Annots", []):
                annot = reference.get_object()
                if annot.get("/Subtype") != "/Highlight":
                    continue
                name = annot.get("/NM")
                if name is not None and bool(annot.get("/Contents")):
                    written.add(str(name))
        return written
    except (PdfReadError, OSError, ValueError):
        return None


def _resolve_docx_items(base_bytes: bytes, findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    document = _read_paragraphs(base_bytes)
    return [_resolve_docx(finding, document) for finding in findings]


def _build_docx(base_bytes: bytes, items: list[dict[str, Any]], author: str) -> bytes | None:
    return _build_docx_isolated(base_bytes, items, author)


def _no_deliverable(base_bytes: bytes, items: list[dict[str, Any]], author: str) -> bytes | None:
    """粘贴文本没有原件副本，永远不产出「修订版 / 批注版」。"""
    return None


@dataclass(frozen=True)
class _Format:
    resolve: Callable[[bytes, list[dict[str, Any]]], list[dict[str, Any]]]
    build: Callable[..., bytes | None]
    suffix: str
    delivery_note: str
    artifact_kind: str


_FORMATS: dict[str, _Format] = {
    "docx": _Format(
        _resolve_docx_items,
        _build_docx,
        "_审阅修订版.docx",
        "原件为 Word：可落痕产物是原生审阅修订版，可接受/拒绝。"
        "修订桥不生成 Word 批注，批注类意见见审阅报告。",
        "revision",
    ),
    "pdf": _Format(
        _resolve_pdf,
        build_pdf_deliverable,
        "_审阅批注版.pdf",
        "原件为 PDF：支持高亮与批注卡片版，不具备 Word 式正文修订语义，无法接受/拒绝修订。",
        "highlight",
    ),
    "md": _Format(
        _resolve_text,
        _no_deliverable,
        "",
        "输入为粘贴文本：没有原件副本，不生成修订版或批注版，仅提供审阅报告。",
        "none",
    ),
    "txt": _Format(
        _resolve_text,
        _no_deliverable,
        "",
        "输入为粘贴文本：没有原件副本，不生成修订版或批注版，仅提供审阅报告。",
        "none",
    ),
}


def _delivery_failure_note(report: dict[str, Any]) -> list[str]:
    failed = [item for item in report["items"] if item["status"] == "bridge_failed"]
    if not failed:
        return []
    noun = "高亮/批注" if report["format"] == "pdf" else "修订"
    if report["artifact_kind"] == "none":
        return [
            "",
            f"**本次{noun}全部失败，未生成落痕产物；"
            "请勿把本审阅报告当作已完成修改的文件。**",
        ]
    return ["", f"**{len(failed)} 项落痕失败；产物只包含已确认成功的{noun}，失败项未写入。**"]


def _stage_failure_detail(stages: dict[str, Any]) -> str:
    labels = (
        ("search", "原文搜索失败"),
        ("target", "定位或目标不可安全写入"),
        ("render", "写入或回读失败"),
    )
    return "，".join(f"{label} {stages.get(key, 0)} 项" for key, label in labels if stages.get(key))


def delivery_notice(report: dict[str, Any]) -> str:
    """Single user-facing explanation of capability and actual deliverables."""
    fmt = report["format"]
    total = report["total"]
    skipped = report["skipped"]
    capability = _require_format(fmt).delivery_note
    if fmt in {"md", "txt"}:
        return capability

    artifact_kind = report["artifact_kind"]
    stages = report["skipped_by_stage"]
    if fmt == "pdf":
        if artifact_kind == "highlight":
            highlighted = report["highlighted"]
            detail = _stage_failure_detail(stages)
            suffix = f"；{detail}" if detail else ""
            return (
                capability + f" 本次已写入 {highlighted} 项高亮/批注，{skipped} 项未交付{suffix}。"
            )
        if stages.get("render"):
            return (
                capability
                + " 本次批注写入失败，未生成批注版；"
                "请勿将审阅报告当作已写入的 PDF 批注。"
            )
        if stages.get("search") == total and any(
            item.get("search_status") == "no_text_layer" for item in report["items"]
        ):
            return (
                capability + " 当前 PDF 没有可用文本层，无法自动定位；需要可搜索 PDF 或另行 OCR。"
            )
        return (
            capability + f" 本次没有生成批注版：{total} 项均未通过原文定位、"
            "路径唯一性或目标解析。具体原因见跳过清单；这不表示 PDF 不能添加备注。"
        )

    if artifact_kind == "revision":
        applied = report["revisions_applied"]
        detail = _stage_failure_detail(stages)
        suffix = f"；{detail}" if detail else ""
        return capability + f" 本次确认写入 {applied} 项修订，{skipped} 项未交付{suffix}。"
    if stages.get("render"):
        return capability + " 本次修订写入失败，未生成修订版。"
    if report["items"] and all(item.get("status") == "unsupported" for item in report["items"]):
        return capability + " comment 类意见不进入 Word 原生修订，已统一列入审阅报告。"
    return capability + " 本次没有生成修订版：没有 finding 通过原文定位与修订目标解析。"


def delivery_count_summary(report: dict[str, Any]) -> str:
    if report["format"] == "pdf":
        highlighted = report["highlighted"]
        return f"已写入高亮/批注 {highlighted} 项"
    if report["format"] == "docx":
        return f"已确认写入修订 {report['revisions_applied']} 项"
    return f"行内修订 {report['applied_inline']} 项，批注 {report['applied_comment']} 项"


def render_opinion(
    findings: list[dict[str, Any]],
    report: dict[str, Any],
    *,
    presentation: dict[str, Any],
) -> str:
    """通用报告结构；业务字段标签、来源说明与免责声明由 profile 提供。"""
    profile = presentation["report"]
    lines = [
        f"# {profile['title']}",
        "",
        "## 结论",
        "",
        delivery_notice(report),
        "",
        f"共审查 {report['total']} 项；{delivery_count_summary(report)}，"
        f"跳过 {report['skipped']} 项。",
        *_delivery_failure_note(report),
        "",
        "## 逐条意见",
    ]
    for finding in findings:
        badge_value = finding.get(presentation["annotation"]["badge_field"], "")
        badge = presentation["annotation"]["labels"].get(badge_value, badge_value)
        lines.extend(["", f"### {finding['id']}（{badge}）"])
        for field in profile["fields"]:
            lines.append(f"- {field['label']}：{finding.get(field['key'], '')}")
        lines.extend(
            [
                f"- 问题：{finding['issue']}",
                f"- 建议：{_suggestion_text(finding)}",
                f"- 动作：{finding['action']}",
                f"- 核验：{'已核验' if finding['verified'] else finding['verification_note']}",
            ]
        )
    lines.extend(
        [
            "",
            "## 来源",
            f"- 原件 SHA-256：`{report['source']['sha256']}`",
        ]
    )
    if "artifact_sha256" in report:
        lines.append(f"- 产物 SHA-256：`{report['artifact_sha256']}`")
    lines.extend(
        [
            f"- {profile['source_note']}",
            "",
            "## 落痕摘要",
            f"- {delivery_count_summary(report)}",
        ]
    )
    if report["format"] != "pdf":
        lines.append(f"- 原生批注动作（不计入 Word 修订）：{report['applied_comment']}")
    lines.extend(["", "## 跳过清单"])
    skipped_items = [item for item in report["items"] if item["status"] != "located"]
    for item in skipped_items:
        label = _STATUS_LABELS.get(item["status"], item["status"])
        error = f"；原因：{item['error']}" if item.get("error") else ""
        lines.append(f"- {item['id']}：{label}{error}")
    if not skipped_items:
        lines.append("- 无")
    lines.extend(["", "## 免责声明", profile["disclaimer"], ""])
    return "\n".join(lines)


def write_apply_report(report_path: str | Path, report: dict[str, Any]) -> None:
    path = Path(report_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _report_item(item: dict[str, Any]) -> dict[str, Any]:
    """审计只持久化报告消费者需要的定位与错误，不复制 finding 全文。"""
    return {
        "id": item["id"],
        "status": item["status"],
        "error": item.get("error", ""),
        "hit_count": item.get("hit_count", 0),
        "para_id": item.get("para_id"),
        "page": item.get("page"),
        "quote_span": list(item["quote_span"]) if item.get("quote_span") else None,
        "edit_span": list(item["edit_span"]) if item.get("edit_span") else None,
        "search_status": item.get("search_status"),
        "anchor_status": item.get("anchor_status"),
        "target_status": item.get("target_status"),
        "delivery_status": item.get("delivery_status"),
        "search_stage": item.get("search_stage"),
    }


def review_artifact_names(source_stem: str) -> tuple[str, ...]:
    """当前格式分派可能生成的落痕文件名；供失败清理精确匹配。"""
    return tuple(
        f"{source_stem}{handler.suffix}"
        for handler in _FORMATS.values()
        if handler.suffix
    )


def deliver(request: DeliveryRequest) -> dict[str, Any]:
    payload = request.findings
    findings = payload["findings"]
    source_path = Path(request.source)
    source = source_path.read_bytes()
    before_sha = hashlib.sha256(source).hexdigest()
    fmt = source_path.suffix.lower().lstrip(".")
    handler = _require_format(fmt)
    source_identity = {
        "ref": request.source_ref,
        "path": request.source_path,
        "name": source_path.name,
        "sha256": before_sha,
    }
    # source 身份只接受服务端解析结果，丢弃模型/旧生产者塞入的重复或陈旧字段。
    payload["source"] = source_identity

    items = handler.resolve(source, findings)
    try:
        if fmt == "pdf":
            deliverable = handler.build(
                source,
                items,
                request.author,
                presentation=request.presentation,
            )
        else:
            deliverable = handler.build(source, items, request.author)
    except ReviewError as exc:
        for item in items:
            if item["status"] == "located":
                item["status"] = "bridge_failed"
                item["error"] = str(exc)
        deliverable = None
    if deliverable is None:
        # A resolver can report a valid target while the renderer decides that
        # none of them is drawable. Do not count those items as delivered.
        for item in items:
            if item["status"] == "located":
                item["status"] = "bridge_failed"
                item["error"] = "未生成可写入的批注" if fmt == "pdf" else "未生成可写入的修订"

    if deliverable is not None and fmt == "pdf":
        written_ids = _pdf_confirmed_annotation_ids(deliverable)
        for item in items:
            if item["status"] != "located":
                continue
            if written_ids is None:
                item["status"] = "bridge_failed"
                item["error"] = "批注版生成后无法回读校验"
            elif item["id"] not in written_ids:
                item["status"] = "bridge_failed"
                item["error"] = "批注版回读未发现对应高亮"

    render_attempted = deliverable is not None or any(
        item["status"] == "bridge_failed" for item in items
    )
    for item in items:
        item["delivery_status"] = "applied" if item["status"] == "located" else "skipped"
    applied_inline = sum(
        item["delivery_status"] == "applied" and item["finding"]["action"] in _EDIT_ACTIONS
        for item in items
    )
    applied_comment = sum(
        item["delivery_status"] == "applied" and item["finding"]["action"] == "comment"
        for item in items
    )
    skipped = sum(item["delivery_status"] != "applied" for item in items)
    if len(items) != applied_inline + applied_comment + skipped:
        raise FindingsError("落痕统计不守恒")
    if fmt == "pdf" and deliverable is not None and applied_inline + applied_comment == 0:
        deliverable = None
    report: dict[str, Any] = {
        "schema_version": "document-review-v1",
        "engine": payload.get("engine"),
        "source": source_identity,
        "format": fmt,
        "format_capability": {
            "docx": "word_revision",
            "pdf": "pdf_highlight",
            "md": "opinion_only",
            "txt": "opinion_only",
        }[fmt],
        "artifact_kind": handler.artifact_kind if deliverable is not None else "none",
        "render_attempted": render_attempted,
        "render_succeeded": deliverable is not None,
        "resolved_count": sum(item.get("target_status") == "ready" for item in items),
        "highlighted": applied_inline + applied_comment if fmt == "pdf" else 0,
        "revisions_applied": applied_inline if fmt == "docx" else 0,
        "skipped_by_stage": {
            "search": sum(
                item.get("search_status") in {"not_found", "no_text_layer", "ambiguous"}
                and item["status"] != "located"
                for item in items
            ),
            "target": sum(
                item.get("search_status") == "candidate_found"
                and item["status"] not in {"located", "bridge_failed"}
                for item in items
                if item.get("target_status") != "unsupported"
            ),
            "render": sum(item["status"] == "bridge_failed" for item in items),
        },
        "total": len(items),
        "applied_inline": applied_inline,
        "applied_comment": applied_comment,
        "skipped": skipped,
        "items": [_report_item(item) for item in items],
    }
    report["delivery_notice"] = delivery_notice(report)

    outbox = Path(request.outbox)
    outbox.mkdir(parents=True, exist_ok=True)
    stem = source_path.stem
    if deliverable is not None:
        artifact_name = stem + handler.suffix
        (outbox / artifact_name).write_bytes(deliverable)
        report["artifact_name"] = artifact_name
        report["artifact_sha256"] = hashlib.sha256(deliverable).hexdigest()
    report_path = outbox / (stem + request.report_suffix)
    report_path.write_text(
        render_opinion(findings, report, presentation=request.presentation),
        encoding="utf-8",
    )
    report["report_sha256"] = hashlib.sha256(report_path.read_bytes()).hexdigest()
    write_apply_report(request.report, report)
    # findings 是实际归档输入；服务端派生的 original_text/source SHA 也必须落盘。
    Path(request.report).parent.joinpath("findings.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    if hashlib.sha256(source_path.read_bytes()).hexdigest() != before_sha:
        raise FindingsError("原件在审阅过程中发生变化")
    return report
