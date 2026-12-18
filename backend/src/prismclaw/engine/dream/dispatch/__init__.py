"""Dream dispatch — queue, lock, scheduling, and boundary.

DreamDispatchJob 数据形状已迁至 prismclaw.schema.agent.dream，本包不再 re-export。
"""

from __future__ import annotations

from .boundary import DreamBoundary, DreamEnqueueBoundary, DreamEnqueueResult
from .dispatch import (
    DreamDispatchConsumer,
    RedisDreamDispatchQueue,
    build_light_dispatch_job,
    build_nightly_dispatch_job,
)
from .lock import (
    DistributedDreamLease,
    DistributedDreamLockProvider,
    DreamExecutionLease,
    DreamLockProvider,
)
from .scheduler import DreamScheduler

__all__ = [
    "DistributedDreamLease",
    "DistributedDreamLockProvider",
    "DreamBoundary",
    "DreamDispatchConsumer",
    "DreamEnqueueBoundary",
    "DreamEnqueueResult",
    "DreamExecutionLease",
    "DreamLockProvider",
    "DreamScheduler",
    "RedisDreamDispatchQueue",
    "build_light_dispatch_job",
    "build_nightly_dispatch_job",
]
