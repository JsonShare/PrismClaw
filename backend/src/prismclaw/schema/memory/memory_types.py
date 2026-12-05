"""Memory data models — Pydantic BaseModel definitions.

Moved from prismclaw.schema.memory.entry to prismclaw.schema.memory
so that contracts can reference these models without creating a kernel→contracts
circular dependency.  kernel.memory.entry re-exports for backward compatibility.
"""

from __future__ import annotations

import time
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from prismclaw.schema.memory.classify import normalize_type

MemoryLayer = Literal["L1", "L2", "L3"]
L4ArtifactKind = Literal["archive", "pattern", "graph", "relation"]

#: 8 位短 id 长度：与 memory 工具的 entry_id 约定一致（取 UUID 前 8 位）。
MEMORY_SHORT_ID_CHARS = 8


def format_memory_header(entry_type: object, entry_id: object) -> str:
    """记忆行的回指头 ``[type|8位id]``。

    L1 索引行、``<memory_facts>``、``<memory_procedures>`` 三处必须用同一种
    记法：模型只有看到行头里的 id，才能对这条记忆发起 archive / search；
    三处格式不一致时，工具说明里的「记忆行中以 [type|8位id] 展示」就只在
    其中一处成立。
    """
    label = str(entry_type or "fact")
    short_id = str(entry_id or "")[:MEMORY_SHORT_ID_CHARS]
    return f"[{label}|{short_id}]" if short_id else f"[{label}]"


class MemoryEntry(BaseModel):
    id: str
    layer: MemoryLayer
    type: str
    content: str
    scope: str | None = None
    entity_key: str | None = None
    source_session_id: str | None = None
    source_refs: list[str] = Field(default_factory=list)
    created_at: float
    updated_at: float
    last_used_at: float | None = None
    use_count: int = 0
    status: str = "active"
    score: float | None = None
    origin_stage: str | None = None
    confidence: float | None = None
    stability_score: float | None = None
    cluster_id: str | None = None
    last_validated_at: float | None = None
    graph_group_id: str | None = None
    version_chain_id: str | None = None
    publish_state: str | None = None
    valid_from: float | None = None
    valid_to: float | None = None
    winner_flag: bool = True
    low_confidence: bool = False
    supersedes: list[str] = Field(default_factory=list)
    expires_at: float | None = None
    retrieval_path: str | None = None

    @field_validator("type", mode="before")
    @classmethod
    def _normalize_entry_type(cls, value: object) -> str:
        """normalize_type 单点把关（非兼容：非法值直接 raise）。"""
        return normalize_type(None if value is None else str(value))


class ArchiveEntry(BaseModel):
    id: str
    session_id: str
    summary: str
    created_at: float
    distance: float | None = None
    similarity: float | None = None
    low_confidence: bool = False


class L4ArtifactEntry(BaseModel):
    id: str
    artifact_kind: L4ArtifactKind
    session_id: str
    summary: str
    created_at: float
    updated_at: float | None = None
    graph_group_id: str | None = None
    source_refs: list[str] = Field(default_factory=list)
    origin_stage: str | None = None
    publish_state: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)
    score: float | None = None
    distance: float | None = None
    similarity: float | None = None
    low_confidence: bool = False


def build_archive_artifact_id(session_id: str) -> str:
    return f"archive:{session_id}"


def build_archive_artifact_entry(
    session_id: str,
    summary: str,
    *,
    created_at: float | None = None,
    updated_at: float | None = None,
    artifact_id: str | None = None,
    publish_state: str | None = "published",
    payload: dict[str, Any] | None = None,
    low_confidence: bool = False,
) -> L4ArtifactEntry:
    timestamp = float(created_at or time.time())
    return L4ArtifactEntry(
        id=artifact_id or build_archive_artifact_id(session_id),
        artifact_kind="archive",
        session_id=session_id,
        summary=summary,
        created_at=timestamp,
        updated_at=updated_at or timestamp,
        publish_state=publish_state,
        origin_stage="session_archive",
        payload=payload or {"source": "session_archive"},
        low_confidence=low_confidence,
    )


def archive_entry_from_artifact(entry: L4ArtifactEntry) -> ArchiveEntry:
    return ArchiveEntry(
        id=entry.id,
        session_id=entry.session_id,
        summary=entry.summary,
        created_at=entry.created_at,
        distance=entry.distance,
        similarity=entry.similarity,
        low_confidence=entry.low_confidence,
    )
