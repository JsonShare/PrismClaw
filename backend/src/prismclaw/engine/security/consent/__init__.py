"""consent 子域 — 声明驱动同意管理。

ConsentRecord / ConsentCheckResult 数据形状已迁至 prismclaw.schema.agent.security，
本包不再 re-export（契约一律从 schema 取）。
"""

from prismclaw.engine.security.consent.consent_gate import (
    ConsentGate,
    InMemoryConsentStore,
)
from prismclaw.engine.security.consent.redis_consent_store import RedisConsentStore

__all__ = [
    "InMemoryConsentStore",
    "ConsentGate",
    "RedisConsentStore",
]
