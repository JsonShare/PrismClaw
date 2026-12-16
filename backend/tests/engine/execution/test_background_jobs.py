"""B3：后台作业对账、注入、恢复与完成阻断。"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from prismclaw.engine.execution.checkpoint.models import LoopState, RunState
from prismclaw.engine.execution.checkpoint.persistence import (
    CompletionSnapshot,
    RunSnapshot,
    parse_run_snapshot_json,
)
from prismclaw.engine.execution.control.artifacts import ArtifactScanner
from prismclaw.engine.execution.control.budget import BudgetConfig, BudgetPolicy
from prismclaw.engine.execution.control.completion import (
    CompletionContract,
    CompletionReviewer,
    Criterion,
)
from prismclaw.engine.execution.control.kernel import (
    CompletionKernel,
    CompletionState,
    LoopEvent,
    RecoveryPolicy,
)
from prismclaw.engine.execution.loop import jobs as jobs_mod
from prismclaw.engine.execution.loop.runtime import _restore_completion_state
from prismclaw.engine.execution.query._turn_helpers import _build_runtime_status_blocks
from prismclaw.schema.agent.task_runtime import BackgroundJobState, EvidenceRecord
from prismclaw.schema.config.config import CompletionControlConfig

RUN_ID = "run-1"
SESSION_ID = "s1"
TASK_ID = "t1"
ROOT = "/workspace"


def _job(
    status: str = "running",
    *,
    kind: str = "write",
    notified: bool = False,
    stderr_tail: str = "",
    exit_code: int | None = None,
) -> BackgroundJobState:
    return BackgroundJobState(
        job_id="job_1",
        run_id=RUN_ID,
        session_id=SESSION_ID,
        status=status,  # type: ignore[arg-type]
        kind=kind,  # type: ignore[arg-type]
        notified=notified,
        stderr_tail=stderr_tail,
        exit_code=exit_code,
    )


def _kernel(tmp_path: Path, *, jobs: tuple[BackgroundJobState, ...] = ()) -> CompletionKernel:
    state = CompletionState(task_id=TASK_ID, jobs={job.job_id: job for job in jobs})
    state.contract = CompletionContract((Criterion("file_exists", "outbox/a.docx"),))
    return CompletionKernel(
        state=state,
        reviewer=CompletionReviewer(ArtifactScanner(tmp_path)),
        budget=BudgetPolicy(BudgetConfig(max_steps=None)),
        loop_state=LoopState(steps_spent=0),
        recovery=RecoveryPolicy(limit=1),
        run_id=RUN_ID,
        session_id=SESSION_ID,
        task_id=TASK_ID,
    )


def _evidence() -> list[EvidenceRecord]:
    return [
        EvidenceRecord(
            evidence_id="e1",
            task_id=TASK_ID,
            run_id=RUN_ID,
            session_id=SESSION_ID,
            tool_name="bash",
            status="ok",
            wrote_paths=["outbox/a.docx"],
        )
    ]


@pytest.mark.parametrize("status", ["running", "unknown"])
def test_existing_valid_artifact_cannot_complete_with_unsettled_write(
    tmp_path: Path, status: str
) -> None:
    target = tmp_path / "outbox" / "a.docx"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"valid-enough")
    kernel = _kernel(tmp_path, jobs=(_job(status),))
    kernel.state.ledger = _evidence()
    before = kernel.state.repair_used

    decision = kernel.decide(LoopEvent(site="preflight", is_stop=True))

    assert decision.verdict == "TERMINATE"
    assert decision.code == "blocked_background_job"
    assert kernel.state.repair_used == before
    assert kernel.last_review is None


def test_completed_write_allows_verified_completion(tmp_path: Path) -> None:
    target = tmp_path / "outbox" / "a.docx"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"valid-enough")
    kernel = _kernel(tmp_path, jobs=(_job("completed", notified=True),))
    kernel.state.ledger = _evidence()

    decision = kernel.decide(LoopEvent(site="preflight", is_stop=True))

    assert (decision.verdict, decision.code) == ("COMPLETE", "complete_verified")


def test_uncontracted_question_is_not_blocked_by_background_job(tmp_path: Path) -> None:
    kernel = _kernel(tmp_path, jobs=(_job(),))
    kernel.state.contract = None

    decision = kernel.decide(LoopEvent(site="preflight", is_stop=True))

    assert (decision.verdict, decision.code) == ("COMPLETE", "complete_open")


def test_read_job_does_not_block_completion(tmp_path: Path) -> None:
    target = tmp_path / "outbox" / "a.docx"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"valid-enough")
    kernel = _kernel(tmp_path, jobs=(_job("running", kind="read"),))
    kernel.state.ledger = _evidence()

    decision = kernel.decide(LoopEvent(site="preflight", is_stop=True))

    assert decision.code == "complete_verified"


def test_runtime_status_injects_each_transition_once() -> None:
    deps = SimpleNamespace(session_state=None)
    state = CompletionState()
    state.observe_job(_job(stderr_tail="PHI alice@example.com"))

    first = _build_runtime_status_blocks(deps, completion_state=state)
    text = "\n".join(block.content for block in first if block.id == "runtime_bash_jobs")
    assert "job_1" in text and "running" in text
    assert "alice@example.com" not in text
    assert state.jobs["job_1"].notified is False

    # 模拟 turn_preparation 在 token 预算裁剪后确认该块仍保留。
    state.mark_jobs_notified(["job_1"])
    second = _build_runtime_status_blocks(deps, completion_state=state)
    assert all(block.id != "runtime_bash_jobs" for block in second)

    state.observe_job(_job("failed", notified=True, exit_code=3))
    # 外部传入的 notified=True 表示已知版本；真实状态变化会由 observe_job 重置。
    assert state.jobs["job_1"].notified is False
    third = _build_runtime_status_blocks(deps, completion_state=state)
    failed_text = "\n".join(block.content for block in third if block.id == "runtime_bash_jobs")
    assert "failed" in failed_text and "exit_code=3" in failed_text


def test_v14_snapshot_round_trip_excludes_stderr_and_restores_running_unknown() -> None:
    state = CompletionState(task_id=TASK_ID)
    state.observe_job(_job("running", stderr_tail="secret"))
    state.observe_job(
        BackgroundJobState(
            job_id="job_2",
            status="completed",
            notified=True,
            exit_code=0,
            run_id=RUN_ID,
            session_id=SESSION_ID,
        )
    )
    snapshot = RunSnapshot(
        run_state=RunState(session_id=SESSION_ID, run_id=RUN_ID),
        completion=CompletionSnapshot.from_state(state),
    )
    payload = json.dumps(snapshot.model_dump(mode="json"))
    assert "secret" not in payload
    parsed = parse_run_snapshot_json(payload)
    assert parsed is not None
    restored = _restore_completion_state(parsed, TASK_ID, RUN_ID)
    assert restored.jobs["job_1"].status == "unknown"
    assert restored.jobs["job_1"].run_id == RUN_ID
    assert restored.jobs["job_1"].session_id == SESSION_ID
    assert restored.jobs["job_1"].stderr_tail == ""
    assert restored.jobs["job_2"].status == "completed"

    other = _restore_completion_state(parsed, "other-task", RUN_ID)
    assert other.jobs == {}
    other_run = _restore_completion_state(parsed, TASK_ID, "other-run")
    assert other_run.jobs == {}


class _Runtime:
    def __init__(self, statuses: list[dict[str, Any] | None]) -> None:
        self.statuses = statuses
        self.calls: list[dict[str, Any]] = []

    async def job_status(self, job_id: str, **kwargs: Any) -> dict[str, Any] | None:
        self.calls.append({"job_id": job_id, **kwargs})
        value = self.statuses.pop(0)
        if isinstance(value, Exception):
            raise value
        return value


def _rt(runtime: Any, state: CompletionState, *, steps: int = 0) -> SimpleNamespace:
    return SimpleNamespace(
        completion_state=state,
        completion_config=CompletionControlConfig(
            job_query_timeout_seconds=0.1,
            job_settle_seconds=0.3,
        ),
        tool_ctx=SimpleNamespace(runtime=runtime, workspace_root=ROOT),
        tool_workspace_path=ROOT,
        request=SimpleNamespace(request_id=RUN_ID, session_id=SESSION_ID),
        budget_policy=BudgetPolicy(BudgetConfig(max_steps=1, max_tool_calls=None)),
        run_state=SimpleNamespace(loop_state=LoopState(steps_spent=steps)),
    )


@pytest.mark.asyncio
async def test_reconcile_bounded_wait_uses_runtime_scope_and_publishes_terminal() -> None:
    runtime = _Runtime(
        [
            {"status": "running", "kind": "write"},
            {"status": "completed", "exit_code": 0, "stdout_tail": "", "stderr_tail": "done"},
        ]
    )
    state = CompletionState(jobs={"job_1": _job()})
    rt = _rt(runtime, state)

    await jobs_mod.reconcile_jobs(rt, wait=True)

    assert state.jobs["job_1"].status == "completed"
    assert len(runtime.calls) >= 2
    assert runtime.calls[0]["workspace_root"] == ROOT
    assert runtime.calls[0]["run_id"] == RUN_ID
    assert runtime.calls[0]["session_id"] == SESSION_ID


@pytest.mark.asyncio
async def test_reconcile_timeout_and_runtime_error_become_unknown() -> None:
    for response in (TimeoutError(), RuntimeError("generation changed")):
        runtime = _Runtime([response])
        state = CompletionState(jobs={"job_1": _job()})
        rt = _rt(runtime, state)
        await jobs_mod.reconcile_jobs(rt, wait=False)
        assert state.jobs["job_1"].status == "unknown"


@pytest.mark.asyncio
async def test_terminal_ack_404_does_not_revive_unknown() -> None:
    runtime = _Runtime([None])
    job = _job("completed", notified=True, exit_code=0)
    state = CompletionState(jobs={"job_1": job})
    rt = _rt(runtime, state)

    await jobs_mod.reconcile_jobs(rt, wait=False)

    assert state.jobs["job_1"].status == "completed"
    assert runtime.calls[0]["ack"] is True


def test_budget_exhausted_skips_job_io() -> None:
    runtime = _Runtime([])
    state = CompletionState(jobs={"job_1": _job()})
    rt = _rt(runtime, state, steps=1)

    assert jobs_mod.budget_allows_job_io(rt) is False
    assert runtime.calls == []
