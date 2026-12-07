"""PrismDoc 导出 HTTP 契约：降级响应头、422 内容错误与校验失败。"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from prismclaw.app.auth.auth import get_current_user
from prismclaw.app.web.routers import documents
from prismclaw.engine.document.export.model import UnsupportedContentError
from prismclaw.engine.document.export.verify import VerificationError

SESSION = "web:tester:default:s:export"
DOC_ID = "doc_export"


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    app = FastAPI()
    app.include_router(documents.documents_router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: "tester"

    async def docs_root(**kwargs):
        return tmp_path / "docs", "default"

    store = Mock()
    store.read_meta.return_value = SimpleNamespace(id=DOC_ID, title="测试文稿")
    store.read_content.return_value = {"type": "doc", "content": []}
    monkeypatch.setattr(documents, "_docs_root", docs_root)
    monkeypatch.setattr(documents, "_store", lambda root, doc_id: store)
    return TestClient(app, raise_server_exceptions=False)


def _post(client: TestClient):
    return client.post(
        f"/api/sessions/{SESSION}/documents/{DOC_ID}/export",
        json={"format": "docx", "theme": "light"},
    )


def test_export_response_exposes_degradation_header(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(documents, "to_docx", lambda content, theme: (b"PK-docx", ["image"]))
    response = _post(client)
    assert response.status_code == 200
    assert response.content == b"PK-docx"
    assert response.headers["x-prismdoc-export-degraded"] == "image"
    assert response.headers["content-disposition"].startswith("attachment;")


def test_export_without_degradation_has_no_header(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(documents, "to_docx", lambda content, theme: (b"PK-docx", []))
    response = _post(client)
    assert response.status_code == 200
    assert "x-prismdoc-export-degraded" not in response.headers


def test_unsupported_content_is_422_not_silent_degradation(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
):
    def reject(content, theme):
        raise UnsupportedContentError("unsupported block: 'video'")

    monkeypatch.setattr(documents, "to_docx", reject)
    response = _post(client)
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "EXPORT_UNSUPPORTED_CONTENT"


def test_verification_failure_is_not_a_successful_download(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
):
    def reject(content, theme):
        raise VerificationError("/body/p[1]: missing paragraph")

    monkeypatch.setattr(documents, "to_docx", reject)
    response = _post(client)
    assert response.status_code == 500
    assert response.content[:2] != b"PK"
