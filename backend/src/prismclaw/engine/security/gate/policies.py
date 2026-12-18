"""policies — 聚合防护。

（WorkspaceTag / DataResidency 已迁 schema/content/workspace，此处不再保留定义或转发；
WorkspaceTag 校验器随批 3 删除——全仓零调用方的死代码。）
"""

from __future__ import annotations

from collections.abc import Awaitable
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from prismclaw.engine.security.gate.types import AggregateStoreProtocol
from prismclaw.schema.content.workspace import SandboxTier

if TYPE_CHECKING:
    import redis.asyncio as aioredis

# ── aggregate_guard ─────────────────────────────────────────────────────────


class AggregateAction(StrEnum):
    """聚合防护动作。"""

    ALLOW = "allow"  # 未超阈值
    WARN = "warn"  # 接近阈值（80%）
    ESCALATE = "escalate"  # 超过阈值，升档
    BLOCK = "block"  # 超过硬上限，阻断


@dataclass(frozen=True)
class AggregateThreshold:
    """单个计数器的阈值配置。"""

    counter: str
    soft_threshold: int  # 超过此值 → WARN → ESCALATE
    hard_threshold: int  # 超过此值 → BLOCK
    window_seconds: int  # 滑动窗口时长
    escalate_tier: SandboxTier = SandboxTier.TIGHT  # 升档目标


@dataclass(frozen=True)
class AggregateDecision:
    """聚合防护决策。"""

    action: AggregateAction
    counter: str
    current_count: int
    threshold: int
    escalate_tier: SandboxTier | None = None
    reason: str = ""


# ── 默认阈值配置 ──────────────────────────────────────────────────────

DEFAULT_THRESHOLDS: list[AggregateThreshold] = [
    AggregateThreshold(
        counter="restricted_rows_exported_1h",
        soft_threshold=25,
        hard_threshold=50,
        window_seconds=3600,
        escalate_tier=SandboxTier.TIGHT,
    ),
    AggregateThreshold(
        counter="emails_sent_1h",
        soft_threshold=20,
        hard_threshold=40,
        window_seconds=3600,
        escalate_tier=SandboxTier.TIGHT,
    ),
    AggregateThreshold(
        counter="network_bytes_out_1h",
        soft_threshold=50_000_000,  # 50MB
        hard_threshold=100_000_000,  # 100MB
        window_seconds=3600,
        escalate_tier=SandboxTier.TIGHT,
    ),
]


class SessionAggregateGuard:
    """Session 级聚合防护。

    基于 AggregateStoreProtocol 的滑动窗口计数器实现。
    支持 Redis 后端（生产）和 InMemoryAggregateStore（开发/测试）。
    """

    def __init__(
        self,
        store: AggregateStoreProtocol,
        *,
        thresholds: list[AggregateThreshold] | None = None,
    ) -> None:
        self._store = store
        self._thresholds = {t.counter: t for t in (thresholds or DEFAULT_THRESHOLDS)}

    async def check(
        self,
        session_id: str,
        counter: str,
        delta: int = 1,
    ) -> AggregateDecision:
        """检查计数器是否超过阈值。

        原子递增 + 阈值检查，返回 AggregateDecision。
        """
        threshold_config = self._thresholds.get(counter)
        if threshold_config is None:
            # 未知计数器：不限制
            return AggregateDecision(
                action=AggregateAction.ALLOW,
                counter=counter,
                current_count=0,
                threshold=0,
                reason="unknown_counter",
            )

        # Use async check_and_incr if available (Redis), else sync fallback
        if hasattr(self._store, "async_check_and_incr"):
            current_count, exceeded = await self._store.async_check_and_incr(
                key=f"{session_id}:{counter}",
                window_seconds=threshold_config.window_seconds,
                threshold=threshold_config.hard_threshold,
            )
        else:
            current_count, exceeded = self._store.check_and_incr(
                session_id=session_id,
                counter=counter,
                threshold=threshold_config.hard_threshold,
                window_seconds=threshold_config.window_seconds,
                delta=delta,
            )

        # 硬上限阻断
        if current_count > threshold_config.hard_threshold:
            return AggregateDecision(
                action=AggregateAction.BLOCK,
                counter=counter,
                current_count=current_count,
                threshold=threshold_config.hard_threshold,
                reason=(
                    f"aggregate_block: {counter}={current_count} > "
                    f"hard_threshold={threshold_config.hard_threshold}"
                ),
            )

        # 软阈值升档
        if current_count > threshold_config.soft_threshold:
            return AggregateDecision(
                action=AggregateAction.ESCALATE,
                counter=counter,
                current_count=current_count,
                threshold=threshold_config.soft_threshold,
                escalate_tier=threshold_config.escalate_tier,
                reason=(
                    f"aggregate_escalate: {counter}={current_count} > "
                    f"soft_threshold={threshold_config.soft_threshold}"
                ),
            )

        # 接近阈值告警（80%）
        warn_threshold = int(threshold_config.soft_threshold * 0.8)
        if current_count >= warn_threshold:
            return AggregateDecision(
                action=AggregateAction.WARN,
                counter=counter,
                current_count=current_count,
                threshold=warn_threshold,
                reason=(
                    f"aggregate_warn: {counter}={current_count} approaching "
                    f"soft_threshold={threshold_config.soft_threshold}"
                ),
            )

        return AggregateDecision(
            action=AggregateAction.ALLOW,
            counter=counter,
            current_count=current_count,
            threshold=threshold_config.soft_threshold,
        )

    def get_count(self, session_id: str, counter: str) -> int:
        """获取当前计数。"""
        return self._store.get(session_id, counter)

    def reset(self, session_id: str) -> None:
        """重置会话计数器。"""
        self._store.reset(session_id)


class RedisAggregateStore(AggregateStoreProtocol):
    """Redis 分布式聚合存储（多节点 Swarm 安全）。

    使用 Redis Pipeline INCRBY + EXPIRE 实现原子计数器，
    确保多节点部署下的计数一致性。
    """

    def __init__(
        self, redis_url: str = "redis://localhost:6379/0", *, key_prefix: str = "prismclaw:agg:"
    ) -> None:
        self._redis_url = redis_url
        self._key_prefix = key_prefix
        self._redis: aioredis.Redis | None = None

    async def _get_redis(self) -> aioredis.Redis:
        if self._redis is None:
            try:
                import redis.asyncio as aioredis

                self._redis = aioredis.from_url(self._redis_url)
            except ImportError:
                raise RuntimeError("redis package not installed; run: pip install redis") from None
        return self._redis

    # ── Sync AggregateStoreProtocol 接口（fallback，不适用于 Redis）──────

    def increment(self, session_id: str, counter: str, delta: int = 1) -> int:
        raise NotImplementedError(
            "RedisAggregateStore does not support sync increment; use async_check_and_incr"
        )

    def get(self, session_id: str, counter: str) -> int:
        raise NotImplementedError("RedisAggregateStore does not support sync get")

    def reset(self, session_id: str) -> None:
        raise NotImplementedError("RedisAggregateStore does not support sync reset")

    def check_and_incr(
        self, session_id: str, counter: str, threshold: int, window_seconds: int, delta: int = 1
    ) -> tuple[int, bool]:
        raise NotImplementedError(
            "RedisAggregateStore does not support sync check_and_incr; use async_check_and_incr"
        )

    # ── Async 接口 ──────────────────────────────────────────────────────

    async def async_check_and_incr(
        self, key: str, window_seconds: int, threshold: int
    ) -> tuple[int, bool]:
        """原子递增 + 阈值检查（Redis Pipeline）。"""
        r = await self._get_redis()
        full_key = f"{self._key_prefix}{key}"
        async with r.pipeline() as pipe:
            pipe.incrby(full_key, 1)
            pipe.expire(full_key, window_seconds)
            executed: Awaitable[list[Any]] = pipe.execute()
            results = await executed
            current = int(results[0])
            exceeded = current > threshold
            return current, exceeded

    async def close(self) -> None:
        if self._redis:
            await self._redis.close()


def create_aggregate_store(
    store_type: str = "memory", *, redis_url: str = "", key_prefix: str = "prismclaw:agg:"
) -> AggregateStoreProtocol:
    """聚合存储工厂。"""
    if store_type == "redis":
        return RedisAggregateStore(redis_url=redis_url, key_prefix=key_prefix)
    from prismclaw.engine.security.gate.types import InMemoryAggregateStore

    return InMemoryAggregateStore()
