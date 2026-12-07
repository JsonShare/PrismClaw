"""Shared async HTTP client for the upstream LightRAG instance.

A single ``httpx.AsyncClient`` is created at transport startup (ASGI lifespan
or MCP stdio server lifespan) and reused by every tool call, so TCP connections
to the upstream are pooled. Calling a tool before startup is a programming
error and fails fast.
"""

from __future__ import annotations

import httpx

from ..config import Settings

_client: httpx.AsyncClient | None = None


def init_state(settings: Settings) -> httpx.AsyncClient:
    """Create (or return) the shared client. Idempotent."""
    global _client
    if _client is None or _client.is_closed:
        _client = httpx.AsyncClient(
            base_url=settings.upstream_base_url,
            verify=settings.verify_ssl,
            timeout=httpx.Timeout(
                connect=settings.connect_timeout_s,
                read=settings.call_timeout_s,
                write=settings.call_timeout_s,
                pool=settings.connect_timeout_s,
            ),
        )
    return _client


def get_client() -> httpx.AsyncClient:
    if _client is None or _client.is_closed:
        raise RuntimeError("runtime not initialized: startup must call init_state(settings)")
    return _client


async def close_state() -> None:
    global _client
    if _client is not None and not _client.is_closed:
        await _client.aclose()
    _client = None
