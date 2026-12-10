from __future__ import annotations

from types import SimpleNamespace
from typing import NoReturn

import pytest

from prismclaw.engine.execution.control.kernel import (
    Decision,
    LoopEvent,
    TerminalReason,
)
from prismclaw.engine.execution.loop import continue_ as continue_mod
from prismclaw.engine.execution.state import governance as governance_mod
from prismclaw.schema.agent.types import RunRequest


@pytest.mark.asyncio
async def test_terminal_review_audit_failure_does_not_skip_terminate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = SimpleNamespace(
        initial_task_spec=None,
        completion_state=SimpleNamespace(
            ledger=[],
            jobs={},
            ensure_base_contract=lambda *args, **kwargs: None,
        ),
        completion_kernel=SimpleNamespace(
            last_review=None,
            decide=lambda event: Decision(
                "TERMINATE", TerminalReason.BUDGET_ITERATIONS
            ),
        ),
        completion_config=SimpleNamespace(),
        abort_event=None,
        task_runtime=SimpleNamespace(task_id="pt:root"),
        request=RunRequest(
            session_id="s1",
            workspace_id="w1",
            agent_id="a1",
            user_message="继续",
            request_id="run-1",
            sandbox_policy=SimpleNamespace(),
        ),
        terminated_by=None,
    )
    state = SimpleNamespace(
        terminal_error=None,
        prepared_turn=None,
        ledger=SimpleNamespace(evidence_ledger=[]),
    )
    terminate_calls: list[TerminalReason] = []

    async def fail_persist(*args: object, **kwargs: object) -> NoReturn:
        raise OSError("session store unavailable")

    async def terminate(
        rt: object,
        loop_state: object,
        reason: TerminalReason,
        **kwargs: object,
    ) -> None:
        terminate_calls.append(reason)

    monkeypatch.setattr(
        "prismclaw.engine.execution.state.governance._persist_review_record",
        fail_persist,
    )
    monkeypatch.setattr(continue_mod._terminal, "terminate", terminate)

    decision = await continue_mod.should_continue(
        runtime,  # type: ignore[arg-type]
        state,  # type: ignore[arg-type]
        None,
        event=LoopEvent(site="post"),
    )

    assert decision.verdict == "TERMINATE"
    assert decision.code == TerminalReason.BUDGET_ITERATIONS
    assert terminate_calls == [TerminalReason.BUDGET_ITERATIONS]


def _preflight_runtime(decision: Decision) -> SimpleNamespace:
    return SimpleNamespace(
        deps=SimpleNamespace(config=SimpleNamespace()),
        request=RunRequest(
            session_id="s1",
            workspace_id="w1",
            agent_id="a1",
            user_message="继续",
            request_id="run-1",
            sandbox_policy=SimpleNamespace(),
        ),
        tree=None,
        task_runtime=SimpleNamespace(task_id="pt:root"),
        evidence_ledger=[],
        tool_loop_state=SimpleNamespace(frozen_tools=()),
        state_machine=SimpleNamespace(retry_counts_view=lambda: {}),
        tool_ctx=None,
        completion_state=SimpleNamespace(jobs={}),
        completion_kernel=SimpleNamespace(
            state=SimpleNamespace(jobs={}, contract=None, repairs=0),
            last_review=None,
            decide=lambda event: decision,
        ),
    )


async def _run_preflight_governance(
    monkeypatch: pytest.MonkeyPatch, decision: Decision
) -> object:
    async def fail_persist(*args: object, **kwargs: object) -> NoReturn:
        raise OSError("session store unavailable")

    monkeypatch.setattr(governance_mod, "_persist_review_record", fail_persist)
    monkeypatch.setattr(
        "prismclaw.engine.execution.dispatch.response_handling.decide_no_tool_turn",
        lambda **kwargs: SimpleNamespace(
            classification="final",
            action="accept",
            tools_available=False,
            finalization_hint=None,
        ),
    )
    return await governance_mod.evaluate_no_tool_governance(
        _preflight_runtime(decision),  # type: ignore[arg-type]
        response=SimpleNamespace(text=""),
        event=LoopEvent(site="preflight", is_stop=True),
        kernel=_preflight_runtime(decision).completion_kernel,  # type: ignore[arg-type]
        response_policy=SimpleNamespace(),
        prepared_turn=SimpleNamespace(tools_for_llm=()),
        total_input_tokens=0,
        total_output_tokens=0,
        total_cache_creation_tokens=0,
        total_cache_read_tokens=0,
    )


@pytest.mark.asyncio
async def test_preflight_terminal_audit_failure_returns_terminal_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    decision = Decision("TERMINATE", TerminalReason.BUDGET_ITERATIONS)

    result = await _run_preflight_governance(monkeypatch, decision)  # type: ignore[arg-type]

    assert result.decision is decision
    assert result.terminal_code == TerminalReason.BUDGET_ITERATIONS


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("verdict", "code"),
    [("COMPLETE", "complete_open"), ("REPAIR", "contract_unmet")],
)
async def test_preflight_nonterminal_audit_failure_is_not_swallowed(
    monkeypatch: pytest.MonkeyPatch, verdict: str, code: str
) -> None:
    decision = Decision(verdict, code)

    with pytest.raises(OSError, match="session store unavailable"):
        await _run_preflight_governance(monkeypatch, decision)  # type: ignore[arg-type]
