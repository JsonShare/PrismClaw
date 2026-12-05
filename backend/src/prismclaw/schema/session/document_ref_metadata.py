"""PrismDoc ↔ assistant 消息绑定（§5.2 / P3-02）。

GET /api/sessions/{id}/messages 从 DOCUMENT_REF CustomEntry 回填 document_refs，
前端据此还原「哪条消息产出了哪份文稿」。写入点只有这里。
"""

from __future__ import annotations

import logging

from prismclaw.schema.document import DOCUMENT_REF_CUSTOM_TYPE
from prismclaw.schema.session.event_logger import SessionEventLogger
from prismclaw.schema.session.types import CustomEntry, generate_entry_id, now_iso
from prismclaw.schema.storage.storage_types import SessionStore

logger = logging.getLogger(__name__)
_event_logger = SessionEventLogger()


async def persist_document_ref_metadata(
    session_store: SessionStore | None,
    *,
    session_id: str,
    message_id: str,
    doc_id: str,
    revision: int,
    batch_id: str,
) -> None:
    """把一份文稿绑定到某条 assistant 消息（幂等于空输入 / 坏会话）。"""
    if session_store is None or not message_id or not doc_id:
        return
    try:
        tree = await session_store.load(session_id)
    except Exception:
        logger.warning("web.document_ref.persist.load_failed", exc_info=True)
        return
    if tree is None or message_id not in tree.entries:
        return
    entry = CustomEntry(
        id=generate_entry_id(tree.all_entry_ids()),
        parent_id=tree.leaf_id,
        timestamp=now_iso(),
        custom_type=DOCUMENT_REF_CUSTOM_TYPE,
        data={
            "doc_id": doc_id,
            "revision": revision,
            "message_id": message_id,
            "batch_id": batch_id,
        },
    )
    try:
        event = _event_logger.entry_updated(session_id, entry, leaf_id=entry.id)
        await session_store.commit_events([event])
    except Exception:
        logger.warning("web.document_ref.persist.append_failed", exc_info=True)
