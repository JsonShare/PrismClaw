"""PrismDoc 文档契约类型（wire / 持久化共用）。

命名裁决
--------
本包所有契约类型字段名统一用 **camelCase**，与方案 v2.0 §3 / §6.1 及
``frontend/src/types/document.ts`` 逐字一致。理由：这些类型同时承担
``meta.json`` / ``events.jsonl`` 的持久化与 WS / REST 的传输载荷，统一命名
后 ``model_dump()`` 直接就是 wire 载荷，不需要双向 alias 转换层（减法）。
与全仓 snake_case 惯例不同是有意为之，仅限这个自包含的新包，不污染既有模型。

唯一例外是 :class:`DocumentRefData`：它是 SessionTree 既有
``CustomEntry.data`` 投影契约，键名由 ``routes.py`` 的 ``message_id`` 等
snake_case 读取逻辑决定，必须与既有链路一致。

服务端不镜像 Tiptap 的 JSONContent schema（会与前端编辑器版本漂移），
节点与 mark 一律用 ``dict[str, Any]`` 透传，只约束契约层的结构字段。
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

# ── 策略与版本常量 ────────────────────────────────────────────────────
DEFAULT_OUTPUT_KIND: Literal["prismdoc"] = "prismdoc"
PRISMDOC_EXTENSION = ".pdoc"
DOCUMENT_SCHEMA_VERSION = 1
DOCUMENT_REF_CUSTOM_TYPE = "document_ref"

DocState = Literal["active", "archived", "deleted"]
DocEventActor = Literal["ai", "user", "revert", "system"]
DocEventKind = Literal["create", "patch", "revert", "snapshot"]
ReviewBatchStatus = Literal["pending", "confirmed", "rejected", "reverted"]
DocumentErrorCode = Literal[
    "INVALID_DOC_ID",
    "REVISION_CONFLICT",
    "PATCH_ANCHOR_MISSING",
    "PATCH_CONFLICT",
    "BATCH_ALREADY_OPEN",
    "DOC_NOT_FOUND",
    "DOC_QUOTE_FORBIDDEN",
    "DOC_QUOTE_EXPIRED",
    "EXPORT_DEGRADED",
]

JSONNode = dict[str, Any]
JSONMark = dict[str, Any]


class _WireModel(BaseModel):
    """契约基类：允许按字段名或 alias 构造，序列化默认输出 alias。

    ``from`` 是 Python 关键字，set_marks patch 只能用 ``from_`` + alias；
    开启 ``serialize_by_alias`` 后 wire 端仍得到 ``from``，无需调用点记着传
    ``by_alias=True``。
    """

    model_config = ConfigDict(populate_by_name=True, serialize_by_alias=True)


# ── 3.1 PrismDoc（身份 + HEAD 指针） ──────────────────────────────────
class PrismDoc(_WireModel):
    id: str
    sessionId: str
    ownerUserId: str
    workspaceId: str
    title: str
    fileName: str
    # V2 §8.1：会话 outbox 内的首轮产出相对路径；历史 meta 缺字段时为空。
    sourcePath: str | None = None
    kind: Literal["prismdoc"] = DEFAULT_OUTPUT_KIND
    headRevision: int = 0
    headContentHash: str = ""
    schemaVersion: int = DOCUMENT_SCHEMA_VERSION
    state: DocState = "active"
    createdAt: str
    updatedAt: str
    messageId: str


# ── 3.3 NodePatch（节点级变更单元，九种 op） ─────────────────────────
class CreateDocPatch(_WireModel):
    op: Literal["create_doc"] = "create_doc"
    content: JSONNode


class ReplacePatch(_WireModel):
    op: Literal["replace"] = "replace"
    nodeId: str
    node: JSONNode


class InsertAfterPatch(_WireModel):
    op: Literal["insert_after"] = "insert_after"
    nodeId: str
    nodes: list[JSONNode]


class InsertBeforePatch(_WireModel):
    op: Literal["insert_before"] = "insert_before"
    nodeId: str
    nodes: list[JSONNode]


class DeletePatch(_WireModel):
    op: Literal["delete"] = "delete"
    nodeId: str


class SetTextPatch(_WireModel):
    op: Literal["set_text"] = "set_text"
    nodeId: str
    text: str
    marks: list[JSONMark] = Field(default_factory=list)


class SetMarksPatch(_WireModel):
    op: Literal["set_marks"] = "set_marks"
    nodeId: str
    from_: int = Field(alias="from")
    to: int
    marks: list[JSONMark] = Field(default_factory=list)


class SetAttrsPatch(_WireModel):
    op: Literal["set_attrs"] = "set_attrs"
    nodeId: str
    attrs: dict[str, Any]


class MovePatch(_WireModel):
    op: Literal["move"] = "move"
    nodeId: str
    afterNodeId: str | None


NodePatch = Annotated[
    CreateDocPatch
    | ReplacePatch
    | InsertAfterPatch
    | InsertBeforePatch
    | DeletePatch
    | SetTextPatch
    | SetMarksPatch
    | SetAttrsPatch
    | MovePatch,
    Field(discriminator="op"),
]


# ── 3.2 DocEvent（不可变提交） ────────────────────────────────────────
class DocEvent(_WireModel):
    seq: int
    docId: str
    sessionId: str
    messageId: str
    actor: DocEventActor
    baseRevision: int
    patches: list[NodePatch]
    batchId: str | None = None
    parentHash: str
    resultHash: str
    ts: str
    kind: DocEventKind


# ── 3.4 ReviewBatch（一轮 = 一个批次） ────────────────────────────────
class ReviewBatch(_WireModel):
    id: str
    docId: str
    messageId: str
    baseRevision: int
    eventSeqs: list[int] = Field(default_factory=list)
    status: ReviewBatchStatus = "pending"
    openedAt: str
    closedAt: str | None = None


# ── 3.7 DocQuote（段落引用，只读快照） ────────────────────────────────
class DocQuote(_WireModel):
    quoteId: str
    docId: str
    sessionId: str
    nodeIds: list[str]
    baseRevision: int
    contentHash: str
    createdAt: str


# ── 6.1 统一信封与提交结果 ────────────────────────────────────────────
class DocumentEnvelope(_WireModel):
    docId: str
    sessionId: str
    messageId: str
    revision: int
    baseRevision: int
    batchId: str | None = None
    contentHash: str
    ts: str


class CommitResult(_WireModel):
    revision: int
    contentHash: str


# ── document_ref 的 SessionTree 投影契约（snake_case，例外） ───────────
class DocumentRefData(BaseModel):
    """``CustomEntry(custom_type="document_ref").data`` 的键名契约。

    ``routes.py`` 的投影循环统一以 ``data.get("message_id")`` 取挂靠消息，
    因此这里必须用 snake_case，不能沿用本包其余类型的 camelCase。
    """

    doc_id: str
    revision: int
    message_id: str
    batch_id: str | None = None


__all__ = [
    "DEFAULT_OUTPUT_KIND",
    "PRISMDOC_EXTENSION",
    "DOCUMENT_SCHEMA_VERSION",
    "DOCUMENT_REF_CUSTOM_TYPE",
    "DocState",
    "DocEventActor",
    "DocEventKind",
    "ReviewBatchStatus",
    "DocumentErrorCode",
    "JSONNode",
    "JSONMark",
    "PrismDoc",
    "CreateDocPatch",
    "ReplacePatch",
    "InsertAfterPatch",
    "InsertBeforePatch",
    "DeletePatch",
    "SetTextPatch",
    "SetMarksPatch",
    "SetAttrsPatch",
    "MovePatch",
    "NodePatch",
    "DocEvent",
    "ReviewBatch",
    "DocQuote",
    "DocumentEnvelope",
    "CommitResult",
    "DocumentRefData",
]
