"""search_evidence + structuredContent builders for query tools.

字段名与 web-search-mcp 的 ``build_search_evidence`` 六字段契约完全一致，
保证 PrismClaw 引擎侧的 MCP adapter 与前端证据卡无需改动即可解析。

LightRAG QueryResponse 的真实字段（version 0357 OpenAPI 核实）：
  response: str                    # 必填
  references: list[ReferenceItem] | None
  response_time: float | None
  llm_generated: bool
ReferenceItem: { reference_id: str, file_path: str, content: list[str] | None }

本模块只用这些真实字段，不臆造 guide_name/year/page/score 等字段。
references[] 原样保留 reference_id/file_path/content，不做字段增补；
MCP 是独立进程，不连业务库、不关联任何外部元数据表。
"""

from __future__ import annotations

from typing import Any


def build_search_evidence(
    *,
    query: str,
    reference_count: int,
    provider_status: str,
) -> dict[str, Any]:
    """对齐 web-search-mcp 六字段契约（字段名不变）。"""
    return {
        "query": query,
        "search_hit_count": reference_count,
        "usable_source_count": reference_count,
        "extractable_source_count": 0,  # LightRAG 引用无 URL，前端不可再抓取
        "provider_statuses": {"lightrag": provider_status},
        "has_public_evidence": reference_count > 0,
    }


def normalize_query_response(payload: Any, query: str) -> dict[str, Any]:
    """把上游 QueryResponse 规范成带证据卡的 structuredContent。"""
    if not isinstance(payload, dict):
        payload = {}
    references = payload.get("references") or []
    if not isinstance(references, list):
        references = []
    # 只保留真实字段，剔除上游可能新增的未知字段，避免臆造契约泄漏到前端
    clean_refs = [
        {
            "reference_id": str(ref.get("reference_id", "")),
            "file_path": str(ref.get("file_path", "")),
            "content": ref.get("content") if isinstance(ref.get("content"), list) else None,
        }
        for ref in references
        if isinstance(ref, dict)
    ]
    return {
        "response": str(payload.get("response", "")),
        "references": clean_refs,
        "response_time": payload.get("response_time"),
        "llm_generated": bool(payload.get("llm_generated", False)),
        "search_evidence": build_search_evidence(
            query=query,
            reference_count=len(clean_refs),
            provider_status="ok",
        ),
    }


def format_answer_text(normalized: dict[str, Any]) -> str:
    """TextContent 的人类可读文本：答案 + 真实字段组成的引用标记。"""
    parts = [normalized.get("response", "")]
    refs = normalized.get("references", [])
    if refs:
        lines = ["", "参考来源："]
        for ref in refs:
            rid = ref.get("reference_id", "")
            path = ref.get("file_path", "")
            lines.append(f"- [{rid}] {path}")
        parts.extend(lines)
    return "\n".join(parts).rstrip()
