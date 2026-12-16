"""NodePatch → Tiptap JSONContent 的纯函数内核（方案 §3.3 / I2 / I5）。

约定
----
* 块节点身份放在 ``attrs.nodeId``，所有锚点以它定位。
* 内核只接受 **wire dict**（``model_dump(by_alias=True)`` 的结果），不接受
  pydantic 模型：事件日志读出来是 dict，请求体校验完也是 dict，单一形态，
  不留「模型 / dict」双路径。
* ``apply`` 对未被引用的节点只做 deepcopy，不做任何语义改写（C4 手改保真）。
* 身份补齐在 ``apply`` 返回处统一收口：新插入的块节点原本就没有 nodeId，
  补齐它不构成对既有节点的改写；commit / replay / validate_anchors 三条
  路径因此共享同一份 ID 分配结果（I2，compaction 后 replay 等价）。
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
from collections.abc import Iterator
from typing import Any

from prismclaw.schema.document import JSONNode

__all__ = [
    "NODE_ID_ATTR",
    "content_hash",
    "find_node",
    "ensure_node_ids",
    "validate_anchors",
    "apply",
    "replay",
]

NODE_ID_ATTR = "nodeId"
INLINE_TYPES = frozenset({"text", "hardBreak"})


def content_hash(node: JSONNode) -> str:
    """派生 content 的稳定 SHA-256（键排序 + 无冗余空白 + CJK 不转义）。"""
    payload = json.dumps(node, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _block_lists(node: JSONNode) -> Iterator[list[Any]]:
    content = node.get("content")
    if not isinstance(content, list):
        return
    yield content
    for child in content:
        if isinstance(child, dict):
            yield from _block_lists(child)


def find_node(root: JSONNode, node_id: str) -> tuple[list[Any], int, JSONNode] | None:
    """返回 ``(所在兄弟列表, 下标, 节点)``；找不到返回 None。"""
    for lst in _block_lists(root):
        for i, child in enumerate(lst):
            if not isinstance(child, dict):
                continue
            if (child.get("attrs") or {}).get(NODE_ID_ATTR) == node_id:
                return lst, i, child
    return None


def ensure_node_ids(content: JSONNode) -> JSONNode:
    """补齐缺失的块节点身份；已有 nodeId 一律不动（I2）。

    新 ID 从现有 ``n_<数字>`` 的最大值 +1 起分配并跳过占用号：insert
    产生的新块若沿用固定起点 ``n_001``，会与既有锚点撞号。
    """
    out = copy.deepcopy(content)
    used: set[str] = set()
    max_serial = 0

    def collect(n: JSONNode) -> None:
        nonlocal max_serial
        if n.get("type") in INLINE_TYPES:
            return
        existing = (n.get("attrs") or {}).get(NODE_ID_ATTR)
        if isinstance(existing, str) and existing:
            used.add(existing)
            m = re.fullmatch(r"n_(\d+)", existing)
            if m:
                max_serial = max(max_serial, int(m.group(1)))
        for child in n.get("content") or []:
            if isinstance(child, dict):
                collect(child)

    for child in out.get("content") or []:
        if isinstance(child, dict):
            collect(child)

    serial = [max_serial + 1]

    def walk(n: JSONNode) -> None:
        if n.get("type") in INLINE_TYPES:
            return
        attrs = n.setdefault("attrs", {})
        if not attrs.get(NODE_ID_ATTR):
            while True:
                candidate = f"n_{serial[0]:03d}"
                serial[0] += 1
                if candidate not in used:
                    break
            attrs[NODE_ID_ATTR] = candidate
            used.add(candidate)
        for child in n.get("content") or []:
            if isinstance(child, dict):
                walk(child)

    for child in out.get("content") or []:
        if isinstance(child, dict):
            walk(child)
    return out

def _merge_marks(
    base: list[dict[str, Any]], incoming: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    incoming = copy.deepcopy(incoming)
    types = {m.get("type") for m in incoming}
    return [m for m in base if m.get("type") not in types] + incoming


def _set_text(node: JSONNode, text: str, marks: list[dict[str, Any]]) -> None:
    if node.get("type") == "text":
        node["text"] = text
        if marks:
            node["marks"] = copy.deepcopy(marks)
        else:
            node.pop("marks", None)
        return
    tn: JSONNode = {"type": "text", "text": text}
    if marks:
        tn["marks"] = copy.deepcopy(marks)
    node["content"] = [tn]


def _set_marks(
    node: JSONNode, start: int, end: int, marks: list[dict[str, Any]]
) -> None:
    """对纯文本块节点的字符区间 [start, end) 叠加 inline mark。"""
    texts = node.get("content") or []
    if not texts or not all(
        isinstance(t, dict) and t.get("type") == "text" for t in texts
    ):
        raise ValueError("set_marks requires a flat text-only node")
    chars: list[tuple[str, list[dict[str, Any]]]] = []
    for t in texts:
        for ch in t.get("text", ""):
            chars.append((ch, t.get("marks") or []))
    if start < 0 or end > len(chars) or start >= end:
        raise ValueError("set_marks range out of bounds")
    for i in range(start, end):
        ch, base = chars[i]
        chars[i] = (ch, _merge_marks(base, marks))

    rebuilt: list[JSONNode] = []
    buf, buf_key = "", ""
    buf_marks: list[dict[str, Any]] = []
    for ch, m in chars:
        key = json.dumps(m, sort_keys=True, ensure_ascii=False)
        if buf and key != buf_key:
            item: JSONNode = {"type": "text", "text": buf}
            if buf_marks:
                item["marks"] = buf_marks
            rebuilt.append(item)
            buf = ""
        buf += ch
        buf_marks, buf_key = m, key
    if buf:
        item = {"type": "text", "text": buf}
        if buf_marks:
            item["marks"] = buf_marks
        rebuilt.append(item)
    node["content"] = rebuilt


def apply(content: JSONNode, patches: list[dict[str, Any]]) -> JSONNode:
    """把九种 NodePatch 顺序应用到 content，返回新树（纯函数）。"""
    doc = copy.deepcopy(content) if content else {"type": "doc", "content": []}
    for p in patches:
        op = p.get("op")
        if op == "create_doc":
            doc = copy.deepcopy(p["content"])
            continue
        node_id = p.get("nodeId")
        found = find_node(doc, node_id) if node_id else None
        if found is None:
            raise KeyError(node_id)
        lst, idx, node = found
        if op == "replace":
            new = copy.deepcopy(p["node"])
            new.setdefault("attrs", {})[NODE_ID_ATTR] = node_id
            lst[idx] = new
        elif op == "insert_after":
            for j, n in enumerate(p["nodes"]):
                lst.insert(idx + 1 + j, copy.deepcopy(n))
        elif op == "insert_before":
            for j, n in enumerate(p["nodes"]):
                lst.insert(idx + j, copy.deepcopy(n))
        elif op == "delete":
            lst.pop(idx)
        elif op == "set_text":
            _set_text(node, p["text"], p.get("marks") or [])
        elif op == "set_marks":
            _set_marks(node, int(p["from"]), int(p["to"]), p.get("marks") or [])
        elif op == "set_attrs":
            attrs = node.setdefault("attrs", {})
            for k, v in p["attrs"].items():
                if k != NODE_ID_ATTR:  # I2：身份不可被 patch 改写
                    attrs[k] = copy.deepcopy(v)
        elif op == "move":
            moved = lst.pop(idx)
            after = p.get("afterNodeId")
            if after is None:
                content_list = doc.get("content")
                if not isinstance(content_list, list):
                    # 缺键或类型不对都重建：原来 setdefault 遇到非 list 会在
                    # .insert 上抛 AttributeError，这里把它变成确定性行为。
                    content_list = []
                    doc["content"] = content_list
                content_list.insert(0, moved)
            else:
                target = find_node(doc, after)
                if target is None:
                    raise KeyError(after)
                tlist, tidx, _ = target
                tlist.insert(tidx + 1, moved)
        else:
            raise ValueError(f"unknown NodePatch op: {op}")
    return ensure_node_ids(doc)


def validate_anchors(content: JSONNode, patches: list[dict[str, Any]]) -> list[str]:
    """按顺序在副本上模拟，返回不可达的锚点 nodeId 列表（§4 第 3 步）。

    顺序模拟是必要的：前一条 ``insert_after`` 新插入的节点可能被后一条
    patch 引用，一次性拿初始 content 校验会误报 missing。
    """
    probe = copy.deepcopy(content)
    missing: list[str] = []
    for p in patches:
        op = p.get("op")
        if op != "create_doc":
            nids: list[str] = []
            if p.get("nodeId"):
                nids.append(p["nodeId"])
            if op == "move" and p.get("afterNodeId"):
                nids.append(p["afterNodeId"])
            for nid in nids:
                if find_node(probe, nid) is None and nid not in missing:
                    missing.append(nid)
        try:
            probe = apply(probe, [p])
        except (KeyError, ValueError):
            pass
    return missing


def replay(events: list[dict[str, Any]]) -> JSONNode:
    """从事件日志重建派生 content（head.cache 缺失或校验时用）。"""
    doc: JSONNode = {"type": "doc", "content": []}
    for event in events:
        doc = apply(doc, event.get("patches") or [])
    return doc
