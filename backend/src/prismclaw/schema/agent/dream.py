"""Dream subsystem contracts.

Protocol for dream dispatch queue operations.

契约数据形状（原 engine/dream/dispatch/dispatch.py 迁入）：DreamDispatchJob。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal, Protocol

DreamDispatchKind = Literal["light", "nightly"]


@dataclass(slots=True)
class DreamDispatchJob:
    stream_id: str
    session_key: str
    job_kind: DreamDispatchKind
    enqueued_at: float
    nightly_window_start_at: float | None = None
    nightly_window_end_at: float | None = None
    attempt_count: int = 0
    last_error: str | None = None
    retry_at: float | None = None


class DreamDispatchProtocol(Protocol):
    """
    Protocol for dream dispatch — duck-typing compatible with
    dream/dispatch.RedisDreamDispatchQueue.
    """

    async def ensure_group(self) -> None:
        """Ensure the consumer group exists."""
        ...

    async def enqueue(self, job: DreamDispatchJob) -> bool:
        """Enqueue a dream job."""
        ...

    async def read(
        self,
        consumer_name: str,
        *,
        count: int = 10,
        block_ms: int = 1000,
    ) -> list[DreamDispatchJob]:
        """Read pending jobs from the queue."""
        ...

    async def ack(self, job: DreamDispatchJob) -> None:
        """Acknowledge a processed job."""
        ...

    async def fail(self, job: DreamDispatchJob, *, reason: str | None = None) -> dict[str, Any]:
        """Mark a job as failed."""
        ...

    async def stats(self) -> dict[str, Any]:
        """Return queue statistics."""
        ...
