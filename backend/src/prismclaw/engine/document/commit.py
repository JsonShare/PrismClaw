"""统一提交通道 ``commit()``（方案 §4，本次重构的心脏）。

所有 content 写入只有这一条路径：首轮 create、AI patch、用户手改、
Reject 的 revert 都是 actor / kind 不同，而不是独立写入分支。

九步中第 1 步（鉴权）由 REST 层在拿到 ``DocumentStore`` 之前完成；
第 8 步（emit）由 REST 层拿返回的 envelope 发帧 —— 内核不依赖 FastAPI，
也不依赖 WebSocket，便于纯单测覆盖 C2/C4/C5/C6。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from prismclaw.schema.document import (
    PRISMDOC_EXTENSION,
    CommitResult,
    DocEventActor,
    DocEventKind,
    DocumentEnvelope,
    JSONNode,
    PrismDoc,
    ReviewBatch,
)
from prismclaw.schema.shared.exceptions import DocumentError
from prismclaw.schema.shared.utils import content_hash, utc_now

from .apply import apply, validate_anchors
from .store import DocumentStore, new_batch_id, new_doc_id

__all__ = ["commit", "create_document", "open_batch", "confirm"]


def _envelope(meta: PrismDoc, event: dict[str, Any]) -> dict[str, Any]:
    return DocumentEnvelope(
        docId=meta.id,
        sessionId=meta.sessionId,
        messageId=event["messageId"],
        revision=event["seq"],
        baseRevision=event["baseRevision"],
        batchId=event.get("batchId"),
        contentHash=event["resultHash"],
        ts=event["ts"],
    ).model_dump(by_alias=True)


def commit(
    store: DocumentStore,
    *,
    base_revision: int,
    patches: list[dict[str, Any]],
    actor: DocEventActor,
    message_id: str,
    batch_id: str | None = None,
    kind: DocEventKind = "patch",
) -> tuple[CommitResult, dict[str, Any]]:
    """CAS 提交；返回 ``(CommitResult, DocumentEnvelope)``。"""
    with store.lock:
        meta = store.read_meta()
        if meta.state == "deleted":
            raise DocumentError("DOC_NOT_FOUND", 404, docId=meta.id)

        head = meta.headRevision
        if base_revision != head:
            raise DocumentError(
                "REVISION_CONFLICT",
                409,
                headRevision=head,
                headContentHash=meta.headContentHash,
                missedEvents=store.read_events(since=base_revision),
            )

        pending = store.pending_batch()
        if actor == "ai" and pending is not None and batch_id != pending.id:
            raise DocumentError("BATCH_ALREADY_OPEN", 409, openBatchId=pending.id)

        content = store.read_content()
        missing = validate_anchors(content, patches) if kind != "create" else []
        if missing:
            raise DocumentError("PATCH_ANCHOR_MISSING", 422, missingNodeIds=missing)

        new_content = apply(content, patches)
        result_hash = content_hash(new_content)
        seq = head + 1
        ts = utc_now()
        event: dict[str, Any] = {
            "seq": seq,
            "docId": meta.id,
            "sessionId": meta.sessionId,
            "messageId": message_id,
            "actor": actor,
            "baseRevision": base_revision,
            "patches": patches,
            "batchId": batch_id,
            "parentHash": meta.headContentHash,
            "resultHash": result_hash,
            "ts": ts,
            "kind": kind,
        }

        store.append_event(event)
        # 一个 pending 批次只登记本轮 AI 事件的 seq：Reject 据此求逆 patch。
        # 用户手改 / revert 不进 eventSeqs，否则 _user_touched 会把批次内的
        # 手改误判成「批次之后」，漏掉 USER_MODIFIED_AFTER_AI 冲突检测。
        if batch_id and actor == "ai":
            batch = store.read_batch(batch_id)
            if batch is not None and batch.status == "pending":
                batch.eventSeqs.append(seq)
                store.write_batch(batch)
        meta.headRevision = seq
        meta.headContentHash = result_hash
        meta.updatedAt = ts
        store.write_meta(meta)
        # §4 第 7 步写的是「失效 head.cache」；这里直接写新派生 content：
        # 语义等价（缓存永远可由 replay 重建），且省掉下次读取的整链重放。
        store.write_head(new_content)
        store.compact()

        result = CommitResult(revision=seq, contentHash=result_hash)
        return result, _envelope(meta, event)


def create_document(
    documents_root: Path,
    *,
    session_id: str,
    owner_user_id: str,
    workspace_id: str,
    title: str,
    message_id: str,
    content: JSONNode,
    source_path: str | None = None,
) -> tuple[DocumentStore, PrismDoc, CommitResult, dict[str, Any]]:
    """首轮：整篇 Markdown 允许一次 create_doc；之后一律按 nodeId 提交。"""
    store = DocumentStore(documents_root / new_doc_id())
    now = utc_now()
    doc = PrismDoc(
        id=store.doc_dir.name,
        sessionId=session_id,
        ownerUserId=owner_user_id,
        workspaceId=workspace_id,
        title=title,
        fileName=f"{title}{PRISMDOC_EXTENSION}",
        sourcePath=source_path,
        headRevision=0,
        headContentHash="",
        createdAt=now,
        updatedAt=now,
        messageId=message_id,
    )
    store.write_meta(doc)
    result, envelope = commit(
        store,
        base_revision=0,
        patches=[{"op": "create_doc", "content": content}],
        actor="ai",
        message_id=message_id,
        kind="create",
    )
    return store, store.read_meta(), result, envelope


def open_batch(
    store: DocumentStore,
    *,
    message_id: str,
    base_revision: int | None = None,
    event_seqs: list[int] | None = None,
) -> ReviewBatch:
    """一个 docId 至多一个 pending 批次（§3.4 / §11 BATCH_ALREADY_OPEN）。

    默认 baseline 是当前 HEAD（后续 AI 修改）；首轮创建必须显式传
    ``base_revision=0, event_seqs=[1]``——baseline 是空文档，Reject 才能走
    软删而不是逆提交（revert.py 的 ``batch.baseRevision == 0`` 判定）。
    """
    with store.lock:
        existing = store.pending_batch()
        if existing is not None:
            raise DocumentError("BATCH_ALREADY_OPEN", 409, openBatchId=existing.id)
        meta = store.read_meta()
        batch = ReviewBatch(
            id=new_batch_id(),
            docId=meta.id,
            messageId=message_id,
            baseRevision=meta.headRevision if base_revision is None else base_revision,
            eventSeqs=[] if event_seqs is None else event_seqs,
            status="pending",
            openedAt=utc_now(),
        )
        store.write_batch(batch)
        return batch


def confirm(store: DocumentStore, batch_id: str) -> ReviewBatch:
    """Confirm 零 DocEvent、零版本改动：只结算批次状态（C5）。"""
    with store.lock:
        batch = store.read_batch(batch_id)
        if batch is None:
            raise DocumentError("DOC_NOT_FOUND", 404, batchId=batch_id)
        if batch.status == "pending":
            batch.status = "confirmed"
            batch.closedAt = utc_now()
            store.write_batch(batch)
        return batch
