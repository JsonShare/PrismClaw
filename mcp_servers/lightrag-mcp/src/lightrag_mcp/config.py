"""Environment-driven configuration for the lightrag-mcp service.

All knobs are prefixed with ``LIGHTRAG_`` so the service stays self-contained
and shares no configuration files with the PrismClaw main app.

白名单 ``enabled_tools`` 是工具启用的唯一开关（env: LIGHTRAG_ENABLED_TOOLS）。
核心系统不感知该开关：未列入的工具根本不注册，tools/list 不可见，
直接 tools/call 也返回 not found（fail-closed）。
"""

from __future__ import annotations

from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

#: 服务自身的 .env（mcp_servers/lightrag-mcp/.env）。引擎从仓库根目录以
#: ``python -m lightrag_mcp`` 拉起进程，cwd 不是包目录，所以这里给绝对路径；
#: 进程 cwd 下的 .env 仍然生效并优先。
_PACKAGE_ENV = Path(__file__).resolve().parents[2] / ".env"

#: 默认只注册查询类工具（V2 §4）。写类工具代码全量实现，但不进白名单。
DEFAULT_ENABLED_TOOLS = (
    "query,query_data,get_documents_paginated,get_graph_labels,get_popular_labels,"
    "search_labels,check_entity_exists,get_pipeline_status,get_document_status_counts,get_health"
)


def _split_csv(raw: str) -> list[str]:
    return [part.strip() for part in raw.replace(",", "\n").splitlines() if part.strip()]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="LIGHTRAG_",
        env_file=(str(_PACKAGE_ENV), ".env"),
        env_file_encoding="utf-8",
        populate_by_name=True,
        extra="ignore",
    )

    # ── Auth (HTTP transport only; stdio ignores it) ──────────────────
    token: str = Field(
        default="",
        description="Shared static token required in Authorization header for HTTP requests.",
    )

    # ── Upstream LightRAG ─────────────────────────────────────────────
    upstream_base_url: str = Field(
        default="http://127.0.0.1:9621",
        description="Base URL of the LightRAG REST instance.",
    )
    verify_ssl: bool = Field(
        default=True,
        description="Verify upstream TLS certificate. Production default is True.",
    )
    connect_timeout_s: float = 20.0
    call_timeout_s: float = 180.0

    # ── Readiness ─────────────────────────────────────────────────────
    readiness_timeout_s: float = 5.0
    allowed_binding_hosts: str = Field(
        default="localhost,127.0.0.1,0.0.0.0,::1",
        description=(
            "Comma separated host allowlist for upstream LLM/embedding binding hosts. "
            "A public binding (e.g. api.openai.com) makes readiness fail (data-egress guard)."
        ),
    )

    # ── Tool governance: the single hard boundary ────────────────────
    enabled_tools: str = Field(
        default=DEFAULT_ENABLED_TOOLS,
        description=(
            "Comma separated tool names to register. Only these appear in tools/list; "
            "all other implemented tools are unreachable (fail-closed)."
        ),
    )

    # ── Observability ─────────────────────────────────────────────────
    log_level: str = "INFO"

    @property
    def enabled_tool_names(self) -> set[str]:
        return set(_split_csv(self.enabled_tools))

    @property
    def allowed_binding_host_list(self) -> list[str]:
        hosts = _split_csv(self.allowed_binding_hosts)
        return hosts or ["localhost", "127.0.0.1", "0.0.0.0", "::1"]
