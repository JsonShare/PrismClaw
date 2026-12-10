from __future__ import annotations

from types import SimpleNamespace

import pytest

from prismclaw.engine.execution.control.kernel import TerminalReason
from prismclaw.engine.execution.loop import terminal as terminal_mod


@pytest.mark.asyncio
async def test_terminal_event_carries_current_review_decision(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rt = SimpleNamespace(
        tool_loop_state=None,
        completion_kernel=None,
        terminated_by=None,
        terminal_messages={},
    )
    state = SimpleNamespace(terminal_error=None)

    async def mark_blocked(*args: object, **kwargs: object) -> None:
        return None

    async def persist_snapshot(*args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr(terminal_mod, "mark_task_blocked", mark_blocked)
    monkeypatch.setattr(terminal_mod, "persist_snapshot_fn", persist_snapshot)

    await terminal_mod.terminate(
        rt,  # type: ignore[arg-type]
        state,  # type: ignore[arg-type]
        TerminalReason.BLOCKED_NO_PROGRESS,
        message="交付物未通过验收：缺少产物：outbox/report.docx",
        review_decision_id="task:review:abc",
    )

    error = state.terminal_error
    assert error.error_code == "blocked_no_progress"
    assert error.review_decision_id == "task:review:abc"
    assert error.message == "交付物未通过验收：缺少产物：outbox/report.docx"


@pytest.mark.asyncio
async def test_terminal_event_without_persisted_review_has_no_decision_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rt = SimpleNamespace(
        tool_loop_state=None,
        completion_kernel=None,
        terminated_by=None,
        terminal_messages={},
    )
    state = SimpleNamespace(terminal_error=None)

    async def noop(*args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr(terminal_mod, "mark_task_blocked", noop)
    monkeypatch.setattr(terminal_mod, "persist_snapshot_fn", noop)

    await terminal_mod.terminate(
        rt,  # type: ignore[arg-type]
        state,  # type: ignore[arg-type]
        TerminalReason.BLOCKED_NO_PROGRESS,
    )

    assert state.terminal_error.review_decision_id is None
