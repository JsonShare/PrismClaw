"""法律知识库 MCP 地址：与核心 Agent 共用 mcp.json 单源，配置缺失 fail-fast。

背景：域曾经自己硬编码 ``http://127.0.0.1:9003/mcp`` 并读独立的
``LEGAL_KB_MCP_URL``。配置单源化把 ``mcp.json`` 改成容器服务名后，
域这条链路没跟上，app 容器内连自己的 9003 被拒，页面整页显示「服务未就绪」。
这里锁死「只读 mcp.json、绝不回退到本地地址」的契约。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from prismclaw.infra import paths as paths_mod
from subpackages.legal.api import knowledge as knowledge_api
from subpackages.legal.services import knowledge_service as ks


@pytest.fixture()
def config_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    (tmp_path / "backend" / "configs").mkdir(parents=True)
    monkeypatch.setattr(paths_mod, "resolve_project_root", lambda: tmp_path)
    return tmp_path


def _write(root: Path, payload: object) -> None:
    (root / "backend" / "configs" / "mcp.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8"
    )


def test_mcp_url_reads_shared_connector_config(config_root: Path) -> None:
    _write(config_root, {"connectors": {"china-law-mcp": {"url": "http://china-law-mcp:9003/mcp"}}})
    assert ks.mcp_url() == "http://china-law-mcp:9003/mcp"


def test_mcp_url_keeps_local_address_for_local_dev(config_root: Path) -> None:
    """本地开发的 mcp.json 仍是 127.0.0.1，容器由 deploy 覆盖挂载切换服务名。"""
    _write(config_root, {"connectors": {"china-law-mcp": {"url": "  http://127.0.0.1:9003/mcp  "}}})
    assert ks.mcp_url() == "http://127.0.0.1:9003/mcp"


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"connectors": {}},
        {"connectors": {"china-law-mcp": {}}},
        {"connectors": {"china-law-mcp": {"url": ""}}},
        {"connectors": {"china-law-mcp": {"url": None}}},
        {"connectors": {"china-law-mcp": {"url": 9003}}},
    ],
)
def test_mcp_url_fails_fast_on_invalid_config(config_root: Path, payload: object) -> None:
    _write(config_root, payload)
    with pytest.raises(RuntimeError, match="法律 MCP 地址"):
        ks.mcp_url()


def test_mcp_url_fails_fast_on_missing_or_broken_file(config_root: Path) -> None:
    cfg = config_root / "backend" / "configs" / "mcp.json"
    with pytest.raises(RuntimeError, match="法律 MCP 地址"):
        ks.mcp_url()
    cfg.write_text("{not json", encoding="utf-8")
    with pytest.raises(RuntimeError, match="法律 MCP 地址"):
        ks.mcp_url()


@pytest.mark.parametrize("endpoint", ["kb_health", "kb_stats"])
def test_probe_endpoints_degrade_to_unavailable_on_config_error(
    monkeypatch: pytest.MonkeyPatch, endpoint: str
) -> None:
    """配置错误也要回结构化状态，而不是把探活端点打成 500。"""

    def _boom() -> str:
        raise RuntimeError("配置缺失")

    monkeypatch.setattr(knowledge_api, "mcp_url", _boom)
    result = asyncio.run(getattr(knowledge_api, endpoint)(user_id="probe"))
    assert result == {"available": False}
