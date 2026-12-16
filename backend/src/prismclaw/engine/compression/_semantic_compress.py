from __future__ import annotations

from typing import Any, Final

from prismclaw.engine.compression._material_policy import ResultMaterialType

SEMANTIC_SUMMARY_RETRIEVAL_MAX_KEPT_LINES: Final = 12
"""检索结果列表摘要最多保留的条目数（达到即停止收集，不是截断已有条目）。"""

SEMANTIC_SUMMARY_RETRIEVAL_LINE_MAX_CHARS: Final = 160
"""检索结果列表摘要里单条目保留的字符宽度。"""

SEMANTIC_SUMMARY_WEB_MAX_HEADINGS: Final = 10
"""网页摘要最多保留的标题行数。"""

SEMANTIC_SUMMARY_HEADING_MAX_CHARS: Final = 120
"""网页摘要里单条标题行的字符宽度（标题短，宽度留给正文）。"""

SEMANTIC_SUMMARY_WEB_MAX_PARAGRAPHS: Final = 4
"""网页摘要最多保留的关键段落数。"""

SEMANTIC_SUMMARY_PARAGRAPH_MIN_CHARS: Final = 60
"""网页摘要认定「关键段落」的最小行长；更短视为噪声行。"""

SEMANTIC_SUMMARY_PARAGRAPH_MAX_CHARS: Final = 180
"""网页摘要里单条关键段落行的字符宽度。"""

SEMANTIC_SUMMARY_DOC_MAX_SECTIONS: Final = 8
"""文档抽取摘要最多保留的章节行数。"""

SEMANTIC_SUMMARY_DOC_TITLE_MAX_CHARS: Final = 160
"""文档抽取摘要里标题的字符宽度（与检索条目的 160 语义不同，不共用）。"""

SEMANTIC_SUMMARY_SECTION_MAX_CHARS: Final = 140
"""文档抽取摘要里单条章节行的字符宽度。"""

SEMANTIC_SUMMARY_DOC_MAX_EVIDENCE_LINES: Final = 5
"""文档抽取摘要最多保留的高信息量行数。"""

SEMANTIC_SUMMARY_EVIDENCE_MIN_CHARS: Final = 40
"""文档抽取摘要认定「高信息量行」的最小行长（文档行普遍比网页段落短）。"""

SEMANTIC_SUMMARY_EVIDENCE_MAX_CHARS: Final = 180
"""文档抽取摘要里单条高信息量行的字符宽度。"""

SEMANTIC_SUMMARY_DATASET_SAMPLE_ROWS: Final = 4
"""结构化数据集摘要采样的数据行数（不含表头）。

取样例窗口 ``lines[1 : 1 + 本值]`` 与「是否还有未采样行」的判定
``len(lines) > 1 + 本值`` 必须同源，否则样例与截断判定会打架。
"""

SEMANTIC_SUMMARY_DATASET_HEADER_MAX_CHARS: Final = 200
"""结构化数据集摘要里表头行的字符宽度（表头列多，宽度最宽）。"""

SEMANTIC_SUMMARY_DATASET_ROW_MAX_CHARS: Final = 180
"""结构化数据集摘要里单条样例行（含尾部行）的字符宽度。"""


def _semantic_compact_text(
    text: str,
    *,
    material_type: ResultMaterialType,
    max_chars: int,
) -> tuple[str, list[str]]:
    reducers: dict[ResultMaterialType, Any] = {
        "retrieval_list": _compact_retrieval_list_text,
        "long_web_page": _compact_web_page_text,
        "document_extraction": _compact_document_extraction_text,
        "structured_dataset_preview": _compact_structured_dataset_text,
    }
    reducer = reducers.get(material_type)
    if reducer is None or len(text) <= max_chars:
        return text, []
    compacted = reducer(text, max_chars=max_chars)
    if not compacted or len(compacted) >= len(text):
        return text, []
    return compacted, [f"semantic_reduce:{material_type}"]


def _compact_retrieval_list_text(text: str, *, max_chars: int) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return text
    kept: list[str] = []
    seen: set[str] = set()
    for line in lines:
        normalized = line.lower()
        if normalized in seen:
            continue
        seen.add(normalized)
        kept.append(line)
        if len("\n".join(kept)) >= max_chars:
            break
        if len(kept) >= SEMANTIC_SUMMARY_RETRIEVAL_MAX_KEPT_LINES:
            break
    summary = f"[检索结果列表摘要]\n保留条目：{len(kept)} / {len(lines)}\n" + "\n".join(
        f"- {line[:SEMANTIC_SUMMARY_RETRIEVAL_LINE_MAX_CHARS]}" for line in kept
    )
    return summary[:max_chars]


def _compact_web_page_text(text: str, *, max_chars: int) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    headings = [
        line for line in lines if line.startswith("#") or line.endswith(":") or line.istitle()
    ][:SEMANTIC_SUMMARY_WEB_MAX_HEADINGS]
    paragraphs = [
        line for line in lines if len(line) > SEMANTIC_SUMMARY_PARAGRAPH_MIN_CHARS
    ][:SEMANTIC_SUMMARY_WEB_MAX_PARAGRAPHS]
    summary_lines = ["[网页内容摘要]"]
    if headings:
        summary_lines.append("标题：")
        summary_lines.extend(
            f"- {line[:SEMANTIC_SUMMARY_HEADING_MAX_CHARS]}" for line in headings
        )
    if paragraphs:
        summary_lines.append("关键段落：")
        summary_lines.extend(
            f"- {line[:SEMANTIC_SUMMARY_PARAGRAPH_MAX_CHARS]}" for line in paragraphs
        )
    compacted = "\n".join(summary_lines)
    return compacted[:max_chars] if compacted.strip() else text[:max_chars]


def _compact_document_extraction_text(text: str, *, max_chars: int) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    title = lines[0][:SEMANTIC_SUMMARY_DOC_TITLE_MAX_CHARS] if lines else ""
    sections = [
        line for line in lines[1:] if line.endswith(":") or line.startswith(("1.", "2.", "3."))
    ][:SEMANTIC_SUMMARY_DOC_MAX_SECTIONS]
    evidence = [
        line for line in lines if len(line) > SEMANTIC_SUMMARY_EVIDENCE_MIN_CHARS
    ][:SEMANTIC_SUMMARY_DOC_MAX_EVIDENCE_LINES]
    summary_lines = ["[文档抽取摘要]"]
    if title:
        summary_lines.append(f"标题：{title}")
    if sections:
        summary_lines.append("章节：")
        summary_lines.extend(f"- {line[:SEMANTIC_SUMMARY_SECTION_MAX_CHARS]}" for line in sections)
    if evidence:
        summary_lines.append("高信息量行：")
        summary_lines.extend(f"- {line[:SEMANTIC_SUMMARY_EVIDENCE_MAX_CHARS]}" for line in evidence)
    compacted = "\n".join(summary_lines)
    return compacted[:max_chars] if compacted.strip() else text[:max_chars]


def _compact_structured_dataset_text(text: str, *, max_chars: int) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return text
    header = lines[0][:SEMANTIC_SUMMARY_DATASET_HEADER_MAX_CHARS]

    # Heuristic: keep first few lines and last few lines for context
    sample_end = 1 + SEMANTIC_SUMMARY_DATASET_SAMPLE_ROWS
    sample_rows = lines[1:sample_end]
    if len(lines) > sample_end:
        sample_rows.append("...")
        sample_rows.extend(lines[-2:])

    summary_lines = [
        "[结构化数据集摘要]",
        f"表头：{header}",
        f"总行数：{len(lines) - 1}",
    ]
    summary_lines.extend(f"- {row[:SEMANTIC_SUMMARY_DATASET_ROW_MAX_CHARS]}" for row in sample_rows)
    compacted = "\n".join(summary_lines)
    return compacted[:max_chars]
