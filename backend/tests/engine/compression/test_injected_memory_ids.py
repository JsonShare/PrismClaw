"""B′：从已注入的 facts/procedures 块反解 id，供 <memory_index> 去重。

索引要排除「已经以正文出现过」的条目，判据只能来自真正渲染进上下文的文本：
packets 头部混着 anchor（source_ref 是 block.id，不是记忆 id），而被预算裁掉
的块不在 packets 里。所以测试必须走**生产路径** `format_blocks_from_packets`
——早先版本的用例改在 `format_sections` 上断言，而那整条路径已无生产调用方，
断言全绿也不代表线上有 id 可解。
"""

from __future__ import annotations

from prismclaw.engine.compression.memory_formatter import (
    MemoryFormatter,
    injected_memory_ids,
)
from prismclaw.schema.content.context import ContextBlock
from prismclaw.schema.content.evidence import EvidencePacket


def _packet(
    entry_id: str,
    content: str,
    *,
    layer: str = "L2",
    entry_type: str = "fact",
    kind: str = "memory",
) -> EvidencePacket:
    return EvidencePacket(
        packet_id=f"memory:{entry_id}",
        kind=kind,
        source=f"memory_{layer.lower()}",
        title=f"{layer} {entry_type}",
        content=content,
        layer=layer,
        source_ref=entry_id,
        provenance={"entry_type": entry_type},
    )


def _block(source: str, content: str) -> ContextBlock:
    return ContextBlock(id=f"{source}-1", source=source, content=content, zone="dynamic")


def test_ids_are_parsed_from_the_production_block_path() -> None:
    blocks = MemoryFormatter.format_blocks_from_packets(
        [
            _packet("abcdef1234567890", "kafka 部署要先迁移 schema"),
            _packet("fedcba9876543210", "发布流程：先灰度", layer="L3", entry_type="procedure"),
        ]
    )

    assert injected_memory_ids(blocks) == {"abcdef12", "fedcba98"}


def test_l2_facts_line_carries_an_addressable_id() -> None:
    """没有 id 的 facts 行模型无法 archive/search——回指键必须与索引一致。"""
    sections = dict(
        MemoryFormatter.format_packet_sections([_packet("abcdef1234567890", "事实正文")])
    )
    assert "- [fact|abcdef12] 事实正文" in sections["memory_facts"]


def test_procedure_line_uses_the_same_header_as_facts() -> None:
    sections = dict(
        MemoryFormatter.format_packet_sections(
            [_packet("fedcba9876543210", "先灰度再全量", layer="L3", entry_type="procedure")]
        )
    )
    assert "- [procedure|fedcba98] 先灰度再全量" in sections["memory_procedures"]


def test_archive_block_ids_are_not_treated_as_memory_ids() -> None:
    blocks = MemoryFormatter.format_blocks_from_packets(
        [_packet("deadbeefdeadbeef", "归档摘要", layer="L4", kind="archive")]
    )
    assert injected_memory_ids(blocks) == set()


def test_unrelated_blocks_are_ignored() -> None:
    blocks = [
        _block("archive_summary", "[fact|deadbeef] 归档摘要不是记忆行"),
        _block("memory_facts", "- [fact|0123abcd] 真事实"),
    ]
    assert injected_memory_ids(blocks) == {"0123abcd"}


def test_non_hex_or_partial_ids_do_not_match() -> None:
    blocks = [_block("memory_facts", "- [fact|entry-00] 非标准 id")]
    assert injected_memory_ids(blocks) == set()


def test_header_lookalikes_inside_prose_do_not_match() -> None:
    """正文里偶然出现 `[fact|deadbeef]` 不是行头，不能算作已注入。"""
    blocks = [_block("memory_facts", "- [fact|0123abcd] 他提到过 [fact|deadbeef] 这个格式")]
    assert injected_memory_ids(blocks) == {"0123abcd"}
