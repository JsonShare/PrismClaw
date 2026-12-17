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
from prismclaw.schema.agent.task_types import DeliveryContract
from tests.support import review_contract_json

SESSION = "s-v16"
TASK = "task-v16"
RUN = "run-v16"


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
        review_contract=DeliveryContract(
            name="expert:review",
            profile_json=review_contract_json(),
        ),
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


def test_v16_round_trip_restores_all_completion_fields() -> None:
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
    assert restored.review_contract is not None
    assert restored.review_contract.name == "expert:review"
    assert restored.review_contract.profile["version"] == "1.0.0"
    assert restored.review_contract.profile["report"]["title"] == "审阅报告"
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


@pytest.mark.parametrize(
    "mutation", ["bad_kind", "bad_version", "old_v15", "broken_json", "session"]
)
def test_invalid_or_mismatched_snapshot_fails_closed(mutation: str) -> None:
    data = _snapshot()
    if mutation == "bad_kind":
        data["completion"]["criteria"][0]["kind"] = "accept_anything"  # type: ignore[index]
    elif mutation == "bad_version":
        data["version"] = 13
    elif mutation == "old_v15":
        data["version"] = 15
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
