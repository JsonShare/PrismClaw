from __future__ import annotations

import httpx
import pytest

from lightrag_mcp.config import Settings
from lightrag_mcp.infra.readiness import evaluate_health, probe


def _healthy_payload(**overrides):
    payload = {
        "status": "healthy",
        "llm_queue_status": {"query": {"worker_count": 4, "initialized": True, "failed_total": 0}},
        "embedding_queue_status": {"worker_count": 8, "initialized": True, "failed_total": 0},
        "configuration": {
            "llm_binding_host": "http://127.0.0.1:8000/v1",
            "embedding_binding_host": "http://localhost:11434/v1",
        },
    }
    payload.update(overrides)
    return payload


def test_healthy_payload_is_ready():
    verdict = evaluate_health(_healthy_payload(), Settings())
    assert verdict.ready is True
    assert verdict.detail == "ready"


def test_query_queue_not_initialized_is_unready():
    payload = _healthy_payload()
    payload["llm_queue_status"]["query"] = {
        "worker_count": 0,
        "initialized": False,
        "failed_total": 0,
    }
    verdict = evaluate_health(payload, Settings())
    assert verdict.ready is False
    assert verdict.checks["query_queue_ready"] is False


def test_embedding_failures_are_unready():
    payload = _healthy_payload()
    payload["embedding_queue_status"]["failed_total"] = 4
    verdict = evaluate_health(payload, Settings())
    assert verdict.ready is False
    assert verdict.checks["embedding_queue_ready"] is False


def test_public_binding_is_unready_data_egress_guard():
    payload = _healthy_payload()
    payload["configuration"]["llm_binding_host"] = "https://api.openai.com/v1"
    verdict = evaluate_health(payload, Settings())
    assert verdict.ready is False
    assert verdict.checks["bindings_local"] is False
    assert "openai.com" not in verdict.detail  # 不泄漏上游主机名


def test_real_local_instance_shape_is_unready():
    """本地实例的真实 /health 形态：query 未初始化且 embedding 全失败。"""
    payload = {
        "status": "healthy",
        "llm_queue_status": {"query": {"worker_count": 0, "initialized": False, "failed_total": 0}},
        "embedding_queue_status": {"worker_count": 8, "initialized": True, "failed_total": 4},
        "configuration": {
            "llm_binding_host": "https://api.openai.com/v1",
            "embedding_binding_host": "https://api.openai.com/v1",
        },
    }
    verdict = evaluate_health(payload, Settings())
    assert verdict.ready is False


@pytest.mark.asyncio
async def test_probe_uses_health_endpoint_only():
    """readiness 只探 GET /health，不探 /query/data（实测 60s 超时）。"""
    seen = []

    def handler(request):
        seen.append(request.url.path)
        return httpx.Response(200, json=_healthy_payload())

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport, base_url="http://mock") as client:
        verdict = await probe(client, Settings())
    assert verdict.ready is True
    assert seen == ["/health"]
