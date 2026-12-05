"""Reject = git revert：追加反向提交，revision 严格 +1（方案 §8 / C6）。

不是 reset：旧 ``baseRevision`` 的 PUT 会因为 CAS 天然 409，无需额外的
「撤销版本号」兼容逻辑。

算法：
1. 从事件日志重放到 ``batch.baseRevision`` 得到 baseline（所见即所改前的树）。
2. 对批次内 AI 事件倒序生成逆 patch。
3. rebase 到当前 HEAD：批次结束后若有用户手改碰到同一 nodeId → 逐节点
   409 PATCH_CONFLICT，不做三方合并。
4. 无冲突则经 :func:`commit` 以 ``actor='revert'`` 提交。

新建文档被 Reject 走软删（``state=deleted``，保留事件供审计），不产生逆提交。
"""

from __future__ import annotations

import copy
from typing import Any

from prismclaw.schema.document import CommitResult, ReviewBatch

from .apply import find_node, replay
from .commit import commit
from .errors import DocumentError
from .store import DocumentStore, utc_now

__all__ = ["revert", "inverse_patches"]


def _baseline(events: list[dict[str, Any]], base_revision: int) -> dict[str, Any]:
    return replay([e for e in events if int(e["seq"]) <= base_revision])


def _prev_sibling_id(baseline: dict[str, Any], node_id: str) -> str | None:
    found = find_node(baseline, node_id)
    if found is None or found[1] == 0:
        return None
    prev = found[0][found[1] - 1]
    return (prev.get("attrs") or {}).get("nodeId") if isinstance(prev, dict) else None


def _next_sibling_id(baseline: dict[str, Any], node_id: str) -> str | None:
    found = find_node(baseline, node_id)
    if found is None:
        return None
    lst, idx, _ = found
    if idx + 1 >= len(lst):
        return None
    nxt = lst[idx + 1]
    return (nxt.get("attrs") or {}).get("nodeId") if isinstance(nxt, dict) else None


def _plain_text(node: dict[str, Any]) -> str:
    if node.get("type") == "text":
        return str(node.get("text", ""))
    return "".join(
        _plain_text(c) for c in node.get("content") or [] if isinstance(c, dict)
    )


def _inverse_one(p: dict[str, Any], baseline: dict[str, Any]) -> list[dict[str, Any]]:
    op = p["op"]
    if op == "create_doc":
        return []  # 新建文档被 Reject 由 revert() 走软删
    node_id = p["nodeId"]
    found = find_node(baseline, node_id)
    original = copy.deepcopy(found[2]) if found else None

    if op == "replace":
        if original is None:
            return [{"op": "delete", "nodeId": node_id}]
        return [{"op": "replace", "nodeId": node_id, "node": original}]
    if op in ("insert_after", "insert_before"):
        return [
            {"op": "delete", "nodeId": n["attrs"]["nodeId"]}
            for n in p["nodes"]
            if (n.get("attrs") or {}).get("nodeId")
        ]
    if op == "delete":
        if original is None:
            return []
        prev = _prev_sibling_id(baseline, node_id)
        if prev:
            return [{"op": "insert_after", "nodeId": prev, "nodes": [original]}]
        nxt = _next_sibling_id(baseline, node_id)
        if nxt:
            return [{"op": "insert_before", "nodeId": nxt, "nodes": [original]}]
        return [{"op": "create_doc", "content": baseline}]
    if op == "set_text":
        if original is None:
            return []
        texts = original.get("content") or []
        marks = (texts[0].get("marks") or []) if texts else []
        return [
            {
                "op": "set_text",
                "nodeId": node_id,
                "text": _plain_text(original),
                "marks": marks,
            }
        ]
    if op == "set_marks":
        return [
            {
                "op": "set_marks",
                "nodeId": node_id,
                "from": p["from"],
                "to": p["to"],
                "marks": [],
            }
        ]
    if op == "set_attrs":
        if original is None:
            return []
        return [
            {
                "op": "set_attrs",
                "nodeId": node_id,
                "attrs": {
                    k: (original.get("attrs") or {}).get(k)
                    for k in p["attrs"].keys()
                },
            }
        ]
    if op == "move":
        prev = _prev_sibling_id(baseline, node_id)
        return [{"op": "move", "nodeId": node_id, "afterNodeId": prev}]
    return []


def inverse_patches(
    events: list[dict[str, Any]], batch: ReviewBatch
) -> list[dict[str, Any]]:
    baseline = _baseline(events, batch.baseRevision)
    seqs = set(batch.eventSeqs)
    picked = [
        e
        for e in events
        if int(e["seq"]) in seqs and e.get("actor") == "ai"
    ]
    inv: list[dict[str, Any]] = []
    for event in reversed(picked):
        for patch in reversed(event.get("patches") or []):
            inv.extend(_inverse_one(patch, baseline))
    return inv


def _user_touched(events: list[dict[str, Any]], after_seq: int) -> set[str]:
    touched: set[str] = set()
    for e in events:
        if int(e["seq"]) <= after_seq or e.get("actor") != "user":
            continue
        for p in e.get("patches") or []:
            if p.get("nodeId"):
                touched.add(p["nodeId"])
    return touched


def revert(
    store: DocumentStore, *, batch_id: str
) -> tuple[str, CommitResult | None, dict[str, Any] | None]:
    """返回 ``('deleted'|'reverted', CommitResult|None, envelope|None)``。

    逆提交锚定被拒绝批次的 ``batch.messageId``（I5 服务端派生），不接受
    请求体传参，避免 Confirm / Revert 的空 messageId 污染审计链。
    """
    with store.lock:
        batch = store.read_batch(batch_id)
        if batch is None:
            raise DocumentError("DOC_NOT_FOUND", 404, batchId=batch_id)
        if batch.status != "pending":
            return batch.status, None, None

        events = store.read_events()
        seqs = [int(e["seq"]) for e in events if int(e["seq"]) in set(batch.eventSeqs)]
        is_new_doc = any(
            e.get("kind") == "create" and e.get("actor") == "ai"
            for e in events
            if int(e["seq"]) in set(batch.eventSeqs)
        )

        # 新建文档被 Reject：软删，保留事件供审计，零新提交（§11）。
        if is_new_doc and batch.baseRevision == 0:
            meta = store.read_meta()
            meta.state = "deleted"
            meta.updatedAt = utc_now()
            store.write_meta(meta)
            batch.status = "rejected"
            batch.closedAt = utc_now()
            store.write_batch(batch)
            return "deleted", None, None

        plan = inverse_patches(events, batch)
        last_seq = max(seqs) if seqs else batch.baseRevision
        touched = _user_touched(events, last_seq)
        target_ids = {
            p["nodeId"] for p in plan if p.get("op") != "create_doc" and p.get("nodeId")
        }
        conflicts = [
            {"nodeId": nid, "reason": "USER_MODIFIED_AFTER_AI"}
            for nid in sorted(target_ids & touched)
        ]
        if conflicts:
            raise DocumentError("PATCH_CONFLICT", 409, conflicts=conflicts)

        meta = store.read_meta()
        result, envelope = commit(
            store,
            base_revision=meta.headRevision,
            patches=plan,
            actor="revert",
            message_id=batch.messageId,
            kind="revert",
        )
        batch.status = "reverted"
        batch.closedAt = utc_now()
        store.write_batch(batch)
        return "reverted", result, envelope
