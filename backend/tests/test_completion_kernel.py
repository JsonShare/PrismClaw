"""CompletionKernel / BudgetPolicy / RecoveryPolicy 决策表。

只断言新路径：预算 → 恢复 → 契约 → 准则 → 修复额度。
准则评估用真实 ``ArtifactScanner``（临时目录），不桩化文件系统。
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from prismclaw.engine.execution.checkpoint.models import LoopState
from prismclaw.engine.execution.control.artifacts import ArtifactScanner
from prismclaw.engine.execution.control.budget import (
    BudgetConfig,
    BudgetPhase,
    BudgetPolicy,
    BudgetSignal,
    BudgetState,
)
from prismclaw.engine.execution.control.completion import (
    CompletionContract,
    CompletionReviewer,
    Criterion,
)
from prismclaw.engine.execution.control.kernel import (
    CompletionKernel,
    CompletionState,
    Decision,
    LoopEvent,
    RecoveryPolicy,
)
from prismclaw.schema.agent.task_runtime import EvidenceRecord
from prismclaw.schema.agent.task_types import DeliveryContract, TaskSpec
from tests.support import review_contract_json

RUN_ID = "run-1"
SESSION_ID = "s1"
TASK_ID = "s:t1"


def _kernel(
    root: Path,
    *,
    contract: CompletionContract | None,
    max_steps: int | None = None,
    steps_spent: int = 0,
    limit: int = 3,
    chain: tuple[str, ...] = (),
) -> CompletionKernel:
    return CompletionKernel(
        state=CompletionState(task_id=TASK_ID, contract=contract),
        reviewer=CompletionReviewer(ArtifactScanner(root)),
        budget=BudgetPolicy(BudgetConfig(max_steps=max_steps)),
        loop_state=LoopState(steps_spent=steps_spent),
        recovery=RecoveryPolicy(limit=limit, chain=chain),
        run_id=RUN_ID,
        session_id=SESSION_ID,
        task_id=TASK_ID,
    )


def _write(root: Path, rel: str, text: str = "x") -> None:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def _evidence(path: str) -> list[EvidenceRecord]:
    return [
        EvidenceRecord(
            evidence_id="e1",
            task_id=TASK_ID,
            run_id=RUN_ID,
            session_id=SESSION_ID,
            tool_name="write_file",
            status="ok",
            wrote_paths=[path],
            origin="main",
        ),
    ]


def _member_evidence(
    evidence_id: str,
    status: str,
    *,
    submission: str = "accepted",
    run_id: str = RUN_ID,
    member_task_id: str | None = None,
    agent_id: str | None = None,
    agent_name: str | None = None,
    lifecycle: str | None = None,
    created_at_epoch_ms: int | None = None,
) -> EvidenceRecord:
    member = {
        "task_id": member_task_id or f"pt-{evidence_id}",
        "run_id": f"child-run-{evidence_id}",
        "submission_status": submission,
        "handoff_status": status,
        "agent_id": agent_id,
        "agent_name": agent_name,
        "lifecycle": lifecycle,
    }
    return EvidenceRecord(
        evidence_id=evidence_id,
        task_id=TASK_ID,
        run_id=run_id,
        session_id=SESSION_ID,
        tool_name="sub_agent",
        status="ok",
        origin="subagent",
        created_at_epoch_ms=created_at_epoch_ms or 1000,
        delivery_facts={
            "members": [{key: value for key, value in member.items() if value is not None}]
        },
    )


def test_latest_accepted_member_input_need_blocks_open_completion(tmp_path: Path) -> None:
    kernel = _kernel(tmp_path, contract=None)
    kernel.state.ledger.append(_member_evidence("e1", "needs_user_input"))
    decision = kernel.decide(LoopEvent(site="preflight", is_stop=True))
    assert decision.verdict == "TERMINATE"
    assert decision.code == "needs_user_input"

    # 非停手的工具回合不提前终止，Lead 仍可继续组织处理。
    proceed = kernel.decide(LoopEvent(site="post", is_stop=False))
    assert proceed.verdict == "PROCEED"


def test_newer_resolved_handoff_clears_earlier_input_need(tmp_path: Path) -> None:
    kernel = _kernel(tmp_path, contract=None)
    kernel.state.ledger.extend(
        [
            _member_evidence("e1", "needs_user_input", member_task_id="pt:intake"),
            _member_evidence("e2", "completed", member_task_id="pt:intake"),
        ]
    )
    decision = kernel.decide(LoopEvent(site="preflight", is_stop=True))
    assert (decision.verdict, decision.code) == ("COMPLETE", "complete_open")


def test_another_member_completion_does_not_clear_intake_question(tmp_path: Path) -> None:
    kernel = _kernel(tmp_path, contract=None)
    kernel.state.ledger.extend(
        [
            _member_evidence("e1", "needs_user_input", member_task_id="pt:intake"),
            _member_evidence("e2", "completed", member_task_id="pt:research"),
        ]
    )
    decision = kernel.decide(LoopEvent(site="preflight", is_stop=True))
    assert decision.code == "needs_user_input"


def test_rejected_or_other_run_member_wait_state_does_not_block(tmp_path: Path) -> None:
    kernel = _kernel(tmp_path, contract=None)
    kernel.state.ledger.extend(
        [
            _member_evidence("e1", "blocked", submission="rejected"),
            _member_evidence("e2", "needs_user_input", run_id="old-run"),
        ]
    )
    decision = kernel.decide(LoopEvent(site="preflight", is_stop=True))
    assert decision.verdict == "COMPLETE"


def test_persistent_agent_followup_task_clears_stale_wait(tmp_path: Path) -> None:
    kernel = _kernel(tmp_path, contract=None)
    kernel.state.ledger.extend(
        [
            _member_evidence(
                "e1",
                "needs_user_input",
                member_task_id="pt:first",
                agent_id="ag:intake",
                agent_name="intake-counsel",
                lifecycle="persistent",
            ),
            _member_evidence(
                "e2",
                "completed",
                member_task_id="pt:followup",
                agent_id="ag:intake",
                agent_name="intake-counsel",
                lifecycle="persistent",
                created_at_epoch_ms=2000,
            ),
        ]
    )
    decision = kernel.decide(LoopEvent(site="preflight", is_stop=True))
    assert (decision.verdict, decision.code) == ("COMPLETE", "complete_open")


def test_persistent_control_followup_supersedes_wait_without_handoff(tmp_path: Path) -> None:
    kernel = _kernel(tmp_path, contract=None)
    kernel.state.ledger.extend(
        [
            _member_evidence(
                "e1",
                "needs_user_input",
                member_task_id="pt:waiting",
                agent_id="ag:intake",
                lifecycle="persistent",
            ),
            EvidenceRecord(
                evidence_id="control-1",
                task_id=TASK_ID,
                run_id=RUN_ID,
                session_id=SESSION_ID,
                tool_name="subagent_control",
                status="ok",
                origin="subagent",
                created_at_epoch_ms=2000,
                delivery_facts={
                    "members": [
                        {
                            "task_id": "pt:waiting",
                            "agent_id": "ag:intake",
                            "lifecycle": "persistent",
                            "submission_status": "control_followup",
                            "execution_status": "control_send",
                        }
                    ]
                },
            ),
        ]
    )
    decision = kernel.decide(LoopEvent(site="preflight", is_stop=True))
    assert decision.code == "complete_open"


def test_parallel_one_shot_same_role_keeps_distinct_wait_units(tmp_path: Path) -> None:
    kernel = _kernel(tmp_path, contract=None)
    kernel.state.ledger.extend(
        [
            _member_evidence(
                "e1",
                "needs_user_input",
                member_task_id="pt:case-a",
                agent_name="intake-counsel",
                lifecycle="one_shot",
            ),
            _member_evidence(
                "e2",
                "completed",
                member_task_id="pt:case-b",
                agent_name="intake-counsel",
                lifecycle="one_shot",
                created_at_epoch_ms=2000,
            ),
        ]
    )
    decision = kernel.decide(LoopEvent(site="preflight", is_stop=True))
    assert decision.code == "needs_user_input"


def test_plain_question_stays_open_with_unsettled_write(tmp_path: Path) -> None:
    from prismclaw.schema.agent.task_runtime import BackgroundJobState

    kernel = _kernel(tmp_path, contract=None)
    kernel.state.jobs["write-current"] = BackgroundJobState(
        job_id="write-current",
        kind="write",
        status="running",
        run_id=RUN_ID,
        session_id=SESSION_ID,
    )
    decision = kernel.decide(LoopEvent(site="preflight", is_stop=True))
    assert (decision.verdict, decision.code) == ("COMPLETE", "complete_open")


def test_current_run_descendant_session_write_blocks_contracted_delivery(
    tmp_path: Path,
) -> None:
    from prismclaw.schema.agent.task_runtime import BackgroundJobState

    kernel = _kernel(
        tmp_path,
        contract=CompletionContract((Criterion("file_exists", "outbox/a.md"),)),
    )
    _write(tmp_path, "outbox/a.md")
    kernel.state.ledger = _evidence("outbox/a.md")
    kernel.state.jobs["write-child"] = BackgroundJobState(
        job_id="write-child",
        kind="write",
        status="running",
        run_id=RUN_ID,
        session_id=f"{SESSION_ID}#sub:child-1",
    )
    decision = kernel.decide(LoopEvent(site="preflight", is_stop=True))
    assert decision.code == "blocked_background_job"


def test_same_run_other_or_missing_session_does_not_block_delivery(tmp_path: Path) -> None:
    from prismclaw.schema.agent.task_runtime import BackgroundJobState

    kernel = _kernel(
        tmp_path,
        contract=CompletionContract((Criterion("file_exists", "outbox/a.md"),)),
    )
    _write(tmp_path, "outbox/a.md")
    kernel.state.ledger = _evidence("outbox/a.md")
    for index, session_id in enumerate(("s-other", "")):
        kernel.state.jobs[f"write-session-{index}"] = BackgroundJobState(
            job_id=f"write-session-{index}",
            kind="write",
            status="running",
            run_id=RUN_ID,
            session_id=session_id,
        )

    decision = kernel.decide(LoopEvent(site="preflight", is_stop=True))

    assert decision.code == "complete_verified"


def test_other_run_write_job_does_not_block_contracted_delivery(tmp_path: Path) -> None:
    from prismclaw.schema.agent.task_runtime import BackgroundJobState

    kernel = _kernel(
        tmp_path,
        contract=CompletionContract((Criterion("file_exists", "outbox/a.md"),)),
    )
    _write(tmp_path, "outbox/a.md")
    kernel.state.ledger = _evidence("outbox/a.md")
    kernel.state.jobs["write-old"] = BackgroundJobState(
        job_id="write-old",
        kind="write",
        status="running",
        run_id="other-run",
        session_id=SESSION_ID,
    )
    decision = kernel.decide(LoopEvent(site="preflight", is_stop=True))
    assert decision.code == "complete_verified"


# ---------------------------------------------------------------------------
# 预算：唯一先于一切的硬边界
# ---------------------------------------------------------------------------


def test_budget_iterations_terminates_before_completion(tmp_path: Path) -> None:
    kernel = _kernel(tmp_path, contract=None, max_steps=5, steps_spent=5)
    decision = kernel.decide(LoopEvent(site="preflight", iteration=5))
    assert (decision.verdict, decision.code) == ("TERMINATE", "budget_iterations")


def test_budget_near_limit_is_signal_not_termination() -> None:
    """90% 只发信号，不改变裁决——终止只看剩余量为 0。"""
    policy = BudgetPolicy(BudgetConfig(max_steps=20))
    # 18/20 = 90% 已到预警线，但 turns_left=2 尚未进入最后一轮。
    state = BudgetState.of(LoopState(steps_spent=18))
    decision = policy.evaluate(state, phase=BudgetPhase.DECIDE, now=0.0)
    assert decision.should_stop is False
    assert decision.signals == (BudgetSignal.RUN_BUDGET_NEAR_LIMIT,)


def test_budget_unlimited_never_fires(tmp_path: Path) -> None:
    kernel = _kernel(tmp_path, contract=None, max_steps=None, steps_spent=999)
    for iteration in (0, 10, 999):
        assert kernel.decide(LoopEvent(site="post", iteration=iteration)).verdict == "PROCEED"


# ---------------------------------------------------------------------------
# 恢复策略：可自愈故障产 RESTART，不可自愈故障只给一次重规划
# ---------------------------------------------------------------------------


def test_all_blocked_restarts_once_then_terminates(tmp_path: Path) -> None:
    """全拒不可自愈：第一次给一次重规划，第二次直接终态（旧实现空转至 limit）。"""
    kernel = _kernel(tmp_path, contract=None, limit=3)
    first = kernel.decide(LoopEvent(site="all_blocked", iteration=0))
    assert (first.verdict, first.code) == ("RESTART", "all_tools_denied")
    assert [gap.code for gap in first.gaps] == ["all_tools_denied_retry"]

    second = kernel.decide(LoopEvent(site="all_blocked", iteration=1))
    assert second.verdict == "TERMINATE"
    assert second.code == "blocked_tools_denied"
    assert [gap.code for gap in second.gaps] == ["all_tools_denied"]

    # 终态稳定：额度已用尽，后续全拒不得再回到 RESTART
    assert kernel.decide(LoopEvent(site="all_blocked", iteration=2)).verdict == "TERMINATE"


def test_recovery_chain_cleared_only_by_executed_tool_turn(tmp_path: Path) -> None:
    kernel = _kernel(tmp_path, contract=None, limit=3)
    kernel.decide(LoopEvent(site="all_blocked", iteration=0))  # 第一次 RESTART
    # preflight（未执行工具）不再清零，否则全拒熔断永远不触发
    kernel.decide(LoopEvent(site="preflight", iteration=1))
    assert kernel.decide(LoopEvent(site="all_blocked", iteration=1)).verdict == "TERMINATE"
    # 真正执行过工具的回合才清零：新的全拒重新获得一次重规划机会
    restarted = _kernel(
        tmp_path,
        contract=None,
        limit=3,
        chain=("all_tools_denied",),
    )
    restarted.decide(LoopEvent(site="post", iteration=0))
    assert restarted.decide(LoopEvent(site="all_blocked", iteration=1)).verdict == "RESTART"


def test_self_healing_failures_share_global_limit() -> None:
    policy = RecoveryPolicy(limit=3)
    assert [policy.consult("compression_restart") for _ in range(3)] == [
        "compression_restart",
    ] * 3
    assert policy.consult("compression_restart") is None


def test_persisted_non_self_healing_chain_consumes_quota() -> None:
    """断点续跑：历史链里的全拒必须继续占用额度，不能被重置成满额。"""
    policy = RecoveryPolicy(limit=3, chain=("all_tools_denied",))
    assert policy.consult("all_tools_denied") is None


def test_note_progress_resets_quota() -> None:
    policy = RecoveryPolicy(limit=3, chain=("all_tools_denied",))
    policy.note_progress()
    assert policy.consult("all_tools_denied") == "all_tools_denied"


def test_per_code_limit_overrides_class_default() -> None:
    policy = RecoveryPolicy(limit=3, per_code_limit={"all_tools_denied": 2})
    assert policy.consult("all_tools_denied") == "all_tools_denied"
    assert policy.consult("all_tools_denied") == "all_tools_denied"
    assert policy.consult("all_tools_denied") is None


def test_persisted_chain_seeds_policy() -> None:
    policy = RecoveryPolicy(limit=3, chain=("compression_restart", "all_tools_denied"))
    assert policy.chain == ["compression_restart", "all_tools_denied"]


def test_verdict_metric_labels_use_wire_code(tmp_path: Path) -> None:
    """``TerminalReason`` 是 str 枚举：指标标签不得带 ``TerminalReason.`` 前缀。"""
    from prismclaw.engine.foundation.metrics import snapshot

    kernel = _kernel(tmp_path, contract=None, max_steps=1, steps_spent=1)
    kernel.decide(LoopEvent(site="preflight", iteration=1))

    keys = [key for key in snapshot()["counters"] if key.startswith("completion.verdict_total")]
    assert any("code=budget_iterations" in key for key in keys), keys
    assert all("TerminalReason." not in key for key in keys), keys


# ---------------------------------------------------------------------------
# 完成契约
# ---------------------------------------------------------------------------


def test_no_contract_completes_on_first_stop(tmp_path: Path) -> None:
    kernel = _kernel(tmp_path, contract=None)
    decision = kernel.decide(LoopEvent(site="preflight", iteration=0, is_stop=True))
    assert (decision.verdict, decision.code) == ("COMPLETE", "complete_open")


def test_strict_contract_gap_repairs_once_then_terminates(tmp_path: Path) -> None:
    contract = CompletionContract((Criterion("file_exists", "outbox/a.md"),))
    kernel = _kernel(tmp_path, contract=contract)
    first = kernel.decide(LoopEvent(site="preflight", iteration=0, is_stop=True))
    assert (first.verdict, first.code) == ("REPAIR", "repair")
    assert [gap.code for gap in first.gaps] == ["file_missing"]
    second = kernel.decide(LoopEvent(site="preflight", iteration=1, is_stop=True))
    assert (second.verdict, second.code) == ("TERMINATE", "blocked_no_progress")
    repeated = kernel.decide(LoopEvent(site="preflight", iteration=1, is_stop=True))
    assert (repeated.verdict, repeated.code) == ("TERMINATE", "blocked_no_progress")
    assert kernel.state.repair_used is True


def test_strict_contract_accepted_completes_verified(tmp_path: Path) -> None:
    _write(tmp_path, "outbox/a.md")
    contract = CompletionContract((Criterion("file_exists", "outbox/a.md"),))
    kernel = _kernel(tmp_path, contract=contract)
    kernel.state.ledger = _evidence("outbox/a.md")
    decision = kernel.decide(LoopEvent(site="preflight", iteration=0, is_stop=True))
    assert (decision.verdict, decision.code) == ("COMPLETE", "complete_verified")


def test_after_tool_review_uses_current_contract_and_run_identity(tmp_path: Path) -> None:
    from prismclaw.engine.execution.loop.tools import after_tool_call
    from prismclaw.engine.execution.loop.types import AfterToolCallContext

    _write(tmp_path, "outbox/a.md")
    contract = CompletionContract((Criterion("file_exists", "outbox/a.md"),))
    kernel = _kernel(tmp_path, contract=contract)
    # should_continue 的台账绑定发生在 after_tool_call 之后；这里模拟
    # 首轮工具证据只存在于 rt.evidence_ledger 的真实时序。
    evidence = _evidence("outbox/a.md")
    rt = SimpleNamespace(
        completion_kernel=kernel,
        completion_state=kernel.state,
        evidence_ledger=evidence,
        request=SimpleNamespace(request_id=RUN_ID, session_id=SESSION_ID),
    )
    context = AfterToolCallContext(
        tool_calls=[SimpleNamespace(call_id="call-1")],
        state=SimpleNamespace(),
    )

    result = asyncio.run(after_tool_call(rt, context))

    assert result is not None
    assert result.inject_messages is not None
    assert kernel.finalize_injected is True
    assert kernel.review_current_contract(evidence).accepted


def _review_task_spec(contract: DeliveryContract) -> TaskSpec:
    return TaskSpec(
        task_id=TASK_ID,
        session_id=SESSION_ID,
        goal="审查",
        attachment_refs=[],
        designated_skills=[],
        review_contract=contract,
    )


def _delivery_contract(name: str = "expert:review") -> DeliveryContract:
    return DeliveryContract(name=name, profile_json=review_contract_json())


def test_ensure_base_contract_repairs_missing_recovered_obligations(tmp_path: Path) -> None:
    kernel = _kernel(
        tmp_path,
        contract=CompletionContract(
            (Criterion("file_exists", "sessions/s1/outbox/job/exact_review.md"),)
        ),
    )
    kernel.state.contract_resolved = True
    kernel.state.revision = 4
    kernel.state.review_contract = None
    contract = _delivery_contract()

    kernel.ensure_base_contract(_review_task_spec(contract))

    assert kernel.state.review_contract == contract
    assert kernel.state.contract is not None
    assert len(kernel.state.contract.criteria) == 3
    assert kernel.state.revision == 4
    kernel.ensure_base_contract(_review_task_spec(contract))
    assert kernel.state.revision == 4

    other = _review_task_spec(_delivery_contract("expert:other"))
    with pytest.raises(RuntimeError, match="review_engine_binding_immutable"):
        kernel.ensure_base_contract(other)


def test_all_blocked_guidance_points_review_task_to_submit_tool() -> None:
    from prismclaw.engine.execution.loop._loop_helpers import _build_all_blocked_guidance

    plain = _build_all_blocked_guidance(None)
    review = _build_all_blocked_guidance(None, review_contract=_delivery_contract())

    assert "直接给出已有结论" in plain
    assert "submit_document_review" in review
    assert "不能用正文或 write/edit 写 outbox 代替交付" in review


def test_goal_drive_prompt_names_review_submission_requirement() -> None:
    from prismclaw.engine.execution.state.governance import _build_goal_drive_prompt

    prompt = _build_goal_drive_prompt(
        contract=None,
        headline="继续",
        review_contract=_delivery_contract(),
    )

    assert "submit_document_review" in prompt
    assert "不要用正文声称完成" in prompt


def test_empty_file_is_unmet_not_accepted(tmp_path: Path) -> None:
    _write(tmp_path, "outbox/a.md", "")
    contract = CompletionContract((Criterion("file_nonempty", "outbox/a.md"),))
    kernel = _kernel(tmp_path, contract=contract)
    decision = kernel.decide(LoopEvent(site="preflight", iteration=0, is_stop=True))
    assert (decision.verdict, decision.code) == ("REPAIR", "repair")
    assert [gap.code for gap in decision.gaps] == ["file_empty"]


def test_required_unknown_blocks_completion(tmp_path: Path) -> None:
    _write(tmp_path, "custom.bin", "\x00\x01")
    contract = CompletionContract((Criterion("format_parsable", "custom.bin"),))
    kernel = _kernel(tmp_path, contract=contract)
    kernel.state.ledger = _evidence("custom.bin")

    decision = kernel.decide(LoopEvent(site="preflight", iteration=0, is_stop=True))

    assert (decision.verdict, decision.code) == ("REPAIR", "repair")
    assert [gap.code for gap in decision.gaps] == ["verification_unavailable"]
    assert kernel.last_review is not None
    assert kernel.last_review.gaps[0].status == "unverifiable"


# ---------------------------------------------------------------------------
# 阻塞申报
# ---------------------------------------------------------------------------


def test_declares_blocked_without_attempt_is_rejected_once(tmp_path: Path) -> None:
    contract = CompletionContract((Criterion("file_exists", "outbox/a.md"),))
    kernel = _kernel(tmp_path, contract=contract)
    first = kernel.decide(
        LoopEvent(
            site="preflight",
            iteration=0,
            is_stop=True,
            declares_blocked=True,
        )
    )
    assert (first.verdict, first.code) == ("REPAIR", "blocked_rejected")
    assert kernel.state.repair_used is True  # 拒绝也消耗唯一修复机会
    second = kernel.decide(
        LoopEvent(
            site="preflight",
            iteration=1,
            is_stop=True,
            declares_blocked=True,
        )
    )
    assert (second.verdict, second.code) == ("TERMINATE", "blocked_declared")


def test_declares_blocked_with_attempt_is_accepted_immediately(tmp_path: Path) -> None:
    contract = CompletionContract((Criterion("file_exists", "outbox/a.md"),))
    kernel = _kernel(tmp_path, contract=contract)
    kernel.state.ledger = _evidence("outbox/a.md")
    decision = kernel.decide(
        LoopEvent(
            site="preflight",
            iteration=0,
            is_stop=True,
            declares_blocked=True,
        )
    )
    assert (decision.verdict, decision.code) == ("TERMINATE", "blocked_declared")


def test_declares_blocked_but_review_accepted_completes(tmp_path: Path) -> None:
    _write(tmp_path, "outbox/a.md")
    contract = CompletionContract((Criterion("file_exists", "outbox/a.md"),))
    kernel = _kernel(tmp_path, contract=contract)
    kernel.state.ledger = _evidence("outbox/a.md")
    decision = kernel.decide(
        LoopEvent(
            site="preflight",
            iteration=0,
            is_stop=True,
            declares_blocked=True,
        )
    )
    assert (decision.verdict, decision.code) == ("COMPLETE", "complete_verified")


# ---------------------------------------------------------------------------
# Decision / LoopEvent 闭合
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("verdict", "expected"),
    [
        ("PROCEED", True),
        ("RESTART", True),
        ("REPAIR", True),
        ("COMPLETE", False),
        ("TERMINATE", False),
    ],
)
def test_should_continue_closure(verdict: str, expected: bool) -> None:
    assert Decision(verdict, "x").should_continue is expected


def test_loop_event_is_frozen_and_replaceable() -> None:
    event = LoopEvent(site="preflight", iteration=3)
    stop = replace(event, is_stop=True, declares_blocked=True)
    assert (stop.site, stop.iteration, stop.is_stop, stop.declares_blocked) == (
        "preflight",
        3,
        True,
        True,
    )
