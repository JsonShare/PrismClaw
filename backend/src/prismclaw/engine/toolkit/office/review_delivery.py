"""合同审查最终交付物：结构化 findings → 原件副本上的可落痕产物。

判断与执行分离：本模块只做确定性的锚点解析与产物生成。LLM 只提供
``findings.json``，不产出成品文件、不手写 OOXML；原件全程只读。

输入形式由原件后缀唯一决定，不依赖 findings 里的声明：

  docx    → Word 原生审阅修订版（w:ins / w:del）
  pdf     → 高亮 + 批注卡片版（非原生修订）
  md / txt → 粘贴文本物化件，没有原件副本，只产出审查意见书

一次审查 = 一个 audit job。调用方用 ``DeliveryRequest`` 显式给出原件、
findings、outbox 与 report 路径；audit_id 由提交工具生成，本模块不生成、
不猜测、不解析时间戳。本模块只被进程内调用，不提供 CLI 入口。
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from prismclaw.engine.toolkit.office.docx_review_native import (
    build_docx_review_artifact,
    read_docx_agent_text,
)

if TYPE_CHECKING:
    # 仅用于类型标注：pypdf 在函数内延迟导入，模块级导入会拖慢启动。
    from pypdf import PageObject

_SEVERITIES = frozenset({"high", "medium", "low"})
_PARA_RE = re.compile(r"^\[([^\]]+)\]\s?(.*)$")
_HIGHLIGHT_COLORS = {"high": "ff0000", "medium": "ff9f1c", "low": "ffd92f"}
_SEVERITY_LABELS = {"high": "高风险", "medium": "中风险", "low": "低风险"}
# 半透明：实色块在中文合同里会被读作「删除／否决」，且吃掉客户手写空间。
_HIGHLIGHT_OPACITY = 0.4
_TOP_FIELDS = {"schema_version", "source", "review", "findings", "summary"}
_FINDING_FIELDS = {
    "id",
    "severity",
    "clause",
    "anchor",
    "issue",
    "basis",
    "action",
    "recommended_text",
    "comment",
    "verified",
    "verification_note",
}
_TEXT_FIELDS = (
    "id",
    "severity",
    "clause",
    "issue",
    "basis",
    "action",
    "original_text",
    "recommended_text",
    "comment",
    "verification_note",
)

# 每种 action 的字段语义契约，是「编辑字段该怎么填」的单一真源。
# required_nonempty：必须提供且有实际内容；must_be_empty：必须留空。
# 契约来源：SKILL.md 输出契约 A「每条 finding 必须包含」与设计文档 §2 字段表。
_ACTION_RULES: dict[str, dict[str, tuple[str, ...]]] = {
    "replace": {"required_nonempty": ("recommended_text",), "must_be_empty": ()},
    "insert": {"required_nonempty": ("original_text", "recommended_text"), "must_be_empty": ()},
    "delete": {"required_nonempty": (), "must_be_empty": ("recommended_text",)},
    "comment": {
        "required_nonempty": ("comment",),
        "must_be_empty": ("original_text", "recommended_text"),
    },
}
# 编辑类动作 = 需要 original_text 的动作；replace/delete 可由 anchor.quote 派生。
_EDIT_ACTIONS = frozenset({"replace", "insert", "delete"})
_STATUS_LABELS = {
    "not_found": "原文片段未在原件中命中",
    "invalid_original_text": "original_text 不是 anchor.quote 的子串，已跳过该条编辑",
    "ambiguous": "原文片段在原件中多处命中，无法唯一定位",
    "no_text_layer": "原件无可提取文本层（扫描件）",
    "unsupported": "该动作在此输入形式下不产生落痕；具体建议见意见书",
}
_DELIVERY_NOTES = {
    "docx": (
        "原件为 Word：可落痕产物是原生审阅修订版，可接受/拒绝。"
        "修订桥不生成 Word 批注，批注类意见见意见书。"
    ),
    "pdf": "原件为 PDF：可落痕产物是高亮与批注卡片版，不具备原生修订语义，无法接受/拒绝。",
    "md": "输入为粘贴文本：没有原件副本，不生成修订版或批注版，仅提供审查意见书。",
    "txt": "输入为粘贴文本：没有原件副本，不生成修订版或批注版，仅提供审查意见书。",
}
# 产物形态：PDF 无原生修订语义，落的是高亮；docx 是原生修订；粘贴文本无产物。
_ARTIFACT_KINDS = {"pdf": "highlight", "docx": "revision", "md": "none", "txt": "none"}


class FindingsError(ValueError):
    """findings 契约不满足，或原件无法用于落痕。"""


@dataclass(frozen=True)
class DeliveryRequest:
    """一次审查交付的显式入参；路径由提交工具按 audit job 组装。"""

    source: Path
    findings: dict[str, Any]
    outbox: Path
    report: Path
    author: str = "PrismClaw 合同审查"


def _normalize_with_map(text: str) -> tuple[str, list[int]]:
    """NFKC + 去空白，并记录每个规范化字符对应的原文字符下标。"""
    chars: list[str] = []
    positions: list[int] = []
    for raw_index, ch in enumerate(text):
        for normalized_ch in unicodedata.normalize("NFKC", ch):
            if normalized_ch.isspace():
                continue
            chars.append(normalized_ch)
            positions.append(raw_index)
    return "".join(chars), positions


def _normalize(text: str) -> str:
    return _normalize_with_map(text)[0]


def validate_findings(payload: object) -> dict[str, Any]:
    """校验结构化 findings；``anchor`` 必须是含 ``quote`` 的对象。"""
    if not isinstance(payload, dict):
        raise FindingsError("findings 顶层必须是对象")
    missing = _TOP_FIELDS - payload.keys()
    if missing:
        raise FindingsError(f"findings 缺少顶层字段: {', '.join(sorted(missing))}")
    if not isinstance(payload["findings"], list):
        raise FindingsError("findings 必须是数组")

    seen: set[str] = set()
    for index, finding in enumerate(payload["findings"]):
        label = f"findings[{index}]"
        if not isinstance(finding, dict):
            raise FindingsError(f"{label} 必须是对象")
        finding.setdefault("original_text", "")
        missing = _FINDING_FIELDS - finding.keys()
        if missing:
            raise FindingsError(f"{label} 缺少字段: {', '.join(sorted(missing))}")
        for field in _TEXT_FIELDS:
            if field == "original_text" and finding[field] is None:
                finding[field] = ""
            if not isinstance(finding[field], str):
                raise FindingsError(f"{label}.{field} 必须是字符串")
        if not finding["id"] or finding["id"] in seen:
            raise FindingsError(f"{label}.id 为空或重复: {finding['id']!r}")
        seen.add(finding["id"])
        if finding["severity"] not in _SEVERITIES:
            raise FindingsError(f"{label}.severity 必须是 high|medium|low")
        action = finding["action"]
        rules = _ACTION_RULES.get(action)
        if rules is None:
            raise FindingsError(f"{label}.action 必须是 replace|delete|insert|comment")
        if not isinstance(finding["verified"], bool):
            raise FindingsError(f"{label}.verified 必须是布尔值")
        if not finding["verified"] and not finding["verification_note"]:
            raise FindingsError(f"{label} 未核验时必须提供 verification_note")

        anchor = finding["anchor"]
        if not isinstance(anchor, dict) or not isinstance(anchor.get("quote"), str):
            raise FindingsError(f"{label}.anchor 必须是含字符串 quote 的对象")
        if not anchor["quote"].strip():
            raise FindingsError(f"{label}.anchor.quote 不能为空")

        # 按 action 语义校验编辑字段：必填项不可为空，留空项不可有值。
        for field in rules["required_nonempty"]:
            if not finding[field].strip():
                raise FindingsError(f"{label}.{action} 动作必须提供非空的 {field}")
        for field in rules["must_be_empty"]:
            if finding[field].strip():
                raise FindingsError(f"{label}.{action} 动作的 {field} 必须留空")

        if action in {"replace", "delete"} and not finding["original_text"].strip():
            # 模型只需提供唯一锚点；默认编辑范围就是整个 quote，避免复制时
            # 多字、少字或改空白导致整批 findings 被拒。
            finding["original_text"] = anchor["quote"]
        # original_text 与 quote 不一致不再在写 job 前拒绝整批；由格式解析器
        # 把该条标为 invalid_original_text，其他合法意见仍能生成交付物。
    return payload


def _read_paragraphs(base_bytes: bytes) -> list[dict[str, str]]:
    """一次读取原件，得到修订桥的官方 paraId → 段落文本映射。"""
    paragraphs: list[dict[str, str]] = []
    for line in read_docx_agent_text(base_bytes).text.splitlines():
        match = _PARA_RE.match(line)
        if match:
            paragraphs.append({"id": match.group(1).strip(), "text": match.group(2)})
    return paragraphs


def _invalid_original_text(finding: dict[str, Any]) -> bool:
    if (
        finding["action"] not in _EDIT_ACTIONS
        or not finding["original_text"]
        or not finding["anchor"]["quote"]
    ):
        return False
    return _normalize(finding["original_text"]) not in _normalize(finding["anchor"]["quote"])


def _resolve_docx(finding: dict[str, Any], paragraphs: list[dict[str, str]]) -> dict[str, Any]:
    """按 anchor.quote 在段落文本中的唯一命中定位。

    ``clause`` 是给人看的条款号，不是修订桥的 paraId；定位唯一真源是
    ``anchor.quote``，在多个段落命中即判歧义，绝不猜测位置。
    """
    quote = _normalize(finding["anchor"]["quote"])
    matches = [para for para in paragraphs if _normalize(para["text"]).count(quote) == 1]
    invalid_edit = bool(matches) and _invalid_original_text(finding)
    item: dict[str, Any] = {
        "id": finding["id"],
        "finding": finding,
        "para_id": None,
        "paragraph_text": None,
        "status": "no_text_layer" if not paragraphs else "not_found",
    }
    if len(matches) > 1:
        item["status"] = "ambiguous"
    elif len(matches) == 1:
        item["para_id"] = matches[0]["id"]
        item["paragraph_text"] = matches[0]["text"]
        paragraph = matches[0]["text"]
        normalized_para, char_map = _normalize_with_map(paragraph)
        quote_start = normalized_para.find(quote)
        item["quote_span"] = (
            char_map[quote_start],
            char_map[quote_start + len(quote) - 1] + 1,
        )
        if invalid_edit:
            item["status"] = "invalid_original_text"
        else:
            item["status"] = "located"
    return item


def _quad_from_hit(textpage: object, index: int, count: int) -> list[float]:
    """把命中区间的字符按行合成 QuadPoints（左上/右上/左下/右下，每 quad 8 数）。"""
    rows: list[tuple[float, list[tuple[float, float, float, float]]]] = []
    for char_index in range(index, index + count):
        left, bottom, right, top = textpage.get_charbox(char_index)
        existing = next((r for r in rows if abs(r[0] - bottom) < 3), None)
        if existing is None:
            rows.append((bottom, [(left, bottom, right, top)]))
        else:
            existing[1].append((left, bottom, right, top))
    quad: list[float] = []
    for _, parts in sorted(rows, key=lambda r: r[0], reverse=True):
        x0 = min(part[0] for part in parts)
        x1 = max(part[2] for part in parts)
        y0 = min(part[1] for part in parts)
        y1 = max(part[3] for part in parts)
        quad.extend([x0, y1, x1, y1, x0, y0, x1, y0])
    return quad


def _resolve_pdf(base_bytes: bytes, findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    import pypdfium2

    pdf = pypdfium2.PdfDocument(base_bytes)
    try:
        textpages = []
        has_text = False
        for page_index in range(len(pdf)):
            textpage = pdf[page_index].get_textpage()
            textpages.append(textpage)
            has_text = has_text or textpage.count_chars() > 0

        items: list[dict[str, Any]] = []
        for finding in findings:
            item: dict[str, Any] = {
                "id": finding["id"],
                "finding": finding,
                "para_id": None,
                "page": None,
                "quad_points": [],
                "status": "no_text_layer" if not has_text else "not_found",
            }
            matches: list[dict[str, Any]] = []
            for page_index, textpage in enumerate(textpages):
                searcher = textpage.search(finding["anchor"]["quote"])
                while True:
                    hit = searcher.get_next()
                    if not hit:
                        break
                    index, count = hit
                    matches.append(
                        {
                            "page": page_index,
                            "quad_points": _quad_from_hit(textpage, index, count),
                        }
                    )
            if len(matches) == 1:
                match = matches[0]
                if match["quad_points"]:
                    item.update(match)
                    item["para_id"] = str(match["page"])
                    item["status"] = (
                        "invalid_original_text" if _invalid_original_text(finding) else "located"
                    )
                else:
                    # 命中但几何为空：判为未定位，由汇总便签披露，
                    # 而不是让 build 在 min() 上抛异常打崩整单。
                    item["status"] = "not_found"
            elif matches:
                item["status"] = "ambiguous"
            items.append(item)
        return items
    finally:
        pdf.close()


def _resolve_text(base_bytes: bytes, findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """粘贴文本：只核对 anchor.quote 是否真实且唯一，绝不伪造落痕。

    文本没有可打修订或批注的原件副本，因此唯一命中一律记为
    ``unsupported`` 并计入 skipped；未命中 / 多处命中保留定位语义，
    让意见书能逐条披露引用是否成立。
    """
    try:
        text = base_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise FindingsError(f"文本原件不是 UTF-8: {exc}") from exc
    normalized = _normalize(text)
    items: list[dict[str, Any]] = []
    for finding in findings:
        if not normalized:
            status = "no_text_layer"
        else:
            quote = _normalize(finding["anchor"]["quote"])
            hits = normalized.count(quote) if quote else 0
            if hits == 0:
                status = "not_found"
            elif hits > 1:
                status = "ambiguous"
            elif _invalid_original_text(finding):
                status = "invalid_original_text"
            else:
                status = "unsupported"
        items.append(
            {
                "id": finding["id"],
                "finding": finding,
                "para_id": None,
                "status": status,
            }
        )
    return items


def _require_format(fmt: str) -> _Format:
    """格式查表的唯一入口；未知格式一律拒绝，不做静默兜底。"""
    handler = _FORMATS.get(fmt)
    if handler is None:
        raise FindingsError(f"不支持的原件格式: {fmt}")
    return handler


def merge_same_paragraph(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """同一 paraId 的多条 finding 合并成一次 suggest_change（桥禁止重复 ref）。

    docx 修订桥只产生 ``w:ins`` / ``w:del``，不生成 Word 批注；``comment``
    类意见统一列于审查意见书。合并时把这类 item 回写为 ``unsupported``，
    使 items 的 status 始终是「最终落痕结果」的唯一真源，统计不得谎报。
    """
    groups: dict[str, list[dict[str, Any]]] = {}
    for item in items:
        if item["status"] != "located":
            continue
        groups.setdefault(str(item["para_id"]), []).append(item)

    merged: list[dict[str, Any]] = []
    for para_id, group_items in groups.items():
        for item in group_items:
            if item["finding"]["action"] not in _EDIT_ACTIONS:
                item["status"] = "unsupported"
        editable = [item for item in group_items if item["status"] == "located"]
        group: dict[str, Any] = {
            "op": "suggest_change",
            "ref": para_id,
            "status": "located",
            "search": None,
            "replaceWith": None,
        }
        if not editable:
            group["status"] = "unsupported"
            merged.append(group)
            continue

        spans: list[tuple[int, int, dict[str, Any]]] = []
        for item in editable:
            finding = item["finding"]
            text = item["paragraph_text"]
            normalized_text, char_map = _normalize_with_map(text)
            original = _normalize(finding["original_text"])
            quote_start, quote_end = item.get("quote_span", (0, len(text)))
            # 在已唯一定位的 quote 内查找编辑范围；同一段其他位置的相同
            # 短语不能成为替换目标。
            norm_quote_start = len(_normalize(text[:quote_start]))
            norm_quote_end = norm_quote_start + len(_normalize(text[quote_start:quote_end]))
            local = normalized_text.find(original, norm_quote_start, norm_quote_end)
            if local < 0:
                item["status"] = "invalid_original_text"
                spans = []
                break
            start = char_map[local]
            end = char_map[local + len(original) - 1] + 1
            spans.append((start, end, item))
        spans.sort(key=lambda span: span[0])
        conflict = not spans or any(
            current[0] < previous[1] or current[0] == previous[0]
            for previous, current in zip(spans, spans[1:], strict=False)
        )
        if conflict:
            group["status"] = "ambiguous"
            for item in editable:
                item["status"] = "ambiguous"
            merged.append(group)
            continue

        text = editable[0]["paragraph_text"]
        # 同一 paraId 下可能有多个不同 anchor；修订桥一次替换整个段落区间，
        # 因此 search 必须覆盖从最前 anchor 到最后 anchor 的并集，不能只取
        # 第一条 quote 后丢掉其他 finding 的前后文。
        quote_starts = [item.get("quote_span", (spans[0][0], spans[-1][1]))[0] for item in editable]
        quote_ends = [item.get("quote_span", (spans[0][0], spans[-1][1]))[1] for item in editable]
        search_start, search_end = min(quote_starts), max(quote_ends)
        pieces: list[str] = []
        cursor = search_start
        for start, end, item in spans:
            finding = item["finding"]
            pieces.append(text[cursor:start])
            if finding["action"] == "delete":
                replacement = ""
            elif finding["action"] == "insert":
                replacement = finding["recommended_text"] + text[start:end]
            else:
                replacement = finding["recommended_text"]
            pieces.append(replacement)
            cursor = end
        pieces.append(text[cursor:search_end])
        group["search"] = text[search_start:search_end]
        group["replaceWith"] = "".join(pieces)
        merged.append(group)
    return merged


def build_docx_deliverable(
    base_bytes: bytes, groups: list[dict[str, Any]], author: str
) -> bytes | None:
    """在原件副本上生成 Word 原生修订；无可落痕项时不调用桥。"""
    operations = [
        {key: group[key] for key in ("op", "ref", "search", "replaceWith")}
        for group in groups
        if group["status"] == "located" and group["search"] is not None
    ]
    if not operations:
        return None
    return build_docx_review_artifact(base_bytes, operations, author=author).review_docx_bytes


def _annotation_rect(quad: list[float]) -> tuple[float, float, float, float]:
    xs, ys = quad[0::2], quad[1::2]
    return (min(xs) - 1, min(ys) - 1, max(xs) + 1, max(ys) + 1)


def _suggestion_text(finding: dict[str, Any]) -> str:
    """不带「建议：」前缀的建议内容，供 PDF 卡片与意见书共用。

    必须按 action 分支：``_ACTION_RULES`` 强制 delete 的 recommended_text 为空，
    直接取字段会渲染成空的「建议：」。返回值不再自带「改为：」之类的动词，
    否则拼上前缀会变成「建议：改为：14 days」这种双冒号病句。
    """
    action = finding["action"]
    if action == "delete":
        return "删除本句"
    if action == "insert":
        return f"增加「{finding['recommended_text']}」"
    if action == "replace":
        return str(finding["recommended_text"])
    return str(finding["comment"])


def _annotation_note(finding: dict[str, Any]) -> str:
    """一条意见的附注正文。首行必须能独立成立：阅读器侧栏只预览第一行。"""
    return (
        f"【{_SEVERITY_LABELS[finding['severity']]}】"
        f"{finding['clause']} · {finding['id']}\n"
        f"问题：{finding['issue']}\n"
        f"建议：{_suggestion_text(finding)}\n"
        "AI 辅助生成，仅供执业参考"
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
) -> tuple[float, float, float, float]:
    """弹窗紧贴高亮，避免阅读器把卡片丢到页边后拉一条长引线。"""
    left, bottom, right, top = box
    height = max(min_height, highlight[3] - highlight[1])
    x0 = highlight[2] + gap
    if x0 + width > right - 12:
        x0 = max(left + 12, highlight[0] - gap - width)
    y0 = max(bottom + 12, min(highlight[3], top - 12) - height)
    return (x0, y0, x0 + width, y0 + height)


def build_pdf_deliverable(
    base_bytes: bytes,
    items: list[dict[str, Any]],
    author: str = "",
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

    located = [item for item in items if item["status"] == "located" and item.get("quad_points")]
    if not located:
        return None

    reader = PdfReader(io.BytesIO(base_bytes))
    writer = PdfWriter()
    # 文档级克隆。逐页 add_page 只搬页树，会丢掉 /Outlines(书签)、
    # /AcroForm(表单与电子签章域)、/Metadata(XMP)、/Lang、/StructTreeRoot
    # ——带签章的合同交付后将无法验签。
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
        note = _annotation_note(finding)
        annot = Highlight(
            rect=rect,
            quad_points=ArrayObject([FloatObject(value) for value in item["quad_points"]]),
            highlight_color=_HIGHLIGHT_COLORS[finding["severity"]],
            printing=True,
        )
        # 必须 FloatObject：NumberObject 会把 0.4 截断成 0，高亮整片消失。
        annot[NameObject("/CA")] = FloatObject(_HIGHLIGHT_OPACITY)
        annot[NameObject("/Contents")] = TextStringObject(note)
        subject = f"AI 辅助审查 · {_SEVERITY_LABELS[finding['severity']]} · {finding['clause']}"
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
        f"{item['id']}：{_STATUS_LABELS.get(item['status'], item['status'])}"
        for item in items
        if item["status"] != "located"
    ]
    if skipped:
        page = writer.pages[0]
        summary = Text(
            rect=_corner_icon_rect(_page_box(page), rotation=int(page.rotation or 0)),
            text="未能精确定位的意见（详见《审查意见书》）：\n" + "\n".join(skipped),
            open=False,
        )
        # pypdf 的 Text 不接受 printing= 参数，且只认 flags（写出的是非标准
        # /Flags，阅读器不识别）。必须直接写 /F，否则打印件上看不到这条披露。
        summary[NameObject("/F")] = NumberObject(4)
        summary[NameObject("/NM")] = TextStringObject("__skipped_summary__")
        summary[NameObject("/Subj")] = TextStringObject("未能定位的意见")
        if author:
            summary[NameObject("/T")] = TextStringObject(author)
        writer.add_annotation(page_number=0, annotation=summary)

    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def _resolve_docx_items(base_bytes: bytes, findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    paragraphs = _read_paragraphs(base_bytes)
    return [_resolve_docx(finding, paragraphs) for finding in findings]


def _build_docx(base_bytes: bytes, items: list[dict[str, Any]], author: str) -> bytes | None:
    return build_docx_deliverable(base_bytes, merge_same_paragraph(items), author)


def _build_pdf(base_bytes: bytes, items: list[dict[str, Any]], author: str) -> bytes | None:
    return build_pdf_deliverable(base_bytes, items, author=author)


def _no_deliverable(base_bytes: bytes, items: list[dict[str, Any]], author: str) -> bytes | None:
    """粘贴文本没有原件副本，永远不产出「修订版 / 批注版」。"""
    return None


@dataclass(frozen=True)
class _Format:
    resolve: Callable[[bytes, list[dict[str, Any]]], list[dict[str, Any]]]
    build: Callable[[bytes, list[dict[str, Any]], str], bytes | None]
    suffix: str


_FORMATS: dict[str, _Format] = {
    "docx": _Format(_resolve_docx_items, _build_docx, "_审阅修订版.docx"),
    "pdf": _Format(_resolve_pdf, _build_pdf, "_审阅批注版.pdf"),
    "md": _Format(_resolve_text, _no_deliverable, ""),
    "txt": _Format(_resolve_text, _no_deliverable, ""),
}


def render_opinion(findings: list[dict[str, Any]], report: dict[str, Any]) -> str:
    lines = [
        "# 合同审查意见书",
        "",
        "## 结论",
        "",
        _DELIVERY_NOTES[report["format"]],
        "",
        f"共审查 {report['total']} 项；落痕 {report['applied_inline']} 项，"
        f"批注 {report['applied_comment']} 项，跳过 {report['skipped']} 项。",
        "",
        "## 逐条意见",
    ]
    for finding in findings:
        lines.extend(
            [
                "",
                f"### {finding['id']}（{finding['severity']}）",
                f"- 条款：{finding['clause']}",
                f"- 问题：{finding['issue']}",
                f"- 依据：{finding['basis']}",
                f"- 建议：{_suggestion_text(finding)}",
                f"- 动作：{finding['action']}",
                f"- 核验：{'已核验' if finding['verified'] else finding['verification_note']}",
            ]
        )
    lines.extend(
        [
            "",
            "## 来源",
            f"- 原件 SHA-256：`{report['source_sha256']}`",
        ]
    )
    if report.get("artifact_sha256"):
        lines.append(f"- 产物 SHA-256：`{report['artifact_sha256']}`")
    lines.extend(
        [
            "- 条款、原文与核验说明均来自 findings；未对未提供的外部依据作独立确认。",
            "",
            "## 落痕摘要",
            f"- 行内修订 / 高亮：{report['applied_inline']}",
            f"- 批注：{report['applied_comment']}",
            "",
            "## 跳过清单",
        ]
    )
    skipped_items = [item for item in report["items"] if item["status"] != "located"]
    for item in skipped_items:
        label = _STATUS_LABELS.get(item["status"], item["status"])
        lines.append(f"- {item['id']}：{label}")
    if not skipped_items:
        lines.append("- 无")
    lines.extend(
        [
            "",
            "## 免责声明",
            "本意见书由 AI 辅助生成，仅供一般性参考，不构成法律意见；"
            "采用前请结合完整上下文与最新有效规范由执业人员复核。",
            "",
        ]
    )
    return "\n".join(lines)


def write_apply_report(report_path: str | Path, report: dict[str, Any]) -> None:
    path = Path(report_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def deliver(request: DeliveryRequest) -> dict[str, Any]:
    payload = validate_findings(request.findings)
    source_path = Path(request.source)
    source = source_path.read_bytes()
    before_sha = hashlib.sha256(source).hexdigest()
    fmt = source_path.suffix.lower().lstrip(".")
    handler = _require_format(fmt)

    items = handler.resolve(source, payload["findings"])
    deliverable = handler.build(source, items, request.author)

    applied_inline = sum(
        item["status"] == "located" and item["finding"]["action"] in _EDIT_ACTIONS for item in items
    )
    applied_comment = sum(
        item["status"] == "located" and item["finding"]["action"] == "comment" for item in items
    )
    skipped = sum(item["status"] != "located" for item in items)
    report: dict[str, Any] = {
        "source_sha256": before_sha,
        "format": fmt,
        "artifact_kind": _ARTIFACT_KINDS[fmt],
        "total": len(items),
        "applied_inline": applied_inline,
        "applied_comment": applied_comment,
        "skipped": skipped,
        "items": [
            {"id": item["id"], "status": item["status"], "para_id": item["para_id"]}
            for item in items
        ],
    }
    if report["total"] != applied_inline + applied_comment + skipped:
        raise FindingsError("落痕统计不守恒")

    outbox = Path(request.outbox)
    outbox.mkdir(parents=True, exist_ok=True)
    stem = source_path.stem
    if deliverable is not None:
        (outbox / (stem + handler.suffix)).write_bytes(deliverable)
        # 产物指纹：客户质疑「这一条是不是没落痕」时，用它确认文件未被替换。
        report["artifact_sha256"] = hashlib.sha256(deliverable).hexdigest()
    (outbox / (stem + "_审查意见书.md")).write_text(
        render_opinion(payload["findings"], report), encoding="utf-8"
    )
    write_apply_report(request.report, report)

    if hashlib.sha256(source_path.read_bytes()).hexdigest() != before_sha:
        raise FindingsError("原件在审阅过程中发生变化")
    return report
