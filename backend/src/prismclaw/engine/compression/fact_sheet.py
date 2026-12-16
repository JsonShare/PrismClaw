"""Fact Sheet — 结构化事实层，永不压缩、永不丢弃。

核心思想：对话历史层可压缩（有损），事实层只追加/更新（无损）。
每次压缩后，完整 Fact Sheet 被注入 LLM 上下文，确保关键事实
在任意压缩深度下都可恢复。

设计决策：
  - 存储：通过 CustomEntry("fact_sheet") 持久化到 ConversationTree
  - 注入：压缩时 + 查询时完整注入，不依赖摘要继承
"""

from __future__ import annotations

import logging

from prismclaw.schema.session import (
    CustomEntry,
    SessionTree,
    _CustomPayloadFactSheet,
    generate_entry_id,
)
from prismclaw.schema.shared.sanitize_injection import sanitize_before_context_injection

logger = logging.getLogger(__name__)

# P3-FUS-01: L3 Fact Sheet 推送前脱敏


# ── Fact Sheet 读写 ─────────────────────────────────────────────


def load_fact_sheet(tree: SessionTree) -> dict[str, str]:
    """从 SessionTree 中加载最新的 Fact Sheet。

    遍历 tree.entries，找到所有 fact_sheet 类型的 CustomEntry，
    合并其 facts（后者覆盖前者，保证最新值）。
    """
    facts: dict[str, str] = {}
    for entry_id in tree.order:
        entry = tree.entries.get(entry_id)
        if not isinstance(entry, CustomEntry):
            continue
        if getattr(entry, "custom_type", "") != "fact_sheet":
            continue
        # get_typed_data() for fact_sheet returns the 'data' dict
        # which contains {'custom_type': 'fact_sheet', 'facts': {...}}
        raw = entry.data
        if not isinstance(raw, dict):
            continue
        entry_facts = raw.get("facts")
        if not isinstance(entry_facts, dict):
            continue
        # VOID 标记的键从事实表中移除（已确认作废）
        for k, v in entry_facts.items():
            if v == "VOID":
                facts.pop(k, None)
            else:
                facts[k] = v
    return facts


def save_fact_sheet(tree: SessionTree, facts: dict[str, str], parent_id: str | None = None) -> str:
    """将 Fact Sheet 增量保存到 SessionTree。

    只追加变更项（与现有事实表的 diff），避免全量重复。
    返回新 entry 的 ID。
    """
    existing = load_fact_sheet(tree)
    # 计算增量
    diff: dict[str, str] = {}
    for k, v in facts.items():
        if existing.get(k) != v:
            diff[k] = v
    # 移除已不存在的键
    for k in existing:
        if k not in facts:
            diff[k] = "VOID"

    if not diff:
        return ""  # 无变更

    payload = _CustomPayloadFactSheet(custom_type="fact_sheet", facts=diff)
    existing_ids = set(tree.entries.keys())
    entry_id = generate_entry_id(existing_ids)
    entry = CustomEntry(
        id=entry_id,
        type="custom",
        custom_type="fact_sheet",
        data=payload.model_dump(),
        parent_id=parent_id or tree.leaf_id or "",
    )
    tree.append(entry)
    return entry.id


def render_fact_sheet_text(facts: dict[str, str]) -> str:
    """将 Fact Sheet 渲染为可读文本，供 LLM 注入。

    P3-FUS-01: L3 Fact Sheet 推送前对每个值执行 Safe Harbor 脱敏，
    防止事实层将 PHI（姓名、MRN、SSN）直接暴露给 LLM。
    """
    if not facts:
        return ""
    lines = ["[FACT SHEET — 不可变事实，必须完整保留]"]
    for k, v in sorted(facts.items()):
        # 对 value 脱敏，保留 key 不变（key 是结构化字段名，不包含 PHI）
        sanitized_value, _ = sanitize_before_context_injection(
            str(v), layer="L3", source="fact_sheet"
        )
        lines.append(f"  {k}: {sanitized_value}")
    raw = "\n".join(lines)
    # 再整体扫一次防止 header 被污染
    final, _ = sanitize_before_context_injection(raw, layer="L3", source="fact_sheet")
    return final
