"""门控到点自动放行的两条不变量。

1. 定时器：到点才放行，用户先表态就撤销，同一条消息只放行一次。
2. 结果记录：``timeout`` 只清 pending，**不**累加 ``expert_recommend_skip_count``
   ——记成跳过会让推荐在两次走神后永久关闭（``should_attempt`` 的 >=2 阈值）。
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from prismclaw.app.web.chat import chat_auth, chat_runner
from prismclaw.app.web.chat.chat_runner import _gate_still_pending
from prismclaw.app.web.chat.gate_release import GateReleaseScheduler, gate_release
from prismclaw.app.web.protocol.messages import ChatSendMessage
from prismclaw.engine.experts.recommendation import GateInput, should_attempt
from prismclaw.engine.experts.selection import record_expert_gate_outcome
from prismclaw.schema.agent.session import MessageEntry, SessionHeader
from prismclaw.schema.content.streaming import ExpertRecommendGateEvent
from prismclaw.schema.session.types import SessionTree


class _MemStore:
    def __init__(self, tree: SessionTree | None) -> None:
        self.tree = tree
        self.committed: list[object] = []

    async def load(self, _session_id: str) -> SessionTree | None:
        return self.tree

    async def commit_events(self, events: list[object]) -> list[object]:
        self.committed.extend(events)
        return events


def _tree(*, pending: bool, client_message_id: str | None = "m1") -> SessionTree:
    entry = MessageEntry(
        id="u1",
        parent_id=None,
        role="user",
        content="押金两个月，另加转租条款。",
        client_message_id=client_message_id,
        pending_expert_gate=pending,
    )
    return SessionTree(
        header=SessionHeader(id="s1", workspace_id="w1", agent_id="a1"),
        entries={"u1": entry},
        order=["u1"],
        leaf_id="u1",
    )


# ── 到点放行的前置判据 ────────────────────────────────────────────────


def test_still_pending_true_while_gate_open() -> None:
    deps = SimpleNamespace(session_store=_MemStore(_tree(pending=True)))
    assert asyncio.run(_gate_still_pending(deps, "s1", "m1")) is True


def test_still_pending_false_after_decision() -> None:
    deps = SimpleNamespace(session_store=_MemStore(_tree(pending=False)))
    assert asyncio.run(_gate_still_pending(deps, "s1", "m1")) is False


def test_still_pending_false_when_entry_absent() -> None:
    deps = SimpleNamespace(session_store=_MemStore(_tree(pending=True)))
    assert asyncio.run(_gate_still_pending(deps, "s1", "other")) is False


def test_still_pending_false_without_store() -> None:
    assert asyncio.run(_gate_still_pending(SimpleNamespace(session_store=None), "s1", "m1")) is False


# ── 定时器 ────────────────────────────────────────────────────────────


def test_release_fires_after_delay() -> None:
    async def scenario() -> int:
        fired: list[str] = []

        async def release() -> None:
            fired.append("released")

        scheduler = GateReleaseScheduler(delay_s=0.01)
        scheduler.schedule(conversation_id="c1", client_message_id="m1", release=release)
        assert fired == []
        await asyncio.sleep(0.05)
        return len(fired)

    assert asyncio.run(scenario()) == 1


def test_cancel_before_deadline_suppresses_release() -> None:
    async def scenario() -> int:
        fired: list[str] = []

        async def release() -> None:
            fired.append("released")

        scheduler = GateReleaseScheduler(delay_s=0.05)
        scheduler.schedule(conversation_id="c1", client_message_id="m1", release=release)
        assert scheduler.cancel("c1", "m1") is True
        await asyncio.sleep(0.12)
        return len(fired)

    assert asyncio.run(scenario()) == 0


def test_cancel_is_idempotent() -> None:
    scheduler = GateReleaseScheduler(delay_s=0.05)

    async def scenario() -> tuple[bool, bool]:
        async def release() -> None:
            return None

        scheduler.schedule(conversation_id="c1", client_message_id="m1", release=release)
        first = scheduler.cancel("c1", "m1")
        second = scheduler.cancel("c1", "m1")
        await asyncio.sleep(0.1)
        return first, second

    assert asyncio.run(scenario()) == (True, False)


def test_reschedule_same_key_releases_once() -> None:
    async def scenario() -> int:
        fired: list[str] = []

        async def release() -> None:
            fired.append("released")

        scheduler = GateReleaseScheduler(delay_s=0.02)
        scheduler.schedule(conversation_id="c1", client_message_id="m1", release=release)
        scheduler.schedule(conversation_id="c1", client_message_id="m1", release=release)
        await asyncio.sleep(0.1)
        return len(fired)

    assert asyncio.run(scenario()) == 1


def test_release_failure_does_not_escape() -> None:
    async def scenario() -> int:
        async def release() -> None:
            raise RuntimeError("boom")

        scheduler = GateReleaseScheduler(delay_s=0.01)
        scheduler.schedule(conversation_id="c1", client_message_id="m1", release=release)
        await asyncio.sleep(0.05)
        return len(scheduler._tasks)

    # 异常由 done callback 记录，不冒泡进事件循环；索引也不留残余。
    assert asyncio.run(scenario()) == 0


# ── 结果记录：timeout 不是 skipped ────────────────────────────────────

def test_timeout_clears_pending_without_counting() -> None:
    store = _MemStore(_tree(pending=True))
    asyncio.run(record_expert_gate_outcome("s1", session_store=store, decision="timeout"))
    assert store.tree is not None
    assert store.tree.entries["u1"].pending_expert_gate is False
    assert store.tree.header.expert_recommend_skip_count == 0


def test_skipped_still_counts() -> None:
    store = _MemStore(_tree(pending=True))
    asyncio.run(record_expert_gate_outcome("s1", session_store=store, decision="skipped"))
    assert store.tree is not None
    assert store.tree.header.expert_recommend_skip_count == 1


# ── 放行消息的 wire 契约 ──────────────────────────────────────────────
# 这条最容易错、错了也最难看出来：必须复用原 client_message_id（否则 prepare 的
# 去重分支命中不了，同一个问题会在会话里出现两遍），必须带 timeout（否则会再触发
# 一次门控，30s 一圈无限循环），正文必须原样（用户发的是什么就跑什么）。


def test_release_message_reuses_client_id_and_marks_timeout(monkeypatch) -> None:
    captured: dict[str, object] = {}
    sent: list[object] = []

    monkeypatch.setattr(
        gate_release, "schedule", lambda **kwargs: captured.update(kwargs)
    )
    monkeypatch.setattr(chat_runner, "_gate_still_pending", _always_pending)

    async def _enqueue(_state: object, message: object) -> None:
        sent.append(message)

    monkeypatch.setattr(chat_auth, "enqueue_chat", _enqueue)

    msg = ChatSendMessage(conversation_id="c1", content="押金两个月", client_message_id="m1")
    chat_runner._schedule_gate_auto_release(
        state=object(),
        msg=msg,
        event=ExpertRecommendGateEvent(
            session_id="s1",
            message_entry_id="u1",
            text="押金两个月",
            candidates=[],
            client_message_id="m1",
        ),
        deps=object(),
        session_id="s1",
        session_queue=SimpleNamespace(_track_detached=lambda _task: None),
    )

    assert captured["client_message_id"] == "m1"
    assert captured["conversation_id"] == "c1"
    release = captured["release"]
    assert callable(release)
    asyncio.run(release())  # type: ignore[misc]

    assert len(sent) == 1
    assert sent[0].expert_recommend_decision == "timeout"
    assert sent[0].client_message_id == "m1"
    assert sent[0].content == "押金两个月"


def test_no_release_without_client_id(monkeypatch) -> None:
    captured: dict[str, object] = {}
    monkeypatch.setattr(
        gate_release, "schedule", lambda **kwargs: captured.update(kwargs)
    )
    chat_runner._schedule_gate_auto_release(
        state=object(),
        msg=ChatSendMessage(conversation_id="c1", content="x"),
        event=ExpertRecommendGateEvent(
            session_id="s1",
            message_entry_id="u1",
            text="x",
            candidates=[],
            client_message_id=None,
        ),
        deps=object(),
        session_id="s1",
        session_queue=SimpleNamespace(_track_detached=lambda _task: None),
    )
    assert captured == {}


def test_release_skipped_when_gate_already_settled(monkeypatch) -> None:
    captured: dict[str, object] = {}
    sent: list[object] = []

    monkeypatch.setattr(
        gate_release, "schedule", lambda **kwargs: captured.update(kwargs)
    )
    monkeypatch.setattr(chat_runner, "_gate_still_pending", _never_pending)

    async def _enqueue(_state: object, message: object) -> None:
        sent.append(message)

    monkeypatch.setattr(chat_auth, "enqueue_chat", _enqueue)

    chat_runner._schedule_gate_auto_release(
        state=object(),
        msg=ChatSendMessage(conversation_id="c1", content="x", client_message_id="m1"),
        event=ExpertRecommendGateEvent(
            session_id="s1",
            message_entry_id="u1",
            text="x",
            candidates=[],
            client_message_id="m1",
        ),
        deps=object(),
        session_id="s1",
        session_queue=SimpleNamespace(_track_detached=lambda _task: None),
    )
    asyncio.run(captured["release"]())  # type: ignore[misc]

    assert sent == []


async def _always_pending(*_args: object) -> bool:
    return True


async def _never_pending(*_args: object) -> bool:
    return False


# ── 防死循环：放行那一轮不得再次触发门控 ──────────────────────────────
# 否则 30s 一圈：放行 → 又门控 → 又放行，用户永远拿不到回答。


def _gate_input(decision: str | None) -> GateInput:
    return GateInput(
        header=SessionHeader(id="s1", workspace_id="w1", agent_id="a1"),
        request=SimpleNamespace(  # type: ignore[arg-type]
            user_message="押金两个月，另加转租条款。",
            unattended=False,
            confirmation_decision=None,
        ),
        deps=SimpleNamespace(session_queue=object()),  # type: ignore[arg-type]
        recovery_mode=False,
        recommend_decision=decision,  # type: ignore[arg-type]
        last_gated_text=None,
        shown_ids=frozenset(),
    )


def test_timeout_decision_does_not_regate() -> None:
    assert should_attempt(_gate_input("timeout")) is False


def test_plain_message_still_may_gate() -> None:
    """对照组：没有决策时门控照常可能发生——否则上一条断言可能是假阳性。"""
    assert should_attempt(_gate_input(None)) is True
