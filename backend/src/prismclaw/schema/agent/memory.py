"""Memory gateway contracts.

Protocol for memory write arbitration.

契约数据形状（原 engine/memory/gateway.py 迁入）：GatewayResult。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from prismclaw.schema.memory.memory_types import MemoryEntry


@dataclass
class GatewayResult:
    """仲裁结果（决策明细已由 engine 侧 _audit 落库，结果对象只回传裁决）。"""

    decision: str
    executed: bool
    mode: str
    notes: list[str] = field(default_factory=list)


class MemoryGatewayProtocol(Protocol):
    """
    Protocol for memory write gateway — duck-typing compatible with
    engine/memory/gateway.MemoryWriteGateway.
    """

    async def submit(
        self,
        session_key: str,
        candidate: MemoryEntry,
        *,
        source: str = "memorize",
    ) -> GatewayResult:
        """Submit a memory candidate for arbitration and possible storage."""
        ...
