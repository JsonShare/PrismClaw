from __future__ import annotations

import json

import pytest

from prismclaw.engine.execution.checkpoint.persistence import (
    CompletionSnapshot,
    build_empty_run_snapshot,
    load_run_snapshot_payload,
    parse_run_snapshot_json,
)
from prismclaw.engine.execution.control.completion import CompletionContract, Criterion
from prismclaw.engine.execution.control.kernel import CompletionState
from prismclaw.engine.execution.loop.runtime import _restore_completion_state
from prismclaw.schema.agent.task_runtime import BackgroundJobState

SESSION = "s-v15"
TASK = "task-v15"
RUN = "run-v15"


def _snapshot() -> dict[str, object]:
    state = CompletionState(
        task_id=TASK,
        contract=CompletionContract(
            (
                Criterion("file_exists", "outbox/report.docx"),
                Criterion(
                    "template_verified",
                    "outbox/report.docx",
                    verifier="discussion-sheet-v1",
                ),
            )
        ),
        repair_used=True,
        contract_resolved=True,
        revision=4,
        delivery_contracts=("contract-review",),
        jobs={
            "job-1": BackgroundJobState(
                job_id="job-1",
                status="running",
                kind="write",
                run_id=RUN,
                session_id=SESSION,
                stderr_tail="secret",
            ),
        },
    )
    snapshot = build_empty_run_snapshot(SESSION, run_id=RUN)
    snapshot.completion = CompletionSnapshot.from_state(state)
    return snapshot.model_dump(mode="json")


def test_v15_round_trip_restores_all_completion_fields() -> None:
    payload = json.dumps(_snapshot(), ensure_ascii=False)
    snapshot = parse_run_snapshot_json(payload)
    assert snapshot is not None
    restored = _restore_completion_state(snapshot, TASK, RUN)

    assert restored.contract is not None
    assert restored.repair_used is True
    assert _restore_completion_state(snapshot, TASK, RUN).repair_used is True
    assert restored.contract.criteria == (
        Criterion("file_exists", "outbox/report.docx"),
        Criterion(
            "template_verified",
            "outbox/report.docx",
            verifier="discussion-sheet-v1",
        ),
    )
    assert restored.contract_resolved is True
    assert restored.revision == 4
    assert restored.delivery_contracts == ("contract-review",)
    assert restored.jobs["job-1"].status == "unknown"
    assert restored.jobs["job-1"].run_id == RUN
    assert restored.jobs["job-1"].session_id == SESSION
    assert restored.jobs["job-1"].stderr_tail == ""


def test_snapshot_task_and_run_isolation() -> None:
    snapshot = parse_run_snapshot_json(json.dumps(_snapshot()))
    assert snapshot is not None

    other_task = _restore_completion_state(snapshot, "other-task", RUN)
    assert other_task.contract is None
    assert other_task.revision == 0
    assert other_task.jobs == {}

    other_run = _restore_completion_state(snapshot, TASK, "other-run")
    assert other_run.contract is not None
    assert other_run.revision == 4
    assert other_run.jobs == {}


@pytest.mark.parametrize("mutation", ["bad_kind", "bad_version", "broken_json", "session"])
def test_invalid_or_mismatched_snapshot_fails_closed(mutation: str) -> None:
    data = _snapshot()
    if mutation == "bad_kind":
        data["completion"]["criteria"][0]["kind"] = "accept_anything"  # type: ignore[index]
    elif mutation == "bad_version":
        data["version"] = 13
    elif mutation == "session":
        data["run_state"]["session_id"] = "other-session"

    if mutation == "broken_json":
        assert parse_run_snapshot_json("{not json") is None
        return
    if mutation == "session":
        with pytest.raises(ValueError, match="session mismatch"):
            load_run_snapshot_payload(SESSION, data)
        return

    assert parse_run_snapshot_json(json.dumps(data)) is None
