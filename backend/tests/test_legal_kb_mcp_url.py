"""法律知识库 MCP 地址：与核心 Agent 共用 mcp.json 单源，配置缺失 fail-fast。

背景：域曾经自己硬编码 ``http://127.0.0.1:9003/mcp`` 并读独立的
``LEGAL_KB_MCP_URL``。配置单源化把 ``mcp.json`` 改成容器服务名后，
域这条链路没跟上，app 容器内连自己的 9003 被拒，页面整页显示「服务未就绪」。
这里锁死「只读 mcp.json、绝不回退到本地地址」的契约。
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import httpx2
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


class _FakeSession:
    def __init__(
        self, *, initialize_error: Exception | None = None, result: object = None
    ) -> None:
        self.initialize_error = initialize_error
        self.result = result

    async def __aenter__(self) -> _FakeSession:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def initialize(self) -> None:
        if self.initialize_error is not None:
            raise self.initialize_error

    async def call_tool(self, *_args: object) -> object:
        return self.result


def _install_fake_mcp(
    monkeypatch: pytest.MonkeyPatch, session: _FakeSession
) -> None:
    @asynccontextmanager
    async def _stream(
        *_args: object, **_kwargs: object
    ) -> AsyncIterator[tuple[object, object]]:
        yield object(), object()

    monkeypatch.setattr(ks, "mcp_url", lambda: "http://law/mcp")
    monkeypatch.setattr(ks, "streamable_http_client", _stream)
    monkeypatch.setattr(ks, "ClientSession", lambda *_args: session)


def test_unstructured_tool_error_is_not_guessed_from_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _Result:
        is_error = True
        structured_content = None
        content = [SimpleNamespace(text="That path is too long for this tool.")]

    _install_fake_mcp(monkeypatch, _FakeSession(result=_Result()))

    with pytest.raises(ks.KbToolError) as exc_info:
        asyncio.run(ks._call_tool("read_law", {"path": "x"}, 1))

    assert exc_info.value.status == "upstream_error"


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (httpx2.ReadTimeout("read timeout"), TimeoutError),
        (httpx2.WriteTimeout("write timeout"), TimeoutError),
        (httpx2.ReadError("read failed"), ks.KbUnavailableError),
        (httpx2.RemoteProtocolError("protocol failed"), ks.KbUnavailableError),
    ],
)
def test_httpx_transport_errors_are_classified_by_type(
    monkeypatch: pytest.MonkeyPatch, error: Exception, expected: type[Exception]
) -> None:
    _install_fake_mcp(monkeypatch, _FakeSession(initialize_error=error))

    with pytest.raises(expected):
        asyncio.run(ks._call_tool("read_law", {"path": "x"}, 1))


@pytest.mark.parametrize(
    ("status", "http_code"),
    [
        ("act_not_found", 404),
        ("article_not_found", 404),
        ("ambiguous_act", 409),
        ("ambiguous_article", 409),
        ("invalid_argument", 422),
        ("act_required", 422),
        ("whole_act", 422),
        ("timeout", 504),
        ("unavailable", 503),
    ],
)
def test_document_citation_errors_map_to_http_status(
    monkeypatch: pytest.MonkeyPatch, status: str, http_code: int
) -> None:
    resolution = {
        "status": status,
        "candidates": ["china/national/acts/法律/民法典/第0585条.md"],
    }

    async def _read_law(_path: str, *, offset: int = 0) -> dict:
        raise ks.KbToolError(
            "resolution failed",
            status=status,
            candidates=resolution["candidates"],
            resolution=resolution,
        )

    monkeypatch.setattr(knowledge_api, "read_law", _read_law)

    with pytest.raises(Exception) as exc_info:
        asyncio.run(knowledge_api.get_document(path="民法典585", user_id="probe"))

    assert exc_info.value.status_code == http_code
    detail = exc_info.value.detail
    assert detail["code"] == status
    assert detail["candidates"] == resolution["candidates"]
    assert detail["resolution"] == resolution


def test_document_read_success_without_text_is_not_rewritten_as_not_found(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = {
        "path": "china/national/acts/法律/民法典/第0585条.md",
        "text": None,
        "in_force": False,
        "why": "not in force on this date",
    }

    async def _read_law(_path: str, *, offset: int = 0) -> dict:
        return payload

    monkeypatch.setattr(knowledge_api, "read_law", _read_law)

    result = asyncio.run(
        knowledge_api.get_document(path="民法典585", user_id="probe")
    )

    assert result["text"] == ""
    assert result["why"] == "not in force on this date"
    assert result["in_force"] is False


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
