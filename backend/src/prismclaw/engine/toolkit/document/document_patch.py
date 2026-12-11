"""``document.patch``：AI 后续修改文稿的唯一通道（§5.1 / P3-03）。

AI 仍流式吐 Markdown、不吐全量结构化 JSON：每段片段带 nodeId，服务端 mapper
成节点后组装 ``NodePatch[]``，经统一 ``commit()`` 做 CAS 与锚点校验。
**没有 create_doc / replace_doc / 整篇覆盖**：未被 edits 引用的手改节点逐字节
不动（C4）。
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from prismclaw.engine.document import (
    DocumentStore,
    commit,
    markdown_to_nodes,
    open_batch,
)
from prismclaw.engine.document.errors import DocumentError
from prismclaw.engine.document.store import DOC_ID_RE
from prismclaw.engine.toolkit.registry.tool_runtime import (
    ToolContext,
    error_result,
    text_result,
)
from prismclaw.infra.workspace_paths import DOCUMENTS_DIR_NAME, session_dir_in
from prismclaw.schema.content.content_types import ToolResult

__all__ = ["DocumentPatchTool"]

_OPS = ("replace", "insert_after", "insert_before", "delete", "set_text")


class DocumentPatchTool:
    name = "document.patch"
    description = (
        "修改已登记文稿（PrismDoc）的唯一通道：首轮创建由系统完成，之后所有改动走本工具，"
        "不要重写 outbox 里的 .pdoc。外层传 docId/baseRevision，"
        "通过 edits[] 逐项提交 op、nodeId 及对应的 Markdown/text 片段，"
        "禁止提交整篇文档；未被 edits 引用的段落保持原样（含用户手改的表格 / 图片）。"
        "片段只用 Markdown，不写 HTML 标签（`<br>` 会被当换行、其余标签只保留内文）。"
        "baseRevision 必须取自本轮 <document-context> 的 revision，服务端按 CAS 校验，"
        "不一致返回 409 REVISION_CONFLICT 并附 missedEvents，需重新读取结构摘要后重试。"
    )
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {
            "docId": {"type": "string", "description": "目标文稿 ID（见 document-context）"},
            "baseRevision": {
                "type": "integer",
                "minimum": 0,
                "description": "本轮注入的结构摘要里的 revision；用于 CAS",
            },
            "edits": {
                "type": "array",
                "minItems": 1,
                "items": {
                    "type": "object",
                    "properties": {
                        "op": {
                            "type": "string",
                            "enum": list(_OPS),
                            "description": "节点级操作；无整篇覆盖",
                        },
                        "nodeId": {"type": "string", "description": "锚点 nodeId"},
                        "markdown": {
                            "type": "string",
                            "description": "该片段的 Markdown 正文（replace/insert_* 必填）",
                        },
                        "text": {
                            "type": "string",
                            "description": "set_text 的纯文本（仅 set_text 使用）",
                        },
                    },
                    "required": ["op", "nodeId"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["docId", "baseRevision", "edits"],
        "additionalProperties": False,
    }
    side_effect = True
    tool_class = "write"
    effect_class = "local_mutation"
    approval_eligible = False
    is_concurrency_safe = False
    timeout_seconds = 30.0

    @staticmethod
    def _build_patches(edits: list[dict[str, Any]]) -> list[dict[str, Any]]:
        patches: list[dict[str, Any]] = []
        for edit in edits:
            op, node_id = edit["op"], edit["nodeId"]
            if op == "delete":
                patches.append({"op": "delete", "nodeId": node_id})
                continue
            if op == "set_text":
                patches.append(
                    {"op": "set_text", "nodeId": node_id, "text": edit.get("text", "")}
                )
                continue
            markdown = edit.get("markdown")
            if not isinstance(markdown, str) or not markdown.strip():
                raise ValueError(f"{op} 需要非空 markdown")
            doc, _degraded = markdown_to_nodes(markdown)
            blocks = [b for b in (doc.get("content") or []) if isinstance(b, dict)]
            if not blocks:
                raise ValueError(f"{op} 的 markdown 未产出任何块节点")
            if op == "replace":
                if len(blocks) != 1:
                    raise ValueError("replace 只接受恰好一个块节点；多段请用 insert_*")
                patches.append({"op": "replace", "nodeId": node_id, "node": blocks[0]})
            else:
                patches.append({"op": op, "nodeId": node_id, "nodes": blocks})
        return patches

    @staticmethod
    def _apply(args: dict[str, Any], context: ToolContext) -> dict[str, Any]:
        doc_id = args["docId"]
        if not DOC_ID_RE.fullmatch(doc_id):
            raise DocumentError("INVALID_DOC_ID", 422, docId=doc_id)
        root = session_dir_in(context.workspace_path, context.session_id) / DOCUMENTS_DIR_NAME
        store = DocumentStore(root / doc_id)
        meta = store.read_meta()
        if meta.sessionId != context.session_id or meta.state != "active":
            raise DocumentError("DOC_NOT_FOUND", 404, docId=doc_id)
        if context.user_id and meta.ownerUserId != context.user_id:
            raise DocumentError("DOC_QUOTE_FORBIDDEN", 403, docId=doc_id)
        patches = DocumentPatchTool._build_patches(args["edits"])
        message_id = context.request_id or f"tool:{args.get('_call_id', '')}"
        # 一个 AI 轮次 = 一个 ReviewBatch：首轮创建已在 production 侧开过，
        # 结算后这里必须再开，否则本轮提交没有 batchId，Reject 会退化成
        # 空逆提交（revision +1 但内容不变）。commit() 把本轮 seq 追加到
        # batch.eventSeqs；已有未结算批次则复用，连续多轮 AI 修改一次结算。
        pending = store.pending_batch()
        if pending is None:
            pending = open_batch(
                store, message_id=message_id, base_revision=args["baseRevision"]
            )
        _result, envelope = commit(
            store,
            base_revision=args["baseRevision"],
            patches=patches,
            actor="ai",
            message_id=message_id,
            batch_id=pending.id,
            kind="patch",
        )
        # P2-04：patches 是审阅高亮 diff(parent, HEAD) 的派生视图输入，
        # 随 envelope 一起交给 delivery 层发帧；不进 DocEvent、不落盘。
        return {"envelope": envelope, "patches": patches}

    async def execute(self, args: dict[str, Any], context: ToolContext) -> ToolResult:
        call_id = args.get("_call_id", "")
        try:
            applied = await asyncio.to_thread(self._apply, args, context)
            envelope = applied["envelope"]
        except DocumentError as e:
            hint = ""
            if e.code == "REVISION_CONFLICT":
                hint = "；请重新读取 <document-context> 后以新的 baseRevision 重试"
            elif e.code == "PATCH_ANCHOR_MISSING":
                hint = "；请重新读取 <document-context> 的结构摘要后按现有 nodeId 重试"
            return error_result(
                call_id,
                f"document.patch 失败：{e.code} {json.dumps(e.detail, ensure_ascii=False)}{hint}",
            )
        except (ValueError, KeyError, TypeError) as e:
            return error_result(call_id, f"document.patch 参数错误：{e}")
        return text_result(
            call_id,
            "文稿已提交：" + json.dumps(envelope, ensure_ascii=False),
            metadata={
                "documentEnvelope": envelope,
                "documentPatches": applied["patches"],
            },
        )
