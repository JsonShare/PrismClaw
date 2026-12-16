"""PrismDoc REST 端点 —— 接线到 ``engine.document`` 内核（P1）。

鉴权：路径带 ``session_id``，统一经 :func:`_load_and_verify`（404/403）与
:func:`_resolve_workspace_root`（按 user_id 隔离）；``docId`` 走白名单，
禁止把请求体路径片段拼进磁盘路径（C12）。

帧契约：复用 :func:`broadcast_to_user` 的统一信封
``{type, conversation_id: null, seq: 0, ts, data}``，业务数据全在 ``data``
内，``conversationId`` 也放 ``data`` 内（广播帧顶层为 null）。**不为这四个
事件在后端加顶层特例** —— 前端按既有帧契约消费。

导出端点同步产出真 OOXML / PDF；soffice 缺失返回 501 并提示改要 .docx，
不静默降级、不复用消息级伪导出。
"""

from __future__ import annotations

import asyncio
import copy
import logging
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

from prismclaw.app.auth.auth import get_current_user
from prismclaw.app.web._routes_helpers import _resolve_workspace_root
from prismclaw.app.web.protocol.protocol import (
    SERVER_DOCUMENT_COMMITTED,
    SERVER_DOCUMENT_CONFLICT,
    SERVER_DOCUMENT_CREATED,
    SERVER_DOCUMENT_REVIEW,
)
from prismclaw.app.web.routers.office import _load_and_verify
from prismclaw.engine.document import (
    DocumentError,
    DocumentStore,
    commit,
    confirm,
    content_hash,
    create_document,
    doc_to_markdown,
    find_quote_snapshot,
    markdown_to_nodes,
    new_quote_id,
    open_batch,
    revert,
    utc_now,
)
from prismclaw.engine.document.apply import NODE_ID_ATTR
from prismclaw.engine.document.export import to_docx
from prismclaw.engine.document.export.model import UnsupportedContentError
from prismclaw.engine.document.store import DOC_ID_RE
from prismclaw.infra.workspace_paths import DOCUMENTS_DIR_NAME, session_dir_in
from prismclaw.lib.office.convert import ConvertError, convert_bytes
from prismclaw.schema.document import (
    DOCUMENT_SCHEMA_VERSION,
    DocEventActor,
    DocQuote,
    DocumentEnvelope,
    NodePatch,
    PrismDoc,
)

logger = logging.getLogger(__name__)

documents_router = APIRouter(tags=["documents"])

# docId 是路径段，不是自由文本；禁止 /、.、..、空段与超长串。
_CONFLICT_CODES = frozenset(
    {"REVISION_CONFLICT", "PATCH_CONFLICT", "BATCH_ALREADY_OPEN"}
)


class CreateDocumentBody(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    markdown: str
    messageId: str


class CommitDocumentBody(BaseModel):
    baseRevision: int = Field(ge=0)
    patches: list[NodePatch]
    actor: DocEventActor = "user"
    batchId: str | None = None


class BatchBody(BaseModel):
    batchId: str


class CreateQuoteBody(BaseModel):
    # 单份快照的块节点上限（防滥用）；chip 数上限由前端
    # MAX_CONTEXT_REFS 控制，二者维度不同。
    nodeIds: list[str] = Field(min_length=1, max_length=64)
    baseRevision: int = Field(ge=0)


class ExportBody(BaseModel):
    format: Literal["docx", "pdf"] = "docx"
    theme: Literal["light", "dark"] = "light"


# ── 鉴权 / 内核调用 / 发帧：三个共享接缝，八端点不各自重复 ──────────
def _kernel(fn: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Any:
    """内核调用统一出口：领域异常 → HTTP；文件 IO 放到线程，不阻塞 loop。"""
    try:
        return fn(*args, **kwargs)
    except DocumentError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e


async def _call(fn: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Any:
    return await asyncio.to_thread(_kernel, fn, *args, **kwargs)


async def _workspace_and_root(
    *, request: Request, session_id: str, user_id: str
) -> tuple[Path, str]:
    """会话归属校验 + 用户工作区解析；文档端点与 quote 预览共用。"""
    tree = await _load_and_verify(session_id, user_id)
    workspace_id = tree.header.workspace_id
    workspace_root = _resolve_workspace_root(
        request=request, user_id=user_id, workspace_id=workspace_id
    )
    return workspace_root, workspace_id


async def _docs_root(*, request: Request, session_id: str, user_id: str) -> tuple[Path, str]:
    workspace_root, workspace_id = await _workspace_and_root(
        request=request, session_id=session_id, user_id=user_id
    )
    return session_dir_in(workspace_root, session_id) / DOCUMENTS_DIR_NAME, workspace_id


def _store(docs_root: Path, doc_id: str) -> DocumentStore:
    if not DOC_ID_RE.fullmatch(doc_id):
        raise HTTPException(status_code=422, detail="invalid docId")
    return DocumentStore(docs_root / doc_id)


def _ts_key(raw: str) -> float:
    """``updatedAt`` → 可比较数值。

    ``utc_now()`` 走 ``isoformat()``，微秒恰为 0 时会省掉小数段
    （``…12:00:00Z``）。按字符串比大小，"Z"(0x5A) > "."(0x2E)，会把整秒
    那份排到同一秒内更晚的一份之后 —— 解析后再比；解析失败退化为最小。
    """
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return float("-inf")


def _find_by_source(docs_root: Path, source_path: str) -> PrismDoc | None:
    """按 ``sourcePath`` 反查最新一份 active 文稿；同路径多份时取 updatedAt 最新。

    只读 meta.json，不碰 events / 正文：单个会话的文稿数与轮次数同量级，扫描
    成本可忽略。坏 meta 直接跳过，不因一份脏数据让整个查询 500。
    """
    try:
        entries = list(docs_root.iterdir())
    except OSError:
        return None
    best: PrismDoc | None = None
    best_ts = float("-inf")
    for entry in entries:
        if not entry.is_dir() or not DOC_ID_RE.fullmatch(entry.name):
            continue
        try:
            meta = DocumentStore(entry).read_meta()
        except DocumentError:
            continue
        if meta.state != "active" or meta.sourcePath != source_path:
            continue
        ts = _ts_key(meta.updatedAt)
        if best is None or ts > best_ts:
            best, best_ts = meta, ts
    return best


async def _emit(
    request: Request,
    user_id: str,
    session_id: str,
    event_type: str,
    payload: dict[str, Any],
) -> None:
    """best-effort 广播：WS 不可达不得回滚已提交的写入。"""
    from prismclaw.app.web.websocket.websocket import broadcast_to_user

    try:
        await broadcast_to_user(
            request.app,
            user_id,
            event_type,
            {"conversationId": session_id, **payload},
        )
    except Exception:  # noqa: BLE001 - 广播是伴随效果，不影响主写入
        logger.warning("document.emit_failed event=%s", event_type, exc_info=True)


def _quote_snapshot(content: dict[str, Any], node_ids: list[str]) -> dict[str, Any]:
    """按 nodeId 截取顶层块节点组成只读片段（§16.3 / I2）。

    只认顶层块节点：表格行 / 列表项等内部节点不是「段落」，选中它们会得到
    不可读的片段。缺失锚点显式 422，不静默少给内容。
    """
    blocks: dict[str, dict[str, Any]] = {}
    for node in content.get("content") or []:
        if not isinstance(node, dict):
            continue
        nid = (node.get("attrs") or {}).get(NODE_ID_ATTR)
        if nid:
            blocks[nid] = node
    ordered = list(dict.fromkeys(node_ids))
    missing = [nid for nid in ordered if nid not in blocks]
    if missing:
        raise DocumentError("PATCH_ANCHOR_MISSING", 422, missingNodeIds=missing)
    return {"type": "doc", "content": [copy.deepcopy(blocks[n]) for n in ordered]}


def _current_envelope(store: DocumentStore) -> dict[str, Any]:
    """零事件结算（Confirm / 软删 Reject / 409 告警）仍需带统一信封。

    messageId 取文档自身的产出锚点：Confirm / Revert 请求只带 batchId，
    信封与逆提交锚点都由服务端从 meta / batch 派生（I5），不信任请求体。
    """
    meta = store.read_meta()
    return DocumentEnvelope(
        docId=meta.id,
        sessionId=meta.sessionId,
        messageId=meta.messageId,
        revision=meta.headRevision,
        baseRevision=meta.headRevision,
        contentHash=meta.headContentHash,
        ts=utc_now(),
    ).model_dump(by_alias=True)


async def _emit_conflict(
    request: Request,
    user_id: str,
    session_id: str,
    store: DocumentStore,
    detail: dict[str, Any],
) -> None:
    await _emit(
        request,
        user_id,
        session_id,
        SERVER_DOCUMENT_CONFLICT,
        {"envelope": _current_envelope(store), **detail},
    )


# ── 八端点 ───────────────────────────────────────────────────────────
@documents_router.post("/sessions/{session_id}/documents")
async def create_document_endpoint(
    session_id: str,
    body: CreateDocumentBody,
    request: Request,
    user_id: str = Depends(get_current_user),
) -> dict[str, Any]:
    """首轮产出：整篇 Markdown → create_doc 提交，并开一个 pending 批次。"""
    docs_root, workspace_id = await _docs_root(
        request=request, session_id=session_id, user_id=user_id
    )
    doc, degraded = markdown_to_nodes(body.markdown)
    store, meta, result, envelope = await _call(
        create_document,
        docs_root,
        session_id=session_id,
        owner_user_id=user_id,
        workspace_id=workspace_id,
        title=body.title,
        message_id=body.messageId,
        content=doc,
    )
    # 首轮 = 一个 ReviewBatch；baseline 是空文档（baseRevision=0），
    # 因此「新建文档被 Reject」才能走软删而不是逆 patch。
    batch = await _call(
        open_batch,
        store,
        message_id=body.messageId,
        base_revision=0,
        event_seqs=[1],
    )
    await _emit(
        request,
        user_id,
        session_id,
        SERVER_DOCUMENT_CREATED,
        {
            "envelope": envelope,
            "title": body.title,
            "schemaVersion": DOCUMENT_SCHEMA_VERSION,
        },
    )
    return {
        "doc": meta.model_dump(by_alias=True),
        "content": store.read_content(),
        "result": result.model_dump(by_alias=True),
        "envelope": envelope,
        "batch": batch.model_dump(by_alias=True),
        "degraded": degraded,
    }


@documents_router.get("/sessions/{session_id}/documents/by-source")
async def find_document_by_source(
    session_id: str,
    request: Request,
    path: str = Query(min_length=1, max_length=400),
    user_id: str = Depends(get_current_user),
) -> dict[str, Any]:
    """按 outbox 产出路径反查文稿（「我的文件」预览 / 导出入口）。

    ``path`` 是 outbox 内相对路径，与 ``PrismDoc.sourcePath`` 同口径；文件被
    移出 outbox 或文稿已归档时返回 404，由前端退回只读 Markdown 渲染。

    **必须声明在 ``GET /documents/{doc_id}`` 之前**：FastAPI 按注册顺序匹配，
    否则 ``by-source`` 会被当成 docId 吃掉，永远走不到这里。
    """
    docs_root, _ = await _docs_root(
        request=request, session_id=session_id, user_id=user_id
    )
    meta = await asyncio.to_thread(_find_by_source, docs_root, path)
    if meta is None:
        raise HTTPException(
            status_code=404,
            detail={"code": "DOC_NOT_FOUND", "message": "该文件没有对应的可编辑文稿"},
        )
    return {"doc": meta.model_dump(by_alias=True)}


@documents_router.get("/sessions/{session_id}/documents/{doc_id}")
async def get_document(
    session_id: str,
    doc_id: str,
    request: Request,
    user_id: str = Depends(get_current_user),
) -> dict[str, Any]:
    docs_root, _ = await _docs_root(
        request=request, session_id=session_id, user_id=user_id
    )
    store = _store(docs_root, doc_id)
    meta = await _call(store.read_meta)
    content = await _call(store.read_content)
    pending = await _call(store.pending_batch)
    return {
        "doc": meta.model_dump(by_alias=True),
        "content": content,
        "revision": meta.headRevision,
        "contentHash": meta.headContentHash,
        # pending 批次由服务端派生（I5 单向派生），不冻结在消息元数据里：
        # 刷新后不会复活已结算的 batchId，也不会漏掉新一轮 AI 修改的批次。
        "pendingBatchId": pending.id if pending is not None else None,
    }


@documents_router.post("/sessions/{session_id}/documents/{doc_id}/commit")
async def commit_document(
    session_id: str,
    doc_id: str,
    body: CommitDocumentBody,
    request: Request,
    user_id: str = Depends(get_current_user),
) -> dict[str, Any]:
    docs_root, _ = await _docs_root(
        request=request, session_id=session_id, user_id=user_id
    )
    store = _store(docs_root, doc_id)
    patches = [p.model_dump(by_alias=True) for p in body.patches]
    meta = await _call(store.read_meta)
    try:
        result, envelope = await _call(
            commit,
            store,
            base_revision=body.baseRevision,
            patches=patches,
            actor=body.actor,
            message_id=meta.messageId,
            batch_id=body.batchId,
        )
    except HTTPException as e:
        if isinstance(e.detail, dict) and e.detail.get("code") in _CONFLICT_CODES:
            await _emit_conflict(request, user_id, session_id, store, e.detail)
        raise
    await _emit(
        request,
        user_id,
        session_id,
        SERVER_DOCUMENT_COMMITTED,
        {
            "envelope": envelope,
            "actor": body.actor,
            "kind": "patch",
            "patches": patches,
        },
    )
    return {"result": result.model_dump(by_alias=True), "envelope": envelope}


@documents_router.post("/sessions/{session_id}/documents/{doc_id}/confirm")
async def confirm_document(
    session_id: str,
    doc_id: str,
    body: BatchBody,
    request: Request,
    user_id: str = Depends(get_current_user),
) -> dict[str, Any]:
    """Confirm 零 DocEvent、零版本改动（C5）。"""
    docs_root, _ = await _docs_root(
        request=request, session_id=session_id, user_id=user_id
    )
    store = _store(docs_root, doc_id)
    batch = await _call(confirm, store, body.batchId)
    envelope = _current_envelope(store)
    await _emit(
        request,
        user_id,
        session_id,
        SERVER_DOCUMENT_REVIEW,
        {"envelope": envelope, "batchId": batch.id, "status": batch.status},
    )
    return {"batch": batch.model_dump(by_alias=True), "envelope": envelope}


@documents_router.post("/sessions/{session_id}/documents/{doc_id}/revert")
async def revert_document(
    session_id: str,
    doc_id: str,
    body: BatchBody,
    request: Request,
    user_id: str = Depends(get_current_user),
) -> dict[str, Any]:
    """Reject = revert 提交（revision +1）；新建文档则软删（零新提交）。"""
    docs_root, _ = await _docs_root(
        request=request, session_id=session_id, user_id=user_id
    )
    store = _store(docs_root, doc_id)
    try:
        outcome, result, envelope = await _call(
            revert, store, batch_id=body.batchId
        )
    except HTTPException as e:
        if isinstance(e.detail, dict) and e.detail.get("code") == "PATCH_CONFLICT":
            await _emit_conflict(request, user_id, session_id, store, e.detail)
        raise
    if envelope is None:
        envelope = _current_envelope(store)
    status = "rejected" if outcome == "deleted" else outcome
    await _emit(
        request,
        user_id,
        session_id,
        SERVER_DOCUMENT_REVIEW,
        {"envelope": envelope, "batchId": body.batchId, "status": status},
    )
    return {
        "outcome": outcome,
        "result": result.model_dump(by_alias=True) if result else None,
        "envelope": envelope,
    }


@documents_router.get("/sessions/{session_id}/documents/{doc_id}/events")
async def list_document_events(
    session_id: str,
    doc_id: str,
    request: Request,
    since: int = 0,
    user_id: str = Depends(get_current_user),
) -> dict[str, Any]:
    """``?since=<revision>`` 增量补拉（断线重连 / 多标签页，C9）。"""
    docs_root, _ = await _docs_root(
        request=request, session_id=session_id, user_id=user_id
    )
    store = _store(docs_root, doc_id)
    meta = await _call(store.read_meta)
    events = await _call(store.read_events, since)
    return {
        "docId": meta.id,
        "headRevision": meta.headRevision,
        "events": events,
    }


@documents_router.post("/sessions/{session_id}/documents/{doc_id}/quotes")
async def create_document_quote(
    session_id: str,
    doc_id: str,
    body: CreateQuoteBody,
    request: Request,
    user_id: str = Depends(get_current_user),
) -> dict[str, Any]:
    """§16.3：标记那一刻的 HEAD 落一份独立只读快照。

    零 DocEvent、零 revision 变化；卡片只拿到 quoteId，正文由服务端按
    quoteId 取快照注入（§16.2）。baseRevision 做 CAS，保证「所见即所引」。
    """
    docs_root, _ = await _docs_root(
        request=request, session_id=session_id, user_id=user_id
    )
    store = _store(docs_root, doc_id)
    meta = await _call(store.read_meta)
    if meta.sessionId != session_id or meta.ownerUserId != user_id:
        raise HTTPException(status_code=403, detail={"code": "DOC_QUOTE_FORBIDDEN"})
    if meta.state != "active":
        raise HTTPException(
            status_code=404, detail={"code": "DOC_NOT_FOUND", "docId": meta.id}
        )
    if body.baseRevision != meta.headRevision:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "REVISION_CONFLICT",
                "headRevision": meta.headRevision,
                "headContentHash": meta.headContentHash,
                "missedEvents": [],
            },
        )
    content = await _call(store.read_content)
    snapshot = await _call(_quote_snapshot, content, body.nodeIds)
    quote = DocQuote(
        quoteId=new_quote_id(),
        docId=meta.id,
        sessionId=session_id,
        nodeIds=list(dict.fromkeys(body.nodeIds)),
        baseRevision=meta.headRevision,
        contentHash=content_hash(snapshot),
        createdAt=utc_now(),
    )
    await _call(store.write_quote, quote, snapshot)
    return {"quote": quote.model_dump(by_alias=True)}


@documents_router.get("/sessions/{session_id}/documents/quotes/{quote_id}")
async def get_document_quote(
    session_id: str,
    quote_id: str,
    request: Request,
    user_id: str = Depends(get_current_user),
) -> dict[str, Any]:
    """按 quoteId 返回标记时的只读快照正文，供输入框 doc chip 悬浮预览。

    chip/marker 仍只携带 quoteId；这里不读当前 HEAD 冒充快照内容，
    drift 只作为提示一并返回。quote 不存在 / 不属于本会话 / 文稿不可见
    统一 410 DOC_QUOTE_EXPIRED，与方案错误矩阵一致。
    """
    workspace_root, _ = await _workspace_and_root(
        request=request, session_id=session_id, user_id=user_id
    )
    found = await _call(
        find_quote_snapshot,
        workspace_root=workspace_root,
        session_id=session_id,
        quote_id=quote_id,
        user_id=user_id,
    )
    if found is None:
        raise HTTPException(
            status_code=410,
            detail={"code": "DOC_QUOTE_EXPIRED", "message": "引用快照已过期或不属于本会话"},
        )
    meta, quote, snapshot = found
    return {
        "quote": quote.model_dump(by_alias=True),
        "docId": quote.docId,
        "preview": doc_to_markdown(snapshot).strip(),
        "baseRevision": quote.baseRevision,
        "currentRevision": meta.headRevision,
        "drift": meta.headRevision > quote.baseRevision,
    }


@documents_router.post("/sessions/{session_id}/documents/{doc_id}/export")
async def export_document(
    session_id: str,
    doc_id: str,
    body: ExportBody,
    request: Request,
    user_id: str = Depends(get_current_user),
) -> Response:
    """结构化节点 → 真 OOXML →（可选）PDF；转换失败不返回伪成功文件。"""
    docs_root, _ = await _docs_root(
        request=request, session_id=session_id, user_id=user_id
    )
    store = _store(docs_root, doc_id)
    meta = await _call(store.read_meta)
    if meta.state != "active":
        raise HTTPException(status_code=404, detail={"code": "DOC_NOT_FOUND", "docId": meta.id})
    content = await _call(store.read_content)
    try:
        docx_bytes, degraded = await _call(to_docx, content, theme=body.theme)
    except UnsupportedContentError as exc:
        raise HTTPException(
            status_code=422,
            detail={"code": "EXPORT_UNSUPPORTED_CONTENT", "message": str(exc)},
        ) from None

    if body.format == "pdf":
        try:
            payload = await _call(convert_bytes, docx_bytes, f"{meta.id}.docx", "pdf")
        except ConvertError as e:
            status = {"missing": 501, "timeout": 504}.get(e.kind, 500)
            raise HTTPException(
                status_code=status,
                detail={
                    "code": "EXPORT_CONVERT_FAILED",
                    "message": str(e),
                    "fallbackFormat": "docx",
                },
            ) from None
        media_type = "application/pdf"
        ext = "pdf"
    else:
        payload = docx_bytes
        media_type = (
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        )
        ext = "docx"

    filename = quote(f"{meta.title}.{ext}")
    headers = {
        "Content-Disposition": (
            f"attachment; filename=document.{ext}; filename*=UTF-8''{filename}"
        )
    }
    if degraded:
        headers["X-PrismDoc-Export-Degraded"] = ",".join(degraded)
    return Response(content=payload, media_type=media_type, headers=headers)
