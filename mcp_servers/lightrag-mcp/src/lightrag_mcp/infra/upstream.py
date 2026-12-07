"""Typed HTTP calls to the LightRAG REST API.

每个函数对应 V2 附录 A 的一个工具端点，路径/方法/参数名均依据本地实例
OpenAPI version 0357 逐条核实，不臆造字段。所有请求共用 runtime 里的
AsyncClient（连接池 + 统一超时 + verify_ssl 可配置）。

错误契约（V2 §5.3）：
- 2xx：返回解析后的 JSON（或 None）；
- 4xx/5xx/网络错误：抛 UpstreamError，带 status/detail，由工具层转成
  is_error=True 的可解释文本，不暴露堆栈。
"""

from __future__ import annotations

import logging
from typing import Any

import httpx

logger = logging.getLogger(__name__)


class UpstreamError(Exception):
    """上游不可用或请求非法。status=None 表示网络层错误。"""

    def __init__(self, message: str, *, status: int | None = None, detail: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.detail = detail

    def explain(self) -> str:
        if self.status is None:
            return f"LightRAG 上游不可达：{self}"
        if self.status in (400, 422):
            return f"LightRAG 请求无效（HTTP {self.status}）：{self.detail or self}"
        return f"LightRAG 服务异常（HTTP {self.status}），请稍后重试或检查上游状态。"


async def request(
    client: httpx.AsyncClient,
    method: str,
    path: str,
    *,
    json_body: dict[str, Any] | None = None,
    params: dict[str, Any] | None = None,
    files: dict[str, Any] | None = None,
) -> Any:
    """统一请求入口：发请求、判状态、解析 JSON。"""
    # 剔除 None，避免把可选参数当 null 发给上游（部分端点会 422）
    clean_params = {k: v for k, v in (params or {}).items() if v is not None}
    clean_json = (
        {k: v for k, v in (json_body or {}).items() if v is not None} if json_body else None
    )
    try:
        response = await client.request(
            method,
            path,
            json=clean_json,
            params=clean_params or None,
            files=files,
        )
    except httpx.HTTPError as exc:
        logger.warning("upstream %s %s failed: %s", method, path, type(exc).__name__)
        raise UpstreamError(f"{method} {path}: {type(exc).__name__}") from exc

    if response.status_code < 200 or response.status_code >= 300:
        detail = ""
        try:
            body = response.json()
            detail = str(body.get("detail", body))[:500]
        except ValueError:
            detail = response.text[:200]
        raise UpstreamError(
            f"{method} {path} -> {response.status_code}",
            status=response.status_code,
            detail=detail,
        )

    if response.status_code == 204 or not response.content:
        return None
    try:
        return response.json()
    except ValueError:
        return {"text": response.text}


# ── 查询类（查询 3 + 状态 6 + 标签 3 + 实体存在 1） ──────────────────


async def query(client: httpx.AsyncClient, body: dict[str, Any]) -> Any:
    return await request(client, "POST", "/query", json_body=body)


async def query_data(client: httpx.AsyncClient, body: dict[str, Any]) -> Any:
    return await request(client, "POST", "/query/data", json_body=body)


async def get_documents_paginated(client: httpx.AsyncClient, params: dict[str, Any]) -> Any:
    return await request(client, "POST", "/documents/paginated", json_body=params)


async def get_graph_labels(client: httpx.AsyncClient) -> Any:
    return await request(client, "GET", "/graph/label/list")


async def get_popular_labels(client: httpx.AsyncClient, limit: int | None) -> Any:
    return await request(client, "GET", "/graph/label/popular", params={"limit": limit})


async def search_labels(client: httpx.AsyncClient, q: str, limit: int | None) -> Any:
    return await request(client, "GET", "/graph/label/search", params={"q": q, "limit": limit})


async def check_entity_exists(client: httpx.AsyncClient, name: str) -> Any:
    return await request(client, "GET", "/graph/entity/exists", params={"name": name})


async def get_pipeline_status(client: httpx.AsyncClient) -> Any:
    return await request(client, "GET", "/documents/pipeline_status")


async def get_document_status_counts(client: httpx.AsyncClient) -> Any:
    return await request(client, "GET", "/documents/status_counts")


async def get_health(client: httpx.AsyncClient) -> Any:
    return await request(client, "GET", "/health")


# ── 写类（全量实现，但默认不注册；仅未来需要时加白名单启用） ────────


async def query_stream(client: httpx.AsyncClient, body: dict[str, Any]) -> Any:
    return await request(client, "POST", "/query/stream", json_body=body)


async def insert_text(client: httpx.AsyncClient, body: dict[str, Any]) -> Any:
    return await request(client, "POST", "/documents/text", json_body=body)


async def insert_texts(client: httpx.AsyncClient, body: dict[str, Any]) -> Any:
    return await request(client, "POST", "/documents/texts", json_body=body)


async def upload_document(client: httpx.AsyncClient, file_tuple: tuple) -> Any:
    return await request(client, "POST", "/documents/upload", files={"file": file_tuple})


async def scan_documents(client: httpx.AsyncClient) -> Any:
    return await request(client, "POST", "/documents/scan")


async def delete_document(client: httpx.AsyncClient, body: dict[str, Any]) -> Any:
    return await request(client, "DELETE", "/documents/delete_document", json_body=body)


async def clear_documents(
    client: httpx.AsyncClient, delete_parsed_files: bool | None, clear_llm_cache: bool | None
) -> Any:
    return await request(
        client,
        "DELETE",
        "/documents",
        params={"delete_parsed_files": delete_parsed_files, "clear_llm_cache": clear_llm_cache},
    )


async def reprocess_failed_documents(client: httpx.AsyncClient) -> Any:
    return await request(client, "POST", "/documents/reprocess_failed")


async def cancel_pipeline(client: httpx.AsyncClient) -> Any:
    return await request(client, "POST", "/documents/cancel_pipeline")


async def get_track_status(client: httpx.AsyncClient, track_id: str) -> Any:
    return await request(client, "GET", f"/documents/track_status/{track_id}")


async def get_knowledge_graph(
    client: httpx.AsyncClient, label: str, max_depth: int | None, max_nodes: int | None
) -> Any:
    return await request(
        client,
        "GET",
        "/graphs",
        params={"label": label, "max_depth": max_depth, "max_nodes": max_nodes},
    )


async def create_entity(client: httpx.AsyncClient, body: dict[str, Any]) -> Any:
    return await request(client, "POST", "/graph/entity/create", json_body=body)


async def update_entity(client: httpx.AsyncClient, body: dict[str, Any]) -> Any:
    return await request(client, "POST", "/graph/entity/edit", json_body=body)


async def delete_entity(client: httpx.AsyncClient, entity_name: str) -> Any:
    return await request(
        client, "DELETE", "/graph/entity/delete", json_body={"entity_name": entity_name}
    )


async def create_relation(client: httpx.AsyncClient, body: dict[str, Any]) -> Any:
    return await request(client, "POST", "/graph/relation/create", json_body=body)


async def update_relation(client: httpx.AsyncClient, body: dict[str, Any]) -> Any:
    return await request(client, "POST", "/graph/relation/edit", json_body=body)


async def delete_relation(client: httpx.AsyncClient, source_entity: str, target_entity: str) -> Any:
    return await request(
        client,
        "DELETE",
        "/graph/relation/delete",
        json_body={"source_entity": source_entity, "target_entity": target_entity},
    )


async def merge_entities(client: httpx.AsyncClient, body: dict[str, Any]) -> Any:
    return await request(client, "POST", "/graph/entities/merge", json_body=body)


async def clear_cache(client: httpx.AsyncClient, cache_type: str | None) -> Any:
    return await request(
        client, "DELETE", "/documents/query_cache", params={"cache_type": cache_type}
    )
