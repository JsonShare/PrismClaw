"""归档/产物段的渲染契约。

这段此前零测试：`format_packet_sections` 的归档分支依赖
`_normalize_archive_kind_label` / `_artifact_payload_hint` 两个模块级函数，
而它们位于文件末尾，一次「清理死代码」的整段裁剪就能把它们带走——测试
不跑这条分支，删除后 py_compile 也照样通过。这里固定输出形态即固定依赖。
"""

from __future__ import annotations

from prismclaw.engine.compression.memory_formatter import MemoryFormatter
from prismclaw.schema.content.evidence import EvidencePacket


def _artifact() -> EvidencePacket:
    return EvidencePacket(
        packet_id="artifact:a1",
        kind="artifact",
        source="memory_archives",
        title="pattern",
        content="用户偏好先灰度再全量",
        layer="L4",
        source_ref="abcdef1234",
        provenance={"session_id": "web:sess-1234567890"},
        metadata={
            "artifact_kind": "pattern",
            "similarity": 0.42,
            "score": 0.31,
            "graph_group_id": "g-1234567890abc",
            "payload": {"entities": ["a", "b"], "topics": ["t"]},
        },
    )


def _archive() -> EvidencePacket:
    return EvidencePacket(
        packet_id="archive:a2",
        kind="archive",
        source="memory_archives",
        title="archive",
        content="旧会话摘要",
        layer="L4",
        provenance={"session_id": "web:abcd"},
        metadata={"similarity": 0.5},
    )


def test_artifact_line_carries_kind_similarity_group_and_payload_hint() -> None:
    sections = dict(MemoryFormatter.format_packet_sections([_artifact()]))
    line = sections["memory_archives"].splitlines()[2]

    assert line == (
        "- [kind=rem-pattern|session=sess-1234567|sim=0.42|score=0.31|group=g-12345678]"
        " 用户偏好先灰度再全量 (entities=2 topics=1)"
    )


def test_plain_archive_line_keeps_session_and_similarity() -> None:
    sections = dict(MemoryFormatter.format_packet_sections([_archive()]))
    line = sections["memory_archives"].splitlines()[2]

    assert line == "- [session=abcd|sim=0.50] 旧会话摘要"


def test_archive_section_is_ordered_after_memory_sections() -> None:
    memory = EvidencePacket(
        packet_id="memory:m1",
        kind="memory",
        source="memory_l2",
        title="L2 fact",
        content="kafka 部署要先迁移 schema",
        layer="L2",
        source_ref="abcdef1234567890",
        provenance={"entry_type": "fact"},
    )
    names = [name for name, _ in MemoryFormatter.format_packet_sections([*[_archive()], memory])]

    assert names == ["memory_facts", "memory_archives"]
