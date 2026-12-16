"""``GET /documents/by-source``：我的文件 → 文稿实体的反查契约。

覆盖三件事：同路径多份取最新 active、归档文稿不返回、无匹配返回 404。
路由声明顺序也由本文件兜住——若 ``/{doc_id}`` 抢在 ``by-source`` 前面注册，
请求会被当成 docId 解析成 422 而不是 200。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from prismclaw.app.auth.auth import get_current_user
from prismclaw.app.web.routers import documents
from prismclaw.engine.document.store import DocumentStore
from prismclaw.schema.document import PrismDoc

SESSION = "web:tester:default:s:bysource"
SOURCE = "出院小结.pdoc"


def _doc(
    doc_id: str,
    *,
    state: str = "active",
    source: str | None = SOURCE,
    updated: str,
) -> PrismDoc:
    return PrismDoc(
        id=doc_id,
        sessionId=SESSION,
        ownerUserId="tester",
        workspaceId="default",
        title="出院小结",
        fileName="出院小结.docx",
        sourcePath=source,
        headRevision=1,
        headContentHash="hash",
        createdAt="2026-12-01T00:00:00Z",
        updatedAt=updated,
        messageId="m1",
        state=state,  # type: ignore[arg-type]
    )


@pytest.fixture()
def docs_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "documents"
    root.mkdir()
    for meta in (
        _doc("doc_old", updated="2026-12-01T00:00:00Z"),
        _doc("doc_new", updated="2026-12-08T00:00:00Z"),
        _doc("doc_gone", state="deleted", updated="2026-12-09T00:00:00Z"),
        _doc("doc_other", state="deleted", source="别的文件.pdoc", updated="2026-12-09T00:00:00Z"),
    ):
        DocumentStore(root / meta.id).write_meta(meta)

    async def fake_docs_root(**kwargs: object) -> tuple[Path, str]:
        return root, "default"

    monkeypatch.setattr(documents, "_docs_root", fake_docs_root)
    return root


@pytest.fixture()
def client(docs_root: Path) -> TestClient:
    app = FastAPI()
    app.include_router(documents.documents_router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: "tester"
    return TestClient(app, raise_server_exceptions=False)


def test_returns_latest_active_document_for_source(client: TestClient) -> None:
    res = client.get(f"/api/sessions/{SESSION}/documents/by-source", params={"path": SOURCE})
    assert res.status_code == 200
    assert res.json()["doc"]["id"] == "doc_new"


def test_archived_or_deleted_document_is_not_returned(client: TestClient) -> None:
    res = client.get(
        f"/api/sessions/{SESSION}/documents/by-source",
        params={"path": "别的文件.pdoc"},
    )
    # doc_other 的 state 是 deleted，索引里只剩它 → 404
    assert res.status_code == 404
    assert res.json()["detail"]["code"] == "DOC_NOT_FOUND"


def test_unknown_source_returns_404(client: TestClient) -> None:
    res = client.get(f"/api/sessions/{SESSION}/documents/by-source", params={"path": "不存在.pdoc"})
    assert res.status_code == 404
    assert res.json()["detail"]["code"] == "DOC_NOT_FOUND"


def test_same_second_prefers_later_fraction(client: TestClient, docs_root: Path) -> None:
    """同一秒内两份：微秒为 0 的 isoformat 会省掉小数段。

    按字符串比大小 "…:00Z" > "…:00.5Z"，会错选整秒那份；本用例锁住解析后比较。
    """
    source = "同日两份.pdoc"
    for meta in (
        _doc("doc_frac", source=source, updated="2026-12-08T12:00:00.500000Z"),
        _doc("doc_whole", source=source, updated="2026-12-08T12:00:00Z"),
    ):
        DocumentStore(docs_root / meta.id).write_meta(meta)

    res = client.get(f"/api/sessions/{SESSION}/documents/by-source", params={"path": source})
    assert res.status_code == 200
    assert res.json()["doc"]["id"] == "doc_frac"
