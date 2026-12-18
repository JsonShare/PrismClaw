from __future__ import annotations

from collections.abc import Callable
from types import TracebackType
from typing import Any, cast

import redis.asyncio as aioredis

from prismclaw.persistence.session.base import serialize_entry
from prismclaw.persistence.session.redis import RedisSessionStore
from prismclaw.schema.session.types import SessionTree


class _FakeLockManager:
    async def acquire(self, _key: str, ttl_ms: int = 30_000, *, owner: str = "") -> str:
        _ = ttl_ms, owner
        return "token"

    async def release(self, _key: str, _token: str) -> bool:
        return True

    async def renew(self, _key: str, _token: str, ttl_ms: int = 30_000) -> bool:
        _ = ttl_ms
        return True

    async def owner_of(self, _key: str) -> str | None:
        return None


class _FakePipeline:
    def __init__(self, client: _FakeRedisClient) -> None:
        self._client = client
        self._ops: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []

    async def __aenter__(self) -> _FakePipeline:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self._ops.clear()

    def __getattr__(self, name: str) -> Callable[..., _FakePipeline]:
        def _enqueue(*args: object, **kwargs: object) -> _FakePipeline:
            self._ops.append((name, args, kwargs))
            return self

        return _enqueue

    async def execute(self) -> list[Any]:
        results: list[Any] = []
        for name, args, kwargs in self._ops:
            method = getattr(self._client, name)
            results.append(await method(*args, **kwargs))
        self._ops.clear()
        return results


class _FakeRedisClient:
    def __init__(self) -> None:
        self._kv: dict[str, Any] = {}
        self._hashes: dict[str, dict[str, Any]] = {}
        self._lists: dict[str, list[Any]] = {}
        self._zsets: dict[str, dict[str, float]] = {}

    def pipeline(self, *, transaction: bool = False) -> _FakePipeline:
        _ = transaction
        return _FakePipeline(self)

    async def set(self, key: str, value: str | int, ex: int | None = None) -> bool:
        _ = ex
        self._kv[key] = value
        return True

    async def get(self, key: str) -> str | int | None:
        return self._kv.get(key)

    async def incr(self, key: str, amount: int = 1) -> int:
        value = int(self._kv.get(key, 0) or 0) + amount
        self._kv[key] = value
        return value

    async def expire(self, key: str, ttl: int) -> bool:
        _ = key, ttl
        return True

    async def hgetall(self, key: str) -> dict[Any, Any]:
        return dict(self._hashes.get(key, {}))

    async def hset(
        self,
        key: str,
        field: str | None = None,
        value: str | int | None = None,
        *,
        mapping: dict[str, Any] | None = None,
    ) -> int:
        bucket = self._hashes.setdefault(key, {})
        if mapping is not None:
            bucket.update(mapping)
            return len(mapping)
        assert field is not None
        bucket[field] = value
        return 1

    async def hsetnx(self, key: str, field: str, value: object) -> int:
        bucket = self._hashes.setdefault(key, {})
        if field in bucket:
            return 0
        bucket[field] = value
        return 1

    async def hget(self, key: str, field: str) -> object | None:
        return self._hashes.get(key, {}).get(field)

    async def hdel(self, key: str, field: str) -> int:
        bucket = self._hashes.get(key, {})
        existed = field in bucket
        bucket.pop(field, None)
        return int(existed)

    async def hvals(self, key: str) -> list[Any]:
        return list(self._hashes.get(key, {}).values())

    async def lrange(self, key: str, start: int, end: int) -> list[Any]:
        values = self._lists.get(key, [])
        if end == -1:
            end = len(values) - 1
        return list(values[start : end + 1])

    async def rpush(self, key: str, *values: str) -> int:
        bucket = self._lists.setdefault(key, [])
        bucket.extend(values)
        return len(bucket)

    async def zadd(self, key: str, mapping: dict[str, float]) -> int:
        bucket = self._zsets.setdefault(key, {})
        for member, score in mapping.items():
            bucket[member] = float(score)
        return len(mapping)

    async def zrevrangebyscore(
        self,
        key: str,
        _max_score: str,
        _min_score: str,
        *,
        start: int = 0,
        num: int | None = None,
    ) -> list[str]:
        bucket = self._zsets.get(key, {})
        ordered = [
            item[0] for item in sorted(bucket.items(), key=lambda item: item[1], reverse=True)
        ]
        if num is None:
            return ordered[start:]
        return ordered[start : start + num]

    async def zrem(self, key: str, *members: str) -> int:
        # 与真实 redis-py 对齐：zrem(name, *values) 单/多成员均支持。
        # list_session_history 惰性 GC 走 zrem(key, *dead_ids) 多成员，
        # 单成员签名会让该调用 TypeError 被吞、惰性 GC 永不生效。
        bucket = self._zsets.get(key, {})
        removed = 0
        for member in members:
            removed += int(member in bucket)
            bucket.pop(member, None)
        return removed

    async def delete(self, *keys: str) -> int:
        removed = 0
        for key in keys:
            removed += int(self._kv.pop(key, None) is not None)
            removed += int(self._hashes.pop(key, None) is not None)
            removed += int(self._lists.pop(key, None) is not None)
            removed += int(self._zsets.pop(key, None) is not None)
        return removed


class FakeRedisSessionStore(RedisSessionStore):
    def __init__(self) -> None:
        super().__init__(
            cast(aioredis.Redis, _FakeRedisClient()),
            _FakeLockManager(),
            ttl_seconds=604_800,
            key_prefix="test:",
        )

    async def save_header(self, tree: SessionTree) -> None:
        await super().save_header(tree)
        entries_key = self._entries_key(tree.header.id)
        order_key = self._order_key(tree.header.id)
        leaf_key = self._leaf_key(tree.header.id)
        await self._client.delete(entries_key, order_key, leaf_key)
        if tree.entries:
            async with self._client.pipeline(transaction=False) as pipe:
                for entry_id, entry in tree.entries.items():
                    pipe.hset(entries_key, entry_id, serialize_entry(entry))
                for entry_id in tree.order:
                    pipe.rpush(order_key, entry_id)
                if tree.leaf_id is not None:
                    pipe.set(leaf_key, tree.leaf_id)
                await pipe.execute()
