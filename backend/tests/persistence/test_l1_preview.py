"""T1-2 验收（SDD D6）：L1 结构化预览 + 淘汰权重。"""

from __future__ import annotations

import time

import pytest

from prismclaw.persistence.memory.composite import _build_l1_preview
from prismclaw.persistence.memory.redis_index import RedisL1Index, _eviction_rank
from prismclaw.schema.memory.memory_types import MemoryEntry


def _entry(
    entry_id: str,
    *,
    content: str,
    updated_at: float | None = None,
    confidence: float | None = 0.8,
    supersedes: list[str] | None = None,
) -> MemoryEntry:
    return MemoryEntry(
        id=entry_id,
        layer="L2",
        type="fact",
        content=content,
        created_at=1.0,
        updated_at=updated_at if updated_at is not None else time.time(),
        confidence=confidence,
        supersedes=supersedes or [],
    )


def test_preview_header_is_the_shared_memory_header() -> None:
    """行头 = schema 层单点定义的 `[type|8位id]`，与注入行逐字一致。

    subject（恒为正文前缀）与 age（写入瞬间恒为「刚刚」）已随 C′ 删除，
    行头只剩类型与短 id 两段。旧断言只查「包含首句」，把 subject 删掉后
    照样通过——假绿，所以这里对行头做全等比较。
    """
    content = "kafka 部署必须先迁移 schema。后续步骤见文档"
    preview = _build_l1_preview(_entry("e1a2b3c4", content=content))
    header, _, body = preview.partition("] ")
    assert header == "[fact|e1a2b3c4"
    assert body.startswith(content)  # 正文保留，语义不被腰斩


def test_preview_does_not_assert_freshness() -> None:
    """写入瞬间 updated_at == now，旧实现让每条新记忆永久显示「刚刚」。

    删掉年龄字段比修它更彻底：索引行不再承载时间，新鲜度由 memory search
    在结果里给出真实时间戳。
    """
    preview = _build_l1_preview(_entry("e2", content="第一句是主体。第二句与主体无关……"))
    assert "刚刚" not in preview
    assert "unknown" not in preview
    assert preview.startswith("[fact|e2] 第一句是主体")


class _FakeL1:
    def __init__(self) -> None:
        self.updated: list[MemoryEntry] = []

    async def index_update(self, session_key: str, entry: MemoryEntry) -> None:
        self.updated.append(entry)


class _FakeL2:
    async def store(self, session_key: str, entry: MemoryEntry) -> None:
        return None


@pytest.mark.asyncio
async def test_store_preserves_full_metadata_in_l1_mirror() -> None:
    from prismclaw.persistence.memory.composite import CompositeMemoryStore

    l1 = _FakeL1()
    store = CompositeMemoryStore(l1=l1, l2=_FakeL2())  # type: ignore[arg-type]
    entry = _entry(
        "e3",
        content="部署流程：先迁移再上线",
        confidence=0.95,
        supersedes=["older"],
    )
    await store.store("web:test", entry)
    mirrored = l1.updated[0]
    assert mirrored.layer == "L1"
    assert mirrored.supersedes == ["older"]  # 淘汰依据保真
    assert mirrored.confidence == 0.95
    assert mirrored.content.startswith("[fact|e3]")


def test_eviction_rank_superseded_first() -> None:
    new_but_superseded = _entry("a", content="x", updated_at=999.0, supersedes=["z"])
    old_normal = _entry("b", content="x", updated_at=1.0)
    assert _eviction_rank(new_but_superseded) < _eviction_rank(old_normal)


def test_eviction_rank_low_confidence_next() -> None:
    low_conf = _entry("a", content="x", confidence=0.2)
    high_conf = _entry("b", content="x", confidence=0.9)
    assert _eviction_rank(low_conf) < _eviction_rank(high_conf)


class _FakeRedis:
    def __init__(self, fields: dict[str, str]) -> None:
        self._fields = dict(fields)
        self.deleted: list[str] = []

    async def hgetall(self, key: str) -> dict[str, str]:
        return {k: v for k, v in self._fields.items()}

    async def hdel(self, key: str, *fields: str) -> int:
        self.deleted.extend(fields)
        for field in fields:
            self._fields.pop(field, None)
        return len(fields)

    async def hset(self, key: str, field: str, value: str) -> None:
        self._fields[field] = value

    async def expire(self, key: str, ttl: int) -> None:
        return None


@pytest.mark.asyncio
async def test_evict_prefers_superseded_over_recent() -> None:
    superseded = _entry("sup", content="x", updated_at=999.0, supersedes=["z"])
    normal = _entry("nrm", content="y", updated_at=1.0)
    fields = {e.id: e.model_dump_json() for e in (superseded, normal)}
    redis = _FakeRedis(fields)
    index = RedisL1Index(redis)  # type: ignore[arg-type]
    index._max_entries = 1
    await index._evict("k")
    # 被淘汰的必须是 superseded 条目（尽管它更新时间最新）
    assert "sup" in redis.deleted
    assert "nrm" not in redis.deleted


# ── 读边界隔离：单条损坏不得毒死整批（写边界仍严格） ─────────────────────


def _poisoned(field: str) -> str:
    """构造一条旧词表残留记录（type='procedures' 已非法）。"""
    return MemoryEntry.model_construct(
        id=field, layer="L1", type="procedures", content="x", created_at=1.0, updated_at=1.0
    ).model_dump_json()


@pytest.mark.asyncio
async def test_index_get_isolates_and_purges_poisoned_field() -> None:
    good = _entry("good", content="ok")
    redis = _FakeRedis({"good": good.model_dump_json(), "bad": _poisoned("bad")})
    index = RedisL1Index(redis)  # type: ignore[arg-type]

    entries = await index.index_get("k")

    assert [e.id for e in entries] == ["good"]  # 好条目照常返回
    assert "bad" in redis.deleted  # 坏字段就地清除，读取即自愈

    # 自愈后再次读取不再失败，且只返回剩余条目
    redis.deleted.clear()
    again = await index.index_get("k")
    assert [e.id for e in again] == ["good"]
    assert redis.deleted == []


@pytest.mark.asyncio
async def test_evict_purges_poisoned_field_so_writes_continue() -> None:
    """写入路径 index_update → _evict 不因坏字段停摆（否则 L1 永久锁死）。"""
    good = _entry("good", content="ok")
    redis = _FakeRedis({"good": good.model_dump_json(), "bad": _poisoned("bad")})
    index = RedisL1Index(redis)  # type: ignore[arg-type]

    await index.index_update("k", _entry("new", content="fresh"))

    assert "bad" in redis.deleted
    assert "new" in redis._fields  # 新条目成功写入
