"""A：L1 索引按本轮检索的意图重排。

四条不变量：
1. 有查询向量时相关条目在前，无向量的条目退回时间序排尾（不是被丢掉）；
2. 向量来自**本轮检索**（`search()` 记在 store 上的 query_embedding），
   索引排序自己不向量化——否则每轮多打一次 embedding，且索引与
   `<memory_facts>` 会按两个不同的意图排序；
3. 无向量 / 打分失败 → 原样时间序（排序失败不能换来索引消失）；
4. 缓存里存的是未排序原对象——重排不得写回，否则下一轮继承上一轮的顺序。
"""

from __future__ import annotations

import pytest

from prismclaw.engine.compression.memory_retriever import MemoryRetriever
from prismclaw.schema.memory.memory_types import MemoryEntry

_TURN_VEC = [0.25, 0.5, 0.75]


def _entry(entry_id: str, content: str) -> MemoryEntry:
    return MemoryEntry(
        id=entry_id,
        layer="L1",
        type="fact",
        content=content,
        created_at=1.0,
        updated_at=1.0,
        status="active",
    )


def _entries() -> list[MemoryEntry]:
    # 时间序：新 → 旧
    return [
        _entry("newest", "无关的最近记忆"),
        _entry("kafka", "kafka 部署要先迁移 schema"),
        _entry("nostalgia", "旧的项目栈"),
    ]


class _Store:
    """只实现 L1 索引 + 按 id 打分；写 retrieval meta 由 search 完成。"""

    def __init__(self, entries: list[MemoryEntry], scores: dict[str, float]) -> None:
        self._entries = entries
        self._scores = scores
        self.rank_calls: list[tuple[list[str], list[float]]] = []
        self.rank_error: Exception | None = None
        self.last_memory_search_meta: dict[str, object] = {}

    async def index_get(self, session_key: str) -> list[MemoryEntry]:
        return list(self._entries)

    async def search(self, session_key: str, query: str, **kwargs: object) -> list[MemoryEntry]:
        self.last_memory_search_meta = {"query_embedding": _TURN_VEC}
        return list(self._entries)

    async def list_entries_by_status(
        self, session_key: str, statuses: list[str], *, limit: int = 500
    ) -> list[MemoryEntry]:
        return list(self._entries)

    async def rank_ids_by_query(
        self, session_key: str, ids: list[str], query_vec: list[float]
    ) -> dict[str, float]:
        self.rank_calls.append((list(ids), list(query_vec)))
        if self.rank_error is not None:
            raise self.rank_error
        return {entry_id: self._scores[entry_id] for entry_id in ids if entry_id in self._scores}


class _FakeSettings:
    search_l2_quota = 3
    search_l3_quota = 2
    archive_max_results = 0
    archive_enabled = False
    archive_min_similarity = 0.5


class _FakeStrategy:
    query_text = "task_goal: 迁移 kafka\nuser_request: kafka 迁移怎么做"
    memory_layers = ["L2", "L3"]
    per_layer_limits = {"L2": 3, "L3": 2}
    temporal_mode = "current_only"


class _FakeTaskProfile:
    requires_grounding = False
    prefers_tooling = False


async def _retrieve(retriever: MemoryRetriever) -> None:
    """走真实检索入口，把本轮查询向量写进 retriever。"""
    await retriever.retrieve_evidence(
        session_id="web:test",
        evidence_strategy=_FakeStrategy(),  # type: ignore[arg-type]
        task_profile=_FakeTaskProfile(),  # type: ignore[arg-type]
    )


def _retriever(store: _Store) -> MemoryRetriever:
    return MemoryRetriever(
        memory_store=store,  # type: ignore[arg-type]
        memory_settings=_FakeSettings(),  # type: ignore[arg-type]
    )


@pytest.mark.asyncio
async def test_relevant_entry_moves_to_front() -> None:
    store = _Store(_entries(), {"kafka": 0.9, "newest": 0.2})
    retriever = _retriever(store)
    await _retrieve(retriever)

    ranked = await retriever.get_l1_snapshot("web:test")

    assert [entry.id for entry in ranked] == ["kafka", "newest", "nostalgia"]
    # 无向量的条目排在末尾，但没有被丢弃
    assert "nostalgia" in [entry.id for entry in ranked]


@pytest.mark.asyncio
async def test_ranking_vector_is_the_one_retrieval_computed() -> None:
    store = _Store(_entries(), {"kafka": 0.9})
    retriever = _retriever(store)

    # 没有检索就没有向量：排序不发生，也不该自己向量化
    before = await retriever.get_l1_snapshot("web:test")
    assert [entry.id for entry in before] == ["newest", "kafka", "nostalgia"]
    assert store.rank_calls == []

    await _retrieve(retriever)
    await retriever.get_l1_snapshot("web:test")

    assert len(store.rank_calls) == 1
    assert store.rank_calls[0][1] == _TURN_VEC


@pytest.mark.asyncio
async def test_ranking_does_not_poison_cache() -> None:
    store = _Store(_entries(), {"kafka": 0.9})
    retriever = _retriever(store)
    await _retrieve(retriever)

    await retriever.get_l1_snapshot("web:test")
    await retriever.after_turn("web:test")
    plain = await retriever.get_l1_snapshot("web:test")

    # after_turn 清掉本轮向量后重读，顺序回到缓存里的原始时间序
    assert [entry.id for entry in plain] == ["newest", "kafka", "nostalgia"]


@pytest.mark.asyncio
async def test_ranking_failure_keeps_index_alive() -> None:
    store = _Store(_entries(), {"kafka": 0.9})
    store.rank_error = RuntimeError("pgvector down")
    retriever = _retriever(store)
    await _retrieve(retriever)

    ranked = await retriever.get_l1_snapshot("web:test")

    assert [entry.id for entry in ranked] == ["newest", "kafka", "nostalgia"]


@pytest.mark.asyncio
async def test_no_entries_means_no_work() -> None:
    store = _Store([], {"kafka": 0.9})
    retriever = _retriever(store)
    await _retrieve(retriever)

    assert await retriever.get_l1_snapshot("web:test") == []
    assert store.rank_calls == []
