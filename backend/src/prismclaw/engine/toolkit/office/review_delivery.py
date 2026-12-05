"""合同审查最终交付物：结构化 findings → 原件副本上的可落痕产物。

判断与执行分离：本模块只做确定性的锚点解析与产物生成。LLM 只提供
``findings.json``，不产出成品文件、不手写 OOXML；原件全程只读。

输入形式由原件后缀唯一决定，不依赖 findings 里的声明：

  docx    → Word 原生审阅修订版（w:ins / w:del）
  pdf     → 高亮 + 便签批注版（非原生修订）
  md / txt → 粘贴文本物化件，没有原件副本，只产出审查意见书

一次审查 = 一个 audit job。调用方把 ``--findings`` / ``--report`` 指向
``tool_results/<audit_id>/``，把 ``--outbox`` 指向 ``outbox/<audit_id>/``；
audit_id 由技能侧 shell 真实环境生成，本模块不生成、不猜测、不解析时间戳。
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from prismclaw.engine.toolkit.office.docx_review_native import (
    build_docx_review_artifact,
    read_docx_agent_text,
)

_SEVERITIES = frozenset({"high", "medium", "low"})
_PARA_RE = re.compile(r"^\[([^\]]+)\]\s?(.*)$")
_HIGHLIGHT_COLORS = {"high": "ff0000", "medium": "ff9f1c", "low": "ffd92f"}
_TOP_FIELDS = {"schema_version", "source", "review", "findings", "summary"}
_FINDING_FIELDS = {
    "id", "severity", "clause", "anchor", "issue", "basis", "action",
    "original_text", "recommended_text", "comment", "verified", "verification_note",
}
_TEXT_FIELDS = (
    "id", "severity", "clause", "issue", "basis", "action",
    "original_text", "recommended_text", "comment", "verification_note",
)

# 每种 action 的字段语义契约，是「编辑字段该怎么填」的单一真源。
# required_nonempty：必须提供且有实际内容；must_be_empty：必须留空。
# 契约来源：SKILL.md 输出契约 A「每条 finding 必须包含」与设计文档 §2 字段表。
_ACTION_RULES: dict[str, dict[str, tuple[str, ...]]] = {
    "replace": {"required_nonempty": ("original_text", "recommended_text"), "must_be_empty": ()},
    "insert": {"required_nonempty": ("original_text", "recommended_text"), "must_be_empty": ()},
    "delete": {"required_nonempty": ("original_text",), "must_be_empty": ("recommended_text",)},
    "comment": {"required_nonempty": ("comment",), "must_be_empty": ("original_text", "recommended_text")},
}
# 编辑类动作 = 契约里要求 original_text 的 action，从策略表派生避免双真源
_EDIT_ACTIONS = frozenset(
    action for action, rule in _ACTION_RULES.items() if "original_text" in rule["required_nonempty"]
)
_STATUS_LABELS = {
    "not_found": "原文片段未在原件中命中",
    "ambiguous": "原文片段在原件中多处命中，无法唯一定位",
    "no_text_layer": "原件无可提取文本层（扫描件）",
    "unsupported": "该动作在此输入形式下不产生落痕；具体建议见意见书",
}
_DELIVERY_NOTES = {
    "docx": "原件为 Word：可落痕产物是原生审阅修订版，可接受/拒绝。修订桥不生成 Word 批注，批注类意见见意见书。",
    "pdf": "原件为 PDF：可落痕产物是高亮与便签批注版，不具备原生修订语义，无法接受/拒绝。",
    "md": "输入为粘贴文本：没有原件副本，不生成修订版或批注版，仅提供审查意见书。",
    "txt": "输入为粘贴文本：没有原件副本，不生成修订版或批注版，仅提供审查意见书。",
}


class FindingsError(ValueError):
    """findings 契约不满足，或原件无法用于落痕。"""


def _normalize(text: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))


def load_findings(path: str | Path) -> dict[str, Any]:
    """读取并校验 findings；``anchor`` 必须是含 ``quote`` 的对象。"""
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise FindingsError(f"findings 文件无法读取或不是合法 JSON: {exc}") from exc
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
        missing = _FINDING_FIELDS - finding.keys()
        if missing:
            raise FindingsError(f"{label} 缺少字段: {', '.join(sorted(missing))}")
        for field in _TEXT_FIELDS:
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

        if action in _EDIT_ACTIONS and finding["original_text"] not in anchor["quote"]:
            raise FindingsError(f"{label}.original_text 必须是 anchor.quote 的子串")
    return payload


def _read_paragraphs(base_bytes: bytes) -> list[dict[str, str]]:
    """一次读取原件，得到修订桥的官方 paraId → 段落文本映射。"""
    paragraphs: list[dict[str, str]] = []
    for line in read_docx_agent_text(base_bytes).text.splitlines():
        match = _PARA_RE.match(line)
        if match:
            paragraphs.append({"id": match.group(1).strip(), "text": match.group(2)})
    return paragraphs


def _resolve_docx(finding: dict[str, Any], paragraphs: list[dict[str, str]]) -> dict[str, Any]:
    """按 anchor.quote 在段落文本中的唯一命中定位。

    ``clause`` 是给人看的条款号，不是修订桥的 paraId；定位唯一真源是
    ``anchor.quote``，在多个段落命中即判歧义，绝不猜测位置。
    """
    quote = _normalize(finding["anchor"]["quote"])
    matches = [para for para in paragraphs if _normalize(para["text"]).count(quote) == 1]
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
        item["status"] = "located"
        item["para_id"] = matches[0]["id"]
        item["paragraph_text"] = matches[0]["text"]
    return item


def _quad_from_hit(textpage: Any, index: int, count: int) -> list[float]:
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
                    matches.append({
                        "page": page_index,
                        "quad_points": _quad_from_hit(textpage, index, count),
                    })
            if len(matches) == 1:
                item.update(matches[0])
                item["para_id"] = str(matches[0]["page"])
                item["status"] = "located"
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
            else:
                status = "unsupported"
        items.append({
            "id": finding["id"],
            "finding": finding,
            "para_id": None,
            "status": status,
        })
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
            start = text.find(finding["original_text"])
            if start < 0:
                spans = []
                break
            spans.append((start, start + len(finding["original_text"]), item))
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
        search_start, search_end = spans[0][0], spans[-1][1]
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


def build_pdf_deliverable(base_bytes: bytes, items: list[dict[str, Any]]) -> bytes | None:
    """在原件副本上生成高亮 + 便签批注；全部无法定位时返回 None。"""
    from pypdf import PdfReader, PdfWriter
    from pypdf.annotations import Highlight, Text
    from pypdf.generic import ArrayObject, FloatObject

    located = [item for item in items if item["status"] == "located"]
    if not located:
        return None

    reader = PdfReader(io.BytesIO(base_bytes))
    writer = PdfWriter()
    for page in reader.pages:
        writer.add_page(page)

    skipped = [f"{item['id']}: {item['status']}" for item in items if item["status"] != "located"]
    for item in located:
        quad = item["quad_points"]
        rect = _annotation_rect(quad)
        finding = item["finding"]
        severity = finding["severity"]
        writer.add_annotation(
            page_number=item["page"],
            annotation=Highlight(
                rect=rect,
                quad_points=ArrayObject([FloatObject(value) for value in quad]),
                highlight_color=_HIGHLIGHT_COLORS[severity],
            ),
        )
        note_text = (
            f"{finding['id']} · {severity} · {finding['clause']}\n"
            f"问题：{finding['issue']}\n"
            f"建议：{finding['recommended_text'] or finding['comment']}\n"
            "AI 辅助生成，仅供执业参考"
        )
        writer.add_annotation(
            page_number=item["page"],
            annotation=Text(rect=rect, text=note_text, open=False),
        )

    if skipped:
        writer.add_annotation(
            page_number=0,
            annotation=Text(
                rect=(20, 20, 320, 140),
                text="未能精确定位的意见：\n" + "\n".join(skipped),
                open=False,
            ),
        )

    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def _resolve_docx_items(base_bytes: bytes, findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    paragraphs = _read_paragraphs(base_bytes)
    return [_resolve_docx(finding, paragraphs) for finding in findings]


def _build_docx(base_bytes: bytes, items: list[dict[str, Any]], author: str) -> bytes | None:
    return build_docx_deliverable(base_bytes, merge_same_paragraph(items), author)


def _build_pdf(base_bytes: bytes, items: list[dict[str, Any]], author: str) -> bytes | None:
    return build_pdf_deliverable(base_bytes, items)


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
        "# 合同审查意见书", "",
        "## 结论", "",
        _DELIVERY_NOTES[report["format"]], "",
        f"共审查 {report['total']} 项；落痕 {report['applied_inline']} 项，"
        f"批注 {report['applied_comment']} 项，跳过 {report['skipped']} 项。", "",
        "## 逐条意见",
    ]
    for finding in findings:
        lines.extend([
            "", f"### {finding['id']}（{finding['severity']}）",
            f"- 条款：{finding['clause']}",
            f"- 问题：{finding['issue']}",
            f"- 依据：{finding['basis']}",
            f"- 建议：{finding['recommended_text'] or finding['comment']}",
            f"- 动作：{finding['action']}",
            f"- 核验：{'已核验' if finding['verified'] else finding['verification_note']}",
        ])
    lines.extend([
        "", "## 来源", f"- 原件 SHA-256：`{report['source_sha256']}`",
        "- 条款、原文与核验说明均来自 findings；未对未提供的外部依据作独立确认。", "",
        "## 落痕摘要",
        f"- 行内修订 / 高亮：{report['applied_inline']}",
        f"- 批注：{report['applied_comment']}", "",
        "## 跳过清单",
    ])
    skipped_items = [item for item in report["items"] if item["status"] != "located"]
    for item in skipped_items:
        label = _STATUS_LABELS[item["status"]]
        lines.append(f"- {item['id']}：{label}")
    if not skipped_items:
        lines.append("- 无")
    lines.extend([
        "", "## 免责声明",
        "本意见书由 AI 辅助生成，仅供一般性参考，不构成法律意见；"
        "采用前请结合完整上下文与最新有效规范由执业人员复核。", "",
    ])
    return "\n".join(lines)


def write_apply_report(report_path: str | Path, report: dict[str, Any]) -> None:
    path = Path(report_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def run(args: argparse.Namespace) -> dict[str, Any]:
    payload = load_findings(args.findings)
    source_path = Path(args.source)
    source = source_path.read_bytes()
    before_sha = hashlib.sha256(source).hexdigest()
    fmt = source_path.suffix.lower().lstrip(".")
    handler = _require_format(fmt)

    items = handler.resolve(source, payload["findings"])
    deliverable = handler.build(source, items, args.author)

    applied_inline = sum(
        item["status"] == "located" and item["finding"]["action"] in _EDIT_ACTIONS
        for item in items
    )
    applied_comment = sum(
        item["status"] == "located" and item["finding"]["action"] == "comment"
        for item in items
    )
    skipped = sum(item["status"] != "located" for item in items)
    report = {
        "source_sha256": before_sha,
        "format": fmt,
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

    outbox = Path(args.outbox)
    outbox.mkdir(parents=True, exist_ok=True)
    stem = source_path.stem
    if deliverable is not None:
        (outbox / (stem + handler.suffix)).write_bytes(deliverable)
    (outbox / (stem + "_审查意见书.md")).write_text(
        render_opinion(payload["findings"], report), encoding="utf-8"
    )
    write_apply_report(args.report, report)

    if hashlib.sha256(source_path.read_bytes()).hexdigest() != before_sha:
        raise FindingsError("原件在审阅过程中发生变化")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="生成合同审查可落痕交付物")
    parser.add_argument("--source", required=True)
    parser.add_argument("--findings", required=True)
    parser.add_argument("--outbox", required=True)
    parser.add_argument("--report", required=True)
    parser.add_argument("--author", default="PrismClaw 合同审查")
    run(parser.parse_args())


if __name__ == "__main__":
    main()
