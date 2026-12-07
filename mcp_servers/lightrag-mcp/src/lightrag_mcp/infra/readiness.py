"""Readiness probe for the upstream LightRAG instance.

按 V2 §5.2 的意图（挡住"假健康"）实现，但依据本地实例 2026-12-07 实测的真实
契约做了两处校正，不照抄方案的假设：

1. 方案写"探 POST /query/data（不调 LLM，快）"。实测该端点固定 60s 超时返回
   500（上游 LLM/embedding 指向 api.openai.com 且失败），不能作为快速探针。
   故 readiness 只探 GET /health（<1s），从 health 的队列状态判断上游是否
   真正可用，与 §5.2 的 docker healthcheck 语义一致。

2. 方案写检查"worker_count>0 && initialized && embedding failed_total==0"。
   真实 /health 是嵌套结构：
     llm_queue_status.query.{worker_count,initialized,failed_total}
     embedding_queue_status.{worker_count,initialized,failed_total}
   且可用判据是"query 队列已初始化且有 worker"与"embedding 失败数为 0"。

另增数据不出域守卫（V2 §7.1）：LLM/embedding 绑定主机必须在白名单（本地），
公网绑定（如 api.openai.com）判定为不就绪，避免数据出域。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from urllib.parse import urlparse

import httpx

from ..config import Settings

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ReadinessVerdict:
    ready: bool
    detail: str
    # 只放布尔与计数，不放上游 URL / model / key 等敏感配置
    checks: dict[str, bool | int]


def _host_of(url: str | None) -> str:
    if not url:
        return ""
    parsed = urlparse(url if "://" in url else f"//{url}")
    return (parsed.hostname or "").lower()


def _queue_is_ready(queue: object) -> bool:
    if not isinstance(queue, dict):
        return False
    return (
        bool(queue.get("initialized")) is True
        and isinstance(queue.get("worker_count"), int)
        and queue["worker_count"] > 0
        and isinstance(queue.get("failed_total"), int)
        and queue["failed_total"] == 0
    )


def evaluate_health(payload: object, settings: Settings) -> ReadinessVerdict:
    """Pure function: judge an upstream /health payload. Unit-testable, no IO."""
    if not isinstance(payload, dict):
        return ReadinessVerdict(False, "upstream /health returned non-object", {"payload_shape": 0})

    checks: dict[str, bool | int] = {}
    reasons: list[str] = []

    status_ok = payload.get("status") == "healthy"
    checks["upstream_status_ok"] = status_ok
    if not status_ok:
        reasons.append(f"upstream status={payload.get('status')!r}")

    llm_queues = payload.get("llm_queue_status")
    query_queue = llm_queues.get("query") if isinstance(llm_queues, dict) else None
    query_ready = _queue_is_ready(query_queue)
    checks["query_queue_ready"] = query_ready
    if not query_ready:
        q = query_queue if isinstance(query_queue, dict) else {}
        checks["query_worker_count"] = q.get("worker_count", -1)
        checks["query_failed_total"] = q.get("failed_total", -1)
        reasons.append("query LLM queue not ready")

    embedding_queue = payload.get("embedding_queue_status")
    embedding_ready = _queue_is_ready(embedding_queue)
    checks["embedding_queue_ready"] = embedding_ready
    if not embedding_ready:
        e = embedding_queue if isinstance(embedding_queue, dict) else {}
        checks["embedding_worker_count"] = e.get("worker_count", -1)
        checks["embedding_failed_total"] = e.get("failed_total", -1)
        reasons.append("embedding queue not ready")

    # 数据不出域：LLM 与 embedding 绑定主机必须在本地白名单
    config = payload.get("configuration")
    config = config if isinstance(config, dict) else {}
    llm_host = _host_of(config.get("llm_binding_host"))
    embedding_host = _host_of(config.get("embedding_binding_host"))
    allowlist = {h.lower() for h in settings.allowed_binding_host_list}
    bindings_local = (
        bool(llm_host)
        and bool(embedding_host)
        and llm_host in allowlist
        and embedding_host in allowlist
    )
    checks["bindings_local"] = bindings_local
    if not bindings_local:
        # 只输出"是否本地"布尔，不回显具体主机名（避免泄漏上游配置）
        reasons.append("upstream LLM/embedding binding is not local (data-egress guard)")

    ready = all((status_ok, query_ready, embedding_ready, bindings_local))
    return ReadinessVerdict(
        ready=ready,
        detail="ready" if ready else "; ".join(reasons),
        checks=checks,
    )


async def probe(client: httpx.AsyncClient, settings: Settings) -> ReadinessVerdict:
    """Perform GET /health with a short timeout and evaluate it."""
    try:
        response = await client.get("/health", timeout=settings.readiness_timeout_s)
    except httpx.HTTPError as exc:
        logger.warning("readiness: upstream /health unreachable: %s", type(exc).__name__)
        return ReadinessVerdict(False, "upstream /health unreachable", {"upstream_reachable": 0})
    if response.status_code != 200:
        return ReadinessVerdict(
            False, f"upstream /health status={response.status_code}", {"upstream_reachable": 0}
        )
    try:
        payload = response.json()
    except ValueError:
        return ReadinessVerdict(False, "upstream /health returned invalid JSON", {"json_ok": 0})

    verdict = evaluate_health(payload, settings)
    checks = {"upstream_reachable": 1, **verdict.checks}
    return ReadinessVerdict(verdict.ready, verdict.detail, checks)
