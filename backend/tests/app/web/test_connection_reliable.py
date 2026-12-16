"""send_event_reliable：终态事件统一可靠投递的契约。

验证重试策略单一真源、成功即止、穷尽失败可观测；不装配真实 WebSocket。
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from prismclaw.app.web import connection as conn


@pytest.mark.asyncio
async def test_reliable_returns_immediately_on_success():
    state = object()
    with patch.object(conn, "send_event", new_callable=AsyncMock) as send:
        send.return_value = (7, True)
        seq, sent = await conn.send_event_reliable(state, "event:outbox", "c1", {"files": []})
    assert (seq, sent) == (7, True)
    assert send.await_count == 1


@pytest.mark.asyncio
async def test_reliable_retries_until_delivered():
    state = object()
    responses = [(1, False), (2, False), (3, True)]
    with (
        patch.object(conn, "send_event", new_callable=AsyncMock) as send,
        patch.object(conn.asyncio, "sleep", new_callable=AsyncMock) as sleep,
    ):
        send.side_effect = responses
        seq, sent = await conn.send_event_reliable(
            state, "event:outbox", "c1", {}, backoff=(0.01, 0.01)
        )
    assert (seq, sent) == (3, True)
    assert send.await_count == 3
    assert sleep.await_count == 2
    assert [c.args[0] for c in sleep.await_args_list] == [0.01, 0.01]


@pytest.mark.asyncio
async def test_reliable_exhausts_backoff_and_returns_false():
    state = object()
    backoff = (0.01, 0.02)
    with (
        patch.object(conn, "send_event", new_callable=AsyncMock) as send,
        patch.object(conn.asyncio, "sleep", new_callable=AsyncMock) as sleep,
        patch.object(conn.logger, "warning") as warn,
    ):
        send.return_value = (9, False)
        seq, sent = await conn.send_event_reliable(state, "event:outbox", "c1", {}, backoff=backoff)
    assert (seq, sent) == (9, False)
    assert send.await_count == len(backoff) + 1
    assert sleep.await_count == len(backoff)
    warn.assert_called_once()
    assert "event:outbox" in warn.call_args.args


@pytest.mark.asyncio
async def test_reliable_reuses_same_payload_on_retry():
    state = object()
    payload = {"message_id": "m1", "files": ["outbox/a/x.md"]}
    with (
        patch.object(conn, "send_event", new_callable=AsyncMock) as send,
        patch.object(conn.asyncio, "sleep", new_callable=AsyncMock),
    ):
        send.side_effect = [(1, False), (2, True)]
        await conn.send_event_reliable(state, "event:outbox", "c1", payload, backoff=(0.01,))
    assert send.await_count == 2
    for call in send.await_args_list:
        assert call.args[3] == payload
