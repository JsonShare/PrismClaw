"""Markdown ⇄ Tiptap JSONContent 的受控白名单映射（方案 §5 / I5）。

* ``markdown_to_nodes``：AI 产出的**单节点片段**转成块节点；不在白名单的
  行显式降级为段落并回报 ``degraded``，供内容生产调用方记录。
* ``doc_to_markdown`` / ``structure_summary``：只读派生视图，绝不回写真相源。

不复用通用 Markdown→HTML 库：目标结构是 Tiptap JSON，且必须对每类节点做
保真裁决，中间多一层 HTML 只会引入不可控的降级。
"""

from __future__ import annotations

import re
from typing import Any

from prismclaw.schema.document import JSONNode

from .apply import NODE_ID_ATTR, ensure_node_ids
from .numbering import ORDERED_MARKER, cn_number

__all__ = ["markdown_to_nodes", "doc_to_markdown", "structure_summary"]

_INLINE_RE = re.compile(
    r"(\*\*[^*]+\*\*|~~[^~]+~~|==[^=]+==|`[^`]+`|\*[^*]+\*|\[[^\]]+\]\([^)]+\))"
)
_ORDERED_RE = re.compile(r"^(\d+)\.\s+(.*)$")
_BULLET_RE = re.compile(r"^[-*]\s+(.*)$")
_TASK_RE = re.compile(r"^[-*]\s+\[([ xX])\]\s+(.*)$")
_HEADING_RE = re.compile(r"^(#{1,3})\s+(.*)$")
_RULE_RE = re.compile(r"^-{3,}|\*{3,}|_{3,}$")
_TABLE_SEP_RE = re.compile(r"^\|[\s:|-]+\|$")

# raw HTML：Tiptap 白名单里没有任何 HTML 节点，标签本体绝不能进正文。
# ``<br>`` 是唯一有意义的标签，转成硬换行哨兵，其余标签只剥壳留内文。
_HARD_BREAK = "\x00"
_BR_TAG_RE = re.compile(r"</?br\s*/?\s*>", re.IGNORECASE)
_HTML_TAG_RE = re.compile(r"<!--.*?-->|</?[A-Za-z][A-Za-z0-9-]*(?:\s[^<>]*)?/?>")


def _strip_html_tags(text: str) -> tuple[str, bool]:
    """返回 ``(去标签文本, 是否剥掉了非 br 标签)``。

    ``<br>`` 不计入「有损」：它被无损翻译成 ``_HARD_BREAK``，由 ``_push_text``
    在 inline 层还原成 ``hardBreak`` 节点。
    """
    if "<" not in text:
        return text, False
    replaced = _BR_TAG_RE.sub(_HARD_BREAK, text)
    stripped = _HTML_TAG_RE.sub("", replaced)
    return stripped, stripped != replaced


def _push_text(
    out: list[JSONNode], text: str, marks: list[dict[str, Any]] | None = None
) -> None:
    """把一段文本按硬换行哨兵切分写入 inline 节点序列。"""
    for index, segment in enumerate(text.split(_HARD_BREAK)):
        if index:
            out.append({"type": "hardBreak"})
        if not segment:
            continue
        node: JSONNode = {"type": "text", "text": segment}
        if marks:
            node["marks"] = [dict(mark) for mark in marks]
        out.append(node)


def _inline(text: str) -> list[JSONNode]:
    out: list[JSONNode] = []
    pos = 0

    def styled(chunk: str, marks: list[dict[str, Any]]) -> None:
        _push_text(out, _strip_html_tags(chunk)[0], marks)

    for m in _INLINE_RE.finditer(text):
        if m.start() > pos:
            _push_text(out, _strip_html_tags(text[pos : m.start()])[0])
        tok = m.group(0)
        if tok.startswith("**"):
            styled(tok[2:-2], [{"type": "bold"}])
        elif tok.startswith("`"):
            # 行内代码是字面量，标签照原样保留，不参与剥离。
            _push_text(out, tok[1:-1], [{"type": "code"}])
        elif tok.startswith("~~"):
            styled(tok[2:-2], [{"type": "strike"}])
        elif tok.startswith("=="):
            styled(tok[2:-2], [{"type": "highlight"}])
        elif tok.startswith("*"):
            styled(tok[1:-1], [{"type": "italic"}])
        else:
            label, url = tok[1:].split("](", 1)
            styled(label, [{"type": "link", "attrs": {"href": url[:-1]}}])
        pos = m.end()
    if pos < len(text):
        _push_text(out, _strip_html_tags(text[pos:])[0])
    return out or [{"type": "text", "text": ""}]


def _plain(node: JSONNode) -> str:
    if node.get("type") == "text":
        return str(node.get("text", ""))
    return "".join(_plain(c) for c in node.get("content") or [] if isinstance(c, dict))


def _inline_to_md(nodes: list[JSONNode]) -> str:
    """inline 节点 → Markdown 语法；审阅 mark 不产出（导出时剥离）。"""
    out: list[str] = []
    for node in nodes:
        if not isinstance(node, dict):
            continue
        if node.get("type") == "hardBreak":
            out.append("\n")
            continue
        if node.get("type") != "text":
            out.append(_plain(node))
            continue
        text = str(node.get("text", ""))
        marks = [
            m.get("type")
            for m in node.get("marks") or []
            if isinstance(m, dict)
        ]
        # strike 先于 bold 包裹：officecli 实测 **~~text~~** 能同时拿到
        # w:b 与 w:strike，内层语法先生成才不会被外层吞掉。
        if "strike" in marks:
            text = f"~~{text}~~"
        if "bold" in marks:
            text = f"**{text}**"
        if "italic" in marks:
            text = f"*{text}*"
        if "code" in marks:
            text = f"`{text}`"
        if "highlight" in marks:
            text = f"=={text}=="
        if "link" in marks:
            href = next(
                (
                    (m.get("attrs") or {}).get("href", "")
                    for m in node.get("marks") or []
                    if isinstance(m, dict) and m.get("type") == "link"
                ),
                "",
            )
            text = f"[{text}]({href})"
        out.append(text)
    return "".join(out)


def _cell_md(cell: JSONNode) -> str:
    return " ".join(
        _inline_to_md(p.get("content") or [])
        for p in cell.get("content") or []
        if isinstance(p, dict)
    )


def _cell(text: str, header: bool) -> JSONNode:
    return {
        "type": "tableHeader" if header else "tableCell",
        "content": [{"type": "paragraph", "content": _inline(text)}],
    }


def markdown_to_nodes(md: str) -> tuple[JSONNode, list[str]]:
    """返回 ``(doc, degraded)``；degraded 是被降级行的原文片段。"""
    blocks: list[JSONNode] = []
    degraded: list[str] = []
    lines = md.splitlines()
    i = 0
    while i < len(lines):
        s = lines[i].strip()
        if not s:
            i += 1
            continue
        if s.startswith("```"):
            lang = s[3:].strip()
            buf: list[str] = []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith("```"):
                buf.append(lines[i])
                i += 1
            i += 1
            node: JSONNode = {
                "type": "codeBlock",
                "content": [{"type": "text", "text": "\n".join(buf)}],
            }
            if lang:
                node["attrs"] = {"language": lang}
            blocks.append(node)
            continue
        # 白名单外标签只剥壳留内文（有损，记进 degraded）；<br> 无损，不记。
        if _HTML_TAG_RE.search(_BR_TAG_RE.sub("", s)):
            degraded.append(s[:60])
        m = _HEADING_RE.match(s)
        if m:
            blocks.append(
                {
                    "type": "heading",
                    "attrs": {"level": len(m.group(1))},
                    "content": _inline(m.group(2)),
                }
            )
            i += 1
            continue
        if _RULE_RE.fullmatch(s):
            blocks.append({"type": "horizontalRule"})
            i += 1
            continue
        if s.startswith(">"):
            blocks.append(
                {
                    "type": "blockquote",
                    "content": [
                        {
                            "type": "paragraph",
                            "content": _inline(s.lstrip("> ").strip()),
                        }
                    ],
                }
            )
            i += 1
            continue
        ordered_match = _ORDERED_RE.match(s)
        ordered = ordered_match is not None
        bulleted = bool(_BULLET_RE.match(s))
        if ordered or bulleted:
            items: list[JSONNode] = []
            list_start = int(ordered_match.group(1)) if ordered_match is not None else 1
            # 任务列表与无序列表共用 "- " 前缀，须先判任务，
            # 否则 "[ ]" 会被当成正文文本，勾选状态丢失。
            task_list = not ordered and bool(_TASK_RE.match(s))
            while i < len(lines):
                cur = lines[i].strip()
                if task_list:
                    mt = _TASK_RE.match(cur)
                    if not mt:
                        break
                    items.append(
                        {
                            "type": "taskItem",
                            "attrs": {"checked": mt.group(1).lower() == "x"},
                            "content": [
                                {"type": "paragraph", "content": _inline(mt.group(2))}
                            ],
                        }
                    )
                    i += 1
                    continue
                # 普通列表里出现任务项：收块，交给外层按任务列表另起一块，
                # 避免混合列表把勾选态吞成正文。
                if not ordered and _TASK_RE.match(cur):
                    break
                mo = _ORDERED_RE.match(cur) if ordered else _BULLET_RE.match(cur)
                if not mo:
                    break
                item_text = mo.group(2) if ordered else mo.group(1)
                list_item: JSONNode = {
                    "type": "listItem",
                    "content": [
                        {"type": "paragraph", "content": _inline(item_text)}
                    ],
                }
                if ordered:
                    list_item["attrs"] = {"number": int(mo.group(1))}
                items.append(list_item)
                i += 1
            block: JSONNode = {
                "type": (
                    "orderedList" if ordered else ("taskList" if task_list else "bulletList")
                ),
                "content": items,
            }
            if ordered:
                block["attrs"] = {"start": list_start}
            blocks.append(block)
            continue
        if (
            s.startswith("|")
            and i + 1 < len(lines)
            and _TABLE_SEP_RE.match(lines[i + 1].strip())
        ):
            header = [c.strip() for c in s.strip("|").split("|")]
            i += 2
            rows: list[list[str]] = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                rows.append(
                    [c.strip() for c in lines[i].strip().strip("|").split("|")]
                )
                i += 1
            trows: list[JSONNode] = [
                {
                    "type": "tableRow",
                    "content": [_cell(c, True) for c in header],
                }
            ]
            trows += [
                {
                    "type": "tableRow",
                    "content": [_cell(c, False) for c in row],
                }
                for row in rows
            ]
            blocks.append({"type": "table", "content": trows})
            continue
        if s.startswith("!["):
            degraded.append(s[:60])
        elif not _strip_html_tags(s)[0].strip():
            # 整行只有 HTML 标签（如孤立的 </div>、<!-- 注 -->）：剥完无正文，不留空段。
            i += 1
            continue
        blocks.append({"type": "paragraph", "content": _inline(s)})
        i += 1
    return ensure_node_ids({"type": "doc", "content": blocks}), degraded


def _node_to_md(node: JSONNode) -> str:
    typ = node.get("type")
    text = _plain(node)
    if typ == "heading":
        level = int((node.get("attrs") or {}).get("level", 1))
        return "#" * level + " " + _inline_to_md(node.get("content") or [])
    if typ == "horizontalRule":
        return "---"
    if typ == "codeBlock":
        lang = (node.get("attrs") or {}).get("language", "")
        return f"```{lang}\n{text}\n```"
    if typ == "blockquote":
        return "\n".join(
            "> " + _node_to_md(c) for c in node.get("content") or []
        )
    if typ == "taskList":
        out = []
        for item in node.get("content") or []:
            checked = bool((item.get("attrs") or {}).get("checked"))
            inner = " ".join(
                _node_to_md(c) for c in item.get("content") or []
            )
            out.append(("- [x] " if checked else "- [ ] ") + inner)
        return "\n".join(out)
    if typ in ("bulletList", "orderedList"):
        ordered = typ == "orderedList"
        start = int((node.get("attrs") or {}).get("start", 1)) if ordered else 1
        out = []
        for offset, item in enumerate(node.get("content") or []):
            number = (
                int((item.get("attrs") or {}).get("number", start + offset))
                if ordered else 1
            )
            if ordered:
                prefix = (
                    f"{cn_number(number)}、"
                    if ORDERED_MARKER == "chinese_legal"
                    else f"{number}. "
                )
            else:
                prefix = "- "
            inner = " ".join(
                _node_to_md(c) for c in item.get("content") or []
            )
            out.append(prefix + inner)
        return "\n".join(out)
    if typ == "table":
        rows = []
        for r_i, row in enumerate(node.get("content") or []):
            cells = [
                _cell_md(c) for c in row.get("content") or []
                if isinstance(c, dict)
            ]
            rows.append("| " + " | ".join(cells) + " |")
            if r_i == 0:
                rows.append("| " + " | ".join("---" for _ in cells) + " |")
        return "\n".join(rows)
    return _inline_to_md(node.get("content") or []) or text


def doc_to_markdown(content: JSONNode) -> str:
    """只读派生：JSONContent → Markdown（I5，不回写 DocEvent）。

    纯换行段落（``<br>`` 独占行留下的空行）渲染后只剩空白，直接丢弃：
    保留它会在回写给 AI 的文稿上下文里堆出连续多个空行。
    """
    parts: list[str] = []
    for node in content.get("content") or []:
        if not isinstance(node, dict):
            continue
        rendered = _node_to_md(node).strip()
        if rendered:
            parts.append(rendered)
    return "\n\n".join(parts).strip() + "\n"


def structure_summary(content: JSONNode, *, budget_chars: int = 1200) -> str:
    """按 nodeId 输出结构摘要，供 ContextBlock 在预算内注入（§7 / P3-05）。"""
    lines = []
    for node in content.get("content") or []:
        if not isinstance(node, dict):
            continue
        nid = (node.get("attrs") or {}).get(NODE_ID_ATTR, "-")
        typ = node.get("type", "?")
        preview = _plain(node).replace("\n", " ")[:40]
        lines.append(f"{nid} {typ}  {preview}")
    text = "\n".join(lines)
    if len(text) > budget_chars:
        text = text[:budget_chars] + "\n... [truncated=true]"
    return text
