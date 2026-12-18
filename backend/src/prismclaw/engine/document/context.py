"""PrismDoc → 对话的隐式/显式上下文注入（§5.3 / §16 / P3-05、P3-06）。

全程只读派生（I5）：读 meta / head / pending batch / quote 快照，产出注入文本；
交给既有 ``hook_context_injections`` 通道（SystemReminderProjection → 既有预算设施），
不另造 ContextBlock 构造链，也不回写真相源。
"""

from __future__ import annotations

import html
from pathlib import Path

from prismclaw.infra.workspace_paths import DOCUMENTS_DIR_NAME, session_dir_in
from prismclaw.schema.document import DocQuote, JSONNode, PrismDoc
from prismclaw.schema.shared.exceptions import DocumentError

from .markdown import doc_to_markdown, structure_summary
from .store import DOC_ID_RE, DocumentStore

__all__ = [
    "build_document_context",
    "build_document_context_unavailable",
    "build_quote_context",
    "find_quote_snapshot",
]


def _documents_root(workspace_root: Path, session_id: str) -> Path:
    return session_dir_in(workspace_root, session_id) / DOCUMENTS_DIR_NAME


def _verified_store(
    workspace_root: Path, session_id: str, doc_id: str, user_id: str | None
) -> tuple[DocumentStore, PrismDoc] | None:
    if not DOC_ID_RE.fullmatch(doc_id):
        return None
    store = DocumentStore(_documents_root(workspace_root, session_id) / doc_id)
    try:
        meta = store.read_meta()
    except DocumentError:
        return None
    if meta.sessionId != session_id or meta.state != "active":
        return None
    if user_id and meta.ownerUserId != user_id:
        return None
    return store, meta


def build_document_context(
    *,
    workspace_root: Path,
    session_id: str,
    doc_id: str,
    user_id: str | None = None,
    client_revision: int | None = None,
    client_hash: str | None = None,
) -> str | None:
    """整篇结构摘要 + 全文 Markdown（§5.3）；只读，预算截断交给既有通道。

    V2 §7.2：带客户端版本断言时显式标注 current / stale-client；
    正文始终使用服务端最新 HEAD，断言只影响标注，不拒绝读取。
    """
    opened = _verified_store(workspace_root, session_id, doc_id, user_id)
    if opened is None:
        return None
    store, meta = opened
    content = store.read_content()
    batch = store.pending_batch()
    status = batch.status if batch is not None else "confirmed"
    matches_revision = client_revision is None or client_revision == meta.headRevision
    matches_hash = client_hash is None or client_hash == meta.headContentHash
    version_status = "current" if matches_revision and matches_hash else "stale-client"
    attrs = [
        f'docId="{meta.id}"',
        f'revision="{meta.headRevision}"',
        f'hash="{meta.headContentHash}"',
        f'status="{status}"',
        f'versionStatus="{version_status}"',
    ]
    if client_revision is not None:
        attrs.append(f'clientRevision="{client_revision}"')
    return "\n".join(
        (
            f"<document-context {' '.join(attrs)}>",
            structure_summary(content),
            doc_to_markdown(content),
            "</document-context>",
        )
    )


def build_document_context_unavailable(doc_id: str) -> str:
    """V2 §7.2：文稿不可用时只注入提示，不注入正文、不回退到 .pdoc 留档。"""
    safe_id = html.escape(doc_id, quote=True)
    return "\n".join(
        (
            f'<document-context docId="{safe_id}" status="expired" code="DOC_CONTEXT_EXPIRED">',
            "文稿不可用（不存在、已软删或无权访问）；不要读取或重写 .pdoc 留档文件，"
            "也不要断言用户手改不存在或保存失败。请提示用户刷新右栏或重新生成文稿。",
            "</document-context>",
        )
    )


def _find_quote(
    workspace_root: Path,
    session_id: str,
    quote_id: str,
    user_id: str | None,
) -> tuple[PrismDoc, DocQuote, JSONNode] | None:
    """quoteId 不含 docId（§16.2），故在会话的 documents/ 下定位所属文稿并校验归属。"""
    if not DOC_ID_RE.fullmatch(quote_id):
        return None
    quote_glob = f"*/quotes/{quote_id}.json"
    for path in sorted(_documents_root(workspace_root, session_id).glob(quote_glob)):
        store = DocumentStore(path.parent.parent)
        found_quote = store.read_quote(quote_id)
        if found_quote is None:
            continue
        quote, snapshot = found_quote
        if quote is None or quote.sessionId != session_id:
            continue
        opened = _verified_store(workspace_root, session_id, quote.docId, user_id)
        if opened is None:
            continue
        return opened[1], quote, snapshot
    return None


def find_quote_snapshot(
    *,
    workspace_root: Path,
    session_id: str,
    quote_id: str,
    user_id: str | None,
) -> tuple[PrismDoc, DocQuote, JSONNode] | None:
    """按 quoteId 取「标记那一刻」的只读快照（供预览端点复用）。

    与 build_quote_context 共用同一个 _find_quote：会话归属、文稿 owner、
    快照存在性都在那里校验；这里只把已鉴权结果原样交给调用方，不回退到
    当前 HEAD，也不把正文塞进引用卡片。找不到返回 None（HTTP 层转 410）。
    """
    return _find_quote(workspace_root, session_id, quote_id, user_id)


def build_quote_context(
    *,
    workspace_root: Path,
    session_id: str,
    quote_ids: list[str],
    user_id: str | None = None,
) -> str | None:
    """按 quoteId 取标记时的只读快照，注入精确片段 + 版本漂移标注（§16.3 / C16）。"""
    blocks: list[str] = []
    for quote_id in dict.fromkeys(quote_ids):
        found = _find_quote(workspace_root, session_id, quote_id, user_id)
        if found is None:
            blocks.append(
                f'<document-quote quoteId="{quote_id}" expired="true">'
                "引用快照已过期或不属于本会话，请重新在文稿中标记段落（DOC_QUOTE_EXPIRED）。"
                "</document-quote>"
            )
            continue
        meta, quote, snapshot = found
        drift = meta.headRevision > quote.baseRevision
        note = (
            f"引用自 r{quote.baseRevision}，当前文档已更新至 r{meta.headRevision}"
            "；以下片段仍是标记时的内容"
            if drift
            else f"引用自 r{quote.baseRevision}（与当前 HEAD 一致）"
        )
        blocks.append(
            f'<document-quote quoteId="{quote.quoteId}" docId="{quote.docId}" '
            f'baseRevision="{quote.baseRevision}" currentRevision="{meta.headRevision}">'
            + note
            + "\n"
            + doc_to_markdown(snapshot)
            + "</document-quote>"
        )
    return "\n".join(blocks) if blocks else None
