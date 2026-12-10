"""派发白名单回归：新增的 expert_id 必须经 Redis Streams 往返不丢。

dispatch 使用显式字段白名单序列化 / 反序列化 SchedulerDispatchJob，
dataclass 新增字段若不在这里同步，执行层会静默拿到 None。
"""

from __future__ import annotations

from prismclaw.engine.scheduler.dispatch import RedisSchedulerDispatchQueue
from prismclaw.schema.scheduler.scheduler import SchedulerDispatchJob


class _FakeRedis:
    def __init__(self) -> None:
        self.groups: list[tuple] = []
        self.messages: list[dict] = []

    async def xgroup_create(self, stream, group, *, id, mkstream=False) -> None:
        self.groups.append((stream, group, id, mkstream))

    async def xadd(self, stream, fields) -> None:
        self.messages.append(fields)


def _job(expert_id: str | None) -> SchedulerDispatchJob:
    return SchedulerDispatchJob(
        run_id="r1",
        task_id="t1",
        task_name="n",
        instruction="i",
        user_id="u1",
        workspace_id="default",
        fired_at=0.0,
        expert_id=expert_id,
    )


async def test_expert_id_survives_enqueue_parse_roundtrip() -> None:
    redis = _FakeRedis()
    queue = RedisSchedulerDispatchQueue(redis)

    await queue.enqueue(_job("writer"))

    parsed = queue._parse_message("1-1", redis.messages[0])
    assert parsed is not None
    assert parsed.expert_id == "writer"


async def test_old_message_without_expert_id_still_parses() -> None:
    """旧消息没有该键：必须走 .get() 兼容，不能 KeyError 丢消息。"""
    queue = RedisSchedulerDispatchQueue(_FakeRedis())
    fields = {
        "run_id": "r1",
        "task_id": "t1",
        "task_name": "n",
        "instruction": "i",
        "user_id": "u1",
        "workspace_id": "default",
        "fired_at": "0.0",
    }

    parsed = queue._parse_message("1-2", fields)

    assert parsed is not None
    assert parsed.expert_id is None


async def test_empty_and_bytes_expert_id_normalize_to_optional_str() -> None:
    redis = _FakeRedis()
    queue = RedisSchedulerDispatchQueue(redis)

    await queue.enqueue(_job(None))
    fields = dict(redis.messages[0])
    assert fields["expert_id"] == ""  # Redis xadd 不接受 None
    assert queue._parse_message("1-3", fields).expert_id is None

    fields["expert_id"] = b"writer"  # 非 decode_responses 的客户端返回 bytes
    parsed = queue._parse_message("1-4", fields)
    assert parsed is not None
    assert parsed.expert_id == "writer"
