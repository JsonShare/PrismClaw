"""全量 29 个 LightRAG 工具的实现与元数据。

设计要点（V2 §4，核心零改动）：
- 所有工具都实现为普通 async 函数，集中放在 ALL_TOOLS；
- 每个工具带 ToolSpec 元数据（name/title/description/annotations）；
- app.py 遍历 ALL_TOOLS，只把 name 在 enabled_tool_names 白名单内的
  通过 mcp.add_tool(fn, ...) 注册——写工具根本不进 tools/list，
  直接 tools/call 也返回 not found（fail-closed）。
- 查询类注解 read_only_hint=True；写类 destructive_hint=True。
  注解只对齐项目规范，不作为安全边界（安全边界是白名单）。

工具签名/参数名严格依据本地 OpenAPI version 0357（见 V2 附录 A）。
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from mcp.types import CallToolResult, TextContent, ToolAnnotations

from .evidence import format_answer_text, normalize_query_response
from .infra import upstream
from .infra.runtime import get_client

# LightRAG 真实支持的 6 种查询模式（官方 QueryRequest.mode）
QUERY_MODES = ("naive", "local", "global", "hybrid", "mix", "bypass")


@dataclass(frozen=True)
class ToolSpec:
    fn: Callable[..., Any]
    name: str
    title: str
    description: str
    annotations: ToolAnnotations


def _ok(text: str, structured: Any | None = None) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=text)],
        structured_content=structured,
        is_error=False,
    )


def _err(exc: upstream.UpstreamError) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=exc.explain())],
        structured_content={"error": exc.explain(), "status": exc.status},
        is_error=True,
    )


def _json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2)


# ── 查询类工具 ────────────────────────────────────────────────────────────


async def tool_query(
    query: str,
    mode: str = "mix",
    top_k: int | None = None,
    only_need_context: bool | None = None,
    hl_keywords: list[str] | None = None,
    ll_keywords: list[str] | None = None,
    include_references: bool = True,
    include_chunk_content: bool = False,
) -> CallToolResult:
    """对 LightRAG 知识库做语义检索，返回 LLM 答案与 references[]。

    Args:
        query: 检索问题。
        mode: 查询模式 naive/local/global/hybrid/mix/bypass（默认 mix）。
        top_k: 召回条数（1-1000）。
        only_need_context: 只返回召回上下文，不生成答案。
        hl_keywords / ll_keywords: 高/低层关键词。
        include_references: 是否返回引用来源（默认 true）。
        include_chunk_content: 引用是否含原文片段（默认 false）。
    """
    if mode not in QUERY_MODES:
        return CallToolResult(
            content=[
                TextContent(type="text", text=f"无效 mode：{mode}；可选：{', '.join(QUERY_MODES)}")
            ],
            structured_content={"error": "invalid_mode", "allowed": list(QUERY_MODES)},
            is_error=True,
        )
    body = {
        "query": query,
        "mode": mode,
        "top_k": top_k,
        "only_need_context": only_need_context,
        "hl_keywords": hl_keywords,
        "ll_keywords": ll_keywords,
        "include_references": include_references,
        "include_chunk_content": include_chunk_content,
    }
    try:
        payload = await upstream.query(get_client(), body)
    except upstream.UpstreamError as exc:
        return _err(exc)
    normalized = normalize_query_response(payload, query)
    return _ok(format_answer_text(normalized), normalized)


async def tool_query_data(
    query: str,
    mode: str = "mix",
    top_k: int | None = None,
    only_need_context: bool | None = None,
    include_references: bool = True,
    include_chunk_content: bool = False,
) -> CallToolResult:
    """对 LightRAG 知识库做语义检索，返回原始检索数据（不经过 LLM 生成）。"""
    if mode not in QUERY_MODES:
        return CallToolResult(
            content=[
                TextContent(type="text", text=f"无效 mode：{mode}；可选：{', '.join(QUERY_MODES)}")
            ],
            structured_content={"error": "invalid_mode", "allowed": list(QUERY_MODES)},
            is_error=True,
        )
    body = {
        "query": query,
        "mode": mode,
        "top_k": top_k,
        "only_need_context": only_need_context,
        "include_references": include_references,
        "include_chunk_content": include_chunk_content,
    }
    try:
        payload = await upstream.query_data(get_client(), body)
    except upstream.UpstreamError as exc:
        return _err(exc)
    normalized = normalize_query_response(payload, query)
    return _ok(format_answer_text(normalized), normalized)


async def tool_get_documents_paginated(
    page: int = 1,
    page_size: int = 20,
    status_filter: str | None = None,
) -> CallToolResult:
    """分页列出已导入的文档及状态。"""
    try:
        payload = await upstream.get_documents_paginated(
            get_client(), {"page": page, "page_size": page_size, "status_filter": status_filter}
        )
    except upstream.UpstreamError as exc:
        return _err(exc)
    return _ok(_json(payload), payload)


async def tool_get_graph_labels() -> CallToolResult:
    """列出知识图谱中所有实体标签。"""
    try:
        payload = await upstream.get_graph_labels(get_client())
    except upstream.UpstreamError as exc:
        return _err(exc)
    return _ok(_json(payload), payload)


async def tool_get_popular_labels(limit: int | None = None) -> CallToolResult:
    """列出最常见的实体标签。"""
    try:
        payload = await upstream.get_popular_labels(get_client(), limit)
    except upstream.UpstreamError as exc:
        return _err(exc)
    return _ok(_json(payload), payload)


async def tool_search_labels(q: str, limit: int | None = None) -> CallToolResult:
    """按关键词搜索实体标签。"""
    try:
        payload = await upstream.search_labels(get_client(), q, limit)
    except upstream.UpstreamError as exc:
        return _err(exc)
    return _ok(_json(payload), payload)


async def tool_check_entity_exists(name: str) -> CallToolResult:
    """检查实体是否存在于知识图谱（参数名 name，非 q）。"""
    try:
        payload = await upstream.check_entity_exists(get_client(), name)
    except upstream.UpstreamError as exc:
        return _err(exc)
    return _ok(_json(payload), payload)


async def tool_get_pipeline_status() -> CallToolResult:
    """查看文档处理流水线状态。"""
    try:
        payload = await upstream.get_pipeline_status(get_client())
    except upstream.UpstreamError as exc:
        return _err(exc)
    return _ok(_json(payload), payload)


async def tool_get_document_status_counts() -> CallToolResult:
    """统计各状态文档数量。"""
    try:
        payload = await upstream.get_document_status_counts(get_client())
    except upstream.UpstreamError as exc:
        return _err(exc)
    return _ok(_json(payload), payload)


async def tool_get_health() -> CallToolResult:
    """获取上游 LightRAG 实例健康状态。"""
    try:
        payload = await upstream.get_health(get_client())
    except upstream.UpstreamError as exc:
        return _err(exc)
    return _ok(_json(payload), payload)


# ── 写类工具（全量实现，默认不注册） ─────────────────────────────────────


async def tool_query_stream(
    query: str, mode: str = "mix", top_k: int | None = None
) -> CallToolResult:
    """流式查询（SSE），本期不注册：streamable-http 下收益低。"""
    try:
        payload = await upstream.query_stream(
            get_client(), {"query": query, "mode": mode, "top_k": top_k}
        )
    except upstream.UpstreamError as exc:
        return _err(exc)
    return _ok(_json(payload), payload)


async def tool_insert_text(text: str, file_source: str | None = None) -> CallToolResult:
    """插入纯文本到知识库。"""
    try:
        payload = await upstream.insert_text(
            get_client(), {"text": text, "file_source": file_source}
        )
    except upstream.UpstreamError as exc:
        return _err(exc)
    return _ok(_json(payload), payload)


async def tool_insert_texts(
    texts: list[str], file_sources: list[str] | None = None
) -> CallToolResult:
    """批量插入文本。"""
    try:
        payload = await upstream.insert_texts(
            get_client(), {"texts": texts, "file_sources": file_sources}
        )
    except upstream.UpstreamError as exc:
        return _err(exc)
    return _ok(_json(payload), payload)


async def tool_upload_document(file_path: str) -> CallToolResult:
    """上传本地文件到 LightRAG（multipart/form-data）。"""
    try:
        with open(file_path, "rb") as fh:
            payload = await upstream.upload_document(
                get_client(), (file_path.split("/")[-1], fh, "application/octet-stream")
            )
    except OSError as exc:
        return _ok(f"文件读取失败：{exc}")
    except upstream.UpstreamError as exc:
        return _err(exc)
    return _ok(_json(payload), payload)


async def tool_scan_documents() -> CallToolResult:
    """扫描 input 目录触发导入。"""
    try:
        payload = await upstream.scan_documents(get_client())
    except upstream.UpstreamError as exc:
        return _err(exc)
    return _ok(_json(payload), payload)


async def tool_delete_document(doc_ids: list[str], delete_file: bool = False) -> CallToolResult:
    """按 id 删除文档（DELETE /documents/delete_document）。"""
    try:
        payload = await upstream.delete_document(
            get_client(), {"doc_ids": doc_ids, "delete_file": delete_file}
        )
    except upstream.UpstreamError as exc:
        return _err(exc)
    return _ok(_json(payload), payload)


async def tool_clear_documents(
    delete_parsed_files: bool | None = None, clear_llm_cache: bool | None = None
) -> CallToolResult:
    """清空所有文档（DELETE /documents）。"""
    try:
        payload = await upstream.clear_documents(get_client(), delete_parsed_files, clear_llm_cache)
    except upstream.UpstreamError as exc:
        return _err(exc)
    return _ok(_json(payload), payload)


async def tool_reprocess_failed_documents() -> CallToolResult:
    """重新处理失败文档。"""
    try:
        payload = await upstream.reprocess_failed_documents(get_client())
    except upstream.UpstreamError as exc:
        return _err(exc)
    return _ok(_json(payload), payload)


async def tool_cancel_pipeline() -> CallToolResult:
    """取消当前流水线。"""
    try:
        payload = await upstream.cancel_pipeline(get_client())
    except upstream.UpstreamError as exc:
        return _err(exc)
    return _ok(_json(payload), payload)


async def tool_get_track_status(track_id: str) -> CallToolResult:
    """查询导入任务进度。"""
    try:
        payload = await upstream.get_track_status(get_client(), track_id)
    except upstream.UpstreamError as exc:
        return _err(exc)
    return _ok(_json(payload), payload)


async def tool_get_knowledge_graph(
    label: str, max_depth: int | None = None, max_nodes: int | None = None
) -> CallToolResult:
    """获取知识图谱子图。"""
    try:
        payload = await upstream.get_knowledge_graph(get_client(), label, max_depth, max_nodes)
    except upstream.UpstreamError as exc:
        return _err(exc)
    return _ok(_json(payload), payload)


async def tool_create_entity(entity_name: str, entity_data: dict[str, Any]) -> CallToolResult:
    """创建实体。"""
    try:
        payload = await upstream.create_entity(
            get_client(), {"entity_name": entity_name, "entity_data": entity_data}
        )
    except upstream.UpstreamError as exc:
        return _err(exc)
    return _ok(_json(payload), payload)


async def tool_update_entity(
    entity_name: str, updated_data: dict[str, Any], allow_rename: bool | None = None
) -> CallToolResult:
    """更新实体。"""
    try:
        payload = await upstream.update_entity(
            get_client(),
            {
                "entity_name": entity_name,
                "updated_data": updated_data,
                "allow_rename": allow_rename,
            },
        )
    except upstream.UpstreamError as exc:
        return _err(exc)
    return _ok(_json(payload), payload)


async def tool_delete_entity(entity_name: str) -> CallToolResult:
    """删除实体（DELETE /graph/entity/delete）。"""
    try:
        payload = await upstream.delete_entity(get_client(), entity_name)
    except upstream.UpstreamError as exc:
        return _err(exc)
    return _ok(_json(payload), payload)


async def tool_create_relation(
    source_entity: str, target_entity: str, relation_data: dict[str, Any]
) -> CallToolResult:
    """创建关系。"""
    try:
        payload = await upstream.create_relation(
            get_client(),
            {
                "source_entity": source_entity,
                "target_entity": target_entity,
                "relation_data": relation_data,
            },
        )
    except upstream.UpstreamError as exc:
        return _err(exc)
    return _ok(_json(payload), payload)


async def tool_update_relation(
    source_id: str, target_id: str, updated_data: dict[str, Any]
) -> CallToolResult:
    """更新关系。"""
    try:
        payload = await upstream.update_relation(
            get_client(),
            {"source_id": source_id, "target_id": target_id, "updated_data": updated_data},
        )
    except upstream.UpstreamError as exc:
        return _err(exc)
    return _ok(_json(payload), payload)


async def tool_delete_relation(source_entity: str, target_entity: str) -> CallToolResult:
    """删除关系（DELETE /graph/relation/delete）。"""
    try:
        payload = await upstream.delete_relation(get_client(), source_entity, target_entity)
    except upstream.UpstreamError as exc:
        return _err(exc)
    return _ok(_json(payload), payload)


async def tool_merge_entities(
    entities_to_change: list[str], entity_to_change_into: str
) -> CallToolResult:
    """合并实体。"""
    try:
        payload = await upstream.merge_entities(
            get_client(),
            {
                "entities_to_change": entities_to_change,
                "entity_to_change_into": entity_to_change_into,
            },
        )
    except upstream.UpstreamError as exc:
        return _err(exc)
    return _ok(_json(payload), payload)


async def tool_clear_cache(cache_type: str | None = None) -> CallToolResult:
    """清空查询缓存（DELETE /documents/query_cache）。"""
    try:
        payload = await upstream.clear_cache(get_client(), cache_type)
    except upstream.UpstreamError as exc:
        return _err(exc)
    return _ok(_json(payload), payload)


# ── 工具注册表 ────────────────────────────────────────────────────────────

_READ = ToolAnnotations(
    title="read", read_only_hint=True, destructive_hint=False, open_world_hint=False
)
_WRITE = ToolAnnotations(
    title="write", read_only_hint=False, destructive_hint=True, idempotent_hint=False
)

# 查询类 10 个（与 config.DEFAULT_ENABLED_TOOLS 一致）；其余 19 个默认不注册。
# query_stream 也在写类（本期不注册，V2 附录 B 明确流式不接）。
ALL_TOOLS: list[ToolSpec] = [
    ToolSpec(
        tool_query,
        "query",
        "LightRAG 语义检索",
        "对 LightRAG 知识库做语义检索，返回 LLM 答案与 references[]"
        "（reference_id/file_path/content）。",
        _READ,
    ),
    ToolSpec(
        tool_query_data,
        "query_data",
        "LightRAG 检索原始数据",
        "对 LightRAG 知识库做语义检索，返回原始检索数据（不经 LLM 生成）。",
        _READ,
    ),
    ToolSpec(
        tool_get_documents_paginated,
        "get_documents_paginated",
        "分页列出文档",
        "分页列出已导入文档及状态。",
        _READ,
    ),
    ToolSpec(
        tool_get_graph_labels,
        "get_graph_labels",
        "列出实体标签",
        "列出知识图谱中所有实体标签。",
        _READ,
    ),
    ToolSpec(
        tool_get_popular_labels,
        "get_popular_labels",
        "热门实体标签",
        "列出最常见的实体标签。",
        _READ,
    ),
    ToolSpec(tool_search_labels, "search_labels", "搜索实体标签", "按关键词搜索实体标签。", _READ),
    ToolSpec(
        tool_check_entity_exists,
        "check_entity_exists",
        "检查实体存在",
        "检查实体是否存在于知识图谱。",
        _READ,
    ),
    ToolSpec(
        tool_get_pipeline_status,
        "get_pipeline_status",
        "流水线状态",
        "查看文档处理流水线状态。",
        _READ,
    ),
    ToolSpec(
        tool_get_document_status_counts,
        "get_document_status_counts",
        "文档状态统计",
        "统计各状态文档数量。",
        _READ,
    ),
    ToolSpec(
        tool_get_health, "get_health", "上游健康状态", "获取上游 LightRAG 实例健康状态。", _READ
    ),
    ToolSpec(tool_query_stream, "query_stream", "流式查询", "流式语义检索（本期不注册）。", _WRITE),
    ToolSpec(tool_insert_text, "insert_text", "插入文本", "插入纯文本到知识库。", _WRITE),
    ToolSpec(tool_insert_texts, "insert_texts", "批量插入文本", "批量插入文本到知识库。", _WRITE),
    ToolSpec(
        tool_upload_document, "upload_document", "上传文档", "上传本地文件到 LightRAG。", _WRITE
    ),
    ToolSpec(
        tool_scan_documents, "scan_documents", "扫描导入", "扫描 input 目录触发导入。", _WRITE
    ),
    ToolSpec(tool_delete_document, "delete_document", "删除文档", "按 id 删除文档。", _WRITE),
    ToolSpec(tool_clear_documents, "clear_documents", "清空文档", "清空所有文档。", _WRITE),
    ToolSpec(
        tool_reprocess_failed_documents,
        "reprocess_failed_documents",
        "重处理失败",
        "重新处理失败文档。",
        _WRITE,
    ),
    ToolSpec(tool_cancel_pipeline, "cancel_pipeline", "取消流水线", "取消当前流水线。", _WRITE),
    # 下面两个是只读端点，但因 V2 附录 B 的查询白名单固定 10 个，默认不注册；
    # 注解仍按真实语义标 read-only，避免"只读工具标 destructive"的自相矛盾。
    ToolSpec(tool_get_track_status, "get_track_status", "任务进度", "查询导入任务进度。", _READ),
    ToolSpec(
        tool_get_knowledge_graph, "get_knowledge_graph", "获取子图", "获取知识图谱子图。", _READ
    ),
    ToolSpec(tool_create_entity, "create_entity", "创建实体", "创建实体。", _WRITE),
    ToolSpec(tool_update_entity, "update_entity", "更新实体", "更新实体。", _WRITE),
    ToolSpec(tool_delete_entity, "delete_entity", "删除实体", "删除实体。", _WRITE),
    ToolSpec(tool_create_relation, "create_relation", "创建关系", "创建关系。", _WRITE),
    ToolSpec(tool_update_relation, "update_relation", "更新关系", "更新关系。", _WRITE),
    ToolSpec(tool_delete_relation, "delete_relation", "删除关系", "删除关系。", _WRITE),
    ToolSpec(tool_merge_entities, "merge_entities", "合并实体", "合并实体。", _WRITE),
    ToolSpec(tool_clear_cache, "clear_cache", "清空缓存", "清空查询缓存。", _WRITE),
]


def register_tools(mcp_server: Any, enabled: set[str]) -> list[str]:
    """按白名单注册工具，返回实际注册的名字。

    这是工具启用的唯一硬边界：只有 enabled 里的名字才调用 add_tool，
    写工具根本不进 tools/list，直接 tools/call 也返回 not found。
    """
    registered: list[str] = []
    for spec in ALL_TOOLS:
        if spec.name in enabled:
            mcp_server.add_tool(
                spec.fn,
                name=spec.name,
                title=spec.title,
                description=spec.description,
                annotations=spec.annotations,
            )
            registered.append(spec.name)
    return registered
