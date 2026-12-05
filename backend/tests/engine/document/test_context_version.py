"""V2 §7.2：<document-context> 版本断言标注与最新 HEAD 口径。"""

from __future__ import annotations

from prismclaw.engine.document import (
    build_document_context,
    build_document_context_unavailable,
    create_document,
)
from prismclaw.engine.document.markdown import markdown_to_nodes
from prismclaw.infra.workspace_paths import DOCUMENTS_DIR_NAME, session_dir_in


def _session_doc(tmp_path):
    workspace_root = tmp_path / "ws"
    session_id = "s1"
    docs_root = session_dir_in(workspace_root, session_id) / DOCUMENTS_DIR_NAME
    content, _ = markdown_to_nodes("# 标题\n\n联系电话：1111")
    _store, meta, _result, _envelope = create_document(
        docs_root,
        session_id=session_id,
        owner_user_id="u1",
        workspace_id="w1",
        title="起诉状",
        message_id="m1",
        content=content,
    )
    return workspace_root, session_id, meta


def test_document_context_current_assertion(tmp_path):
    workspace_root, session_id, meta = _session_doc(tmp_path)
    ctx = build_document_context(
        workspace_root=workspace_root,
        session_id=session_id,
        doc_id=meta.id,
        user_id="u1",
        client_revision=meta.headRevision,
        client_hash=meta.headContentHash,
    )
    assert ctx is not None
    assert 'versionStatus="current"' in ctx
    assert f'clientRevision="{meta.headRevision}"' in ctx
    assert "联系电话：1111" in ctx


def test_document_context_stale_assertion_still_uses_head(tmp_path):
    workspace_root, session_id, meta = _session_doc(tmp_path)
    ctx = build_document_context(
        workspace_root=workspace_root,
        session_id=session_id,
        doc_id=meta.id,
        user_id="u1",
        client_revision=meta.headRevision - 1,
        client_hash="stale-hash",
    )
    assert ctx is not None
    assert 'versionStatus="stale-client"' in ctx
    assert f'clientRevision="{meta.headRevision - 1}"' in ctx
    assert "联系电话：1111" in ctx


def test_document_context_without_assertion_keeps_legacy_behaviour(tmp_path):
    workspace_root, session_id, meta = _session_doc(tmp_path)
    ctx = build_document_context(
        workspace_root=workspace_root,
        session_id=session_id,
        doc_id=meta.id,
        user_id="u1",
    )
    assert ctx is not None
    assert 'versionStatus="current"' in ctx
    assert "clientRevision" not in ctx


def test_document_context_unavailable_uses_expired_code():
    ctx = build_document_context_unavailable('doc_"><script>')
    assert 'code="DOC_CONTEXT_EXPIRED"' in ctx
    assert '&quot;' in ctx and '<script>' not in ctx
    assert ".pdoc" in ctx and "document.patch" not in ctx
