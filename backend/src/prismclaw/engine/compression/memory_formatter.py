from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from prismclaw.schema.content.context import ContextBlock
from prismclaw.schema.content.evidence import ContextGraph, EvidencePacket
from prismclaw.schema.memory.memory_types import format_memory_header

# NOTE (SDD context-governance S3a/S3b, 2026-08-21): 注入区块加"事实引用
# 指令行"的方案已被消融实验否决 — 真实系统 A/B 各 3 轮, Kafka 陈述
# 0/6, 指令无任何增益。根因不是转述纪律, 而是同主题冲突条目(W4): 库中
# 同时存在"含 Kafka"与"不含 Kafka"两版技术栈事实, 模型面对冲突对差异
# 项弃权(极简对照: 单版本注入 3/3 正确陈述 Kafka)。修复走 W4 提取纪律
# + 冲突条目收敛, 不走注入侧 prompt。

# 记忆行头 `[type|8位id]`。id 是模型对这条记忆发起 archive / search 的唯一
# 回指键——没有它，模型只能看到内容而无法操作。行头格式由 schema 层单点定义，
# L1 索引行与 L2/L3 注入行共用（此前两处各写一份，L2 那份连 id 都没有）。
_MEMORY_HEADER_ID_RE = re.compile(r"(?m)^- \[[^\]\s|]+\|([0-9a-f]{8})\]")


def _memory_line(entry_type: object, entry_id: object, content: object) -> str:
    return f"- {format_memory_header(entry_type, entry_id)} {content}"


def injected_memory_ids(blocks: Iterable[ContextBlock]) -> set[str]:
    """取回本轮已以正文注入的条目 id（8 位短 id）。

    <memory_index> 是「还没进正文的条目」清单；已进正文的条目再在索引里
    出现一次，等于用稀缺位置复读同一段文字。id 从渲染结果里反解，而不是
    从 packets 推断——packets 头部还有 anchor 包（source_ref 是 block.id，
    不是记忆 id），且被预算裁掉的块不在 packets 里而在 layout 里。
    """
    ids: set[str] = set()
    for block in blocks:
        source = getattr(block, "source", "") or ""
        if source in ("memory_facts", "memory_procedures"):
            ids.update(_MEMORY_HEADER_ID_RE.findall(getattr(block, "content", "") or ""))
    return ids


class MemoryFormatter:
    @staticmethod
    def format_packet_sections(
        packets: list[EvidencePacket],
    ) -> list[tuple[str, str]]:
        memory_packets = [packet for packet in packets if packet.kind == "memory"]
        archive_entries = [packet for packet in packets if packet.kind in {"archive", "artifact"}]
        if not memory_packets and not archive_entries:
            return []
        sections: list[tuple[str, str]] = []
        # L2/L3 只差包裹标签，行头格式必须一致——否则 `[type|8位id]` 回指键
        # 在一层成立、另一层不成立，archive 只能对一半记忆生效。
        for layer, wrapper, inner in (
            ("L2", "memory_facts", "facts"),
            ("L3", "memory_procedures", "procedures"),
        ):
            selected = [
                packet for packet in memory_packets if str(packet.layer or "").upper() == layer
            ]
            if not selected:
                continue
            lines = [f"<{wrapper}>", f"<{inner}>"]
            lines.extend(
                _memory_line(
                    packet.provenance.get("entry_type"),
                    packet.source_ref,
                    packet.content,
                )
                for packet in selected
            )
            lines.extend([f"</{inner}>", f"</{wrapper}>"])
            sections.append((wrapper, "\n".join(lines)))
        if archive_entries:
            lines = ["<memory_archives>", "<archives>"]
            for packet in archive_entries:
                archive_kind = None
                if packet.kind == "artifact":
                    archive_kind = _normalize_archive_kind_label(
                        packet.metadata.get("artifact_kind")
                        or packet.provenance.get("artifact_kind")
                        or packet.title
                    )
                session_id = str(packet.provenance.get("session_id", "") or "")
                sid_short = session_id.split(":")[-1][:12]
                similarity = packet.metadata.get("similarity")
                score = packet.metadata.get("score")
                sim_str = (
                    f"{similarity:.2f}"
                    if isinstance(similarity, (int, float)) and not isinstance(similarity, bool)
                    else "?"
                )
                score_str = (
                    f"{score:.2f}"
                    if isinstance(score, (int, float)) and not isinstance(score, bool)
                    else "?"
                )
                graph_group_id = packet.metadata.get("graph_group_id")
                if archive_kind:
                    extra = f"|group={str(graph_group_id)[:10]}" if graph_group_id else ""
                    payload = packet.metadata.get("payload", {})
                    payload_hint = (
                        _artifact_payload_hint(payload) if isinstance(payload, dict) else ""
                    )
                    hint = f" {payload_hint}" if payload_hint else ""
                    lines.append(
                        f"- [kind={archive_kind}|session={sid_short}|sim={sim_str}"
                        f"|score={score_str}{extra}] {packet.content}{hint}"
                    )
                else:
                    lines.append(f"- [session={sid_short}|sim={sim_str}] {packet.content}")
            lines.extend(["</archives>", "</memory_archives>"])
            sections.append(("memory_archives", "\n".join(lines)))
        return sections

    @classmethod
    def format_blocks_from_packets(
        cls,
        packets: list[EvidencePacket],
        *,
        graph: ContextGraph | None = None,
    ) -> list[ContextBlock]:
        sections = cls.format_packet_sections(packets)
        blocks: list[ContextBlock] = []
        graph_meta = (
            {
                "graph_id": graph.graph_id,
                "packet_count": len(graph.packets),
                "edge_count": len(graph.edges),
            }
            if graph is not None
            else None
        )
        for name, text in sections:
            priority = "medium"
            if name == "memory_facts":
                priority = "high"
            elif name == "memory_archives":
                priority = "low"
            packet_ids = [
                packet.packet_id
                for packet in packets
                if (
                    name == "memory_facts"
                    and packet.kind == "memory"
                    and str(packet.layer or "").upper() == "L2"
                )
                or (
                    name == "memory_procedures"
                    and packet.kind == "memory"
                    and str(packet.layer or "").upper() == "L3"
                )
                or (name == "memory_archives" and packet.kind in {"archive", "artifact"})
            ]
            blocks.append(
                ContextBlock(
                    id=name,
                    zone="dynamic",
                    source=name,
                    content=text,
                    stability="volatile",
                    priority=priority,
                    cacheable=False,
                    truncatable=True,
                    metadata={
                        "wrapper": "memory_context",
                        "evidence_packet_ids": packet_ids,
                        "context_graph": graph_meta,
                    },
                )
            )
        return blocks


def _normalize_archive_kind_label(value: object) -> str | None:
    artifact_kind = str(value or "").strip().lower()
    if not artifact_kind:
        return None
    if artifact_kind in {"archive", "pattern", "graph", "relation"}:
        return f"rem-{artifact_kind}"
    return artifact_kind


def _artifact_payload_hint(payload: dict[str, Any]) -> str:
    keys = []
    for candidate in ("entities", "patterns", "relations", "topics", "open_questions"):
        value = payload.get(candidate)
        if isinstance(value, list) and value:
            keys.append(f"{candidate}={len(value)}")
    return f"({' '.join(keys)})" if keys else ""
