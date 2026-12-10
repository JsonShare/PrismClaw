"""确认门 mutation 语义：approve 统一收敛为 task.confirmation_resolved。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from prismclaw.engine.execution.checkpoint.persistence import (
    CURRENT_RUN_SNAPSHOT_VERSION,
    build_empty_run_snapshot,
    parse_run_snapshot,
    parse_run_snapshot_json,
)
from prismclaw.engine.execution.loop.deps import AgentRunnerDeps
from prismclaw.engine.execution.loop.preparer import EarlyExit, RunPreparer
from prismclaw.engine.execution.loop.runtime import LoopRuntime
from prismclaw.engine.execution.loop.terminal import persist_snapshot_fn
from prismclaw.engine.execution.state.task_persistence import (
    _apply_task_mutation_to_runtime,
    evaluate_task_mutation,
    _new_task_mutation,
    _persist_task_runtime_snapshot,
    _persist_task_spec_snapshot,
)
from prismclaw.engine.toolkit.registry.registry import ToolRegistry
from prismclaw.infra.workspace_paths import ensure_session_layout
from prismclaw.schema.agent.task_runtime import TaskRuntimeState
from prismclaw.schema.agent.task_types import AttachmentManifestEntry, TaskSpec
from prismclaw.schema.agent.types import RunRequest
from prismclaw.schema.session.projection import SessionProjectionEngine
from prismclaw.schema.session.types import SessionHeader, SessionTree
from tests.engine.session_store import FakeRedisSessionStore


def _runtime(state: str = "awaiting_confirmation") -> TaskRuntimeState:
    return TaskRuntimeState(
        task_id="t1",
        session_id="s1",
        state=state,  # type: ignore[arg-type]
        pending_confirmation_reason="等待用户确认",
    )


@pytest.mark.parametrize("shape", ["model", "dict", "json"])
def test_snapshot_version_is_enforced_for_every_input_shape(shape: str) -> None:
    snapshot = build_empty_run_snapshot("s1").model_copy(update={"version": 9})
    payload = snapshot.model_dump(mode="json")
    if shape == "model":
        data: object = snapshot
    elif shape == "dict":
        data = payload
    else:
        data = json.dumps(payload)

    if shape == "json":
        assert parse_run_snapshot_json(data) is None
    else:
        assert parse_run_snapshot(data) is None

    current = build_empty_run_snapshot("s1")
    assert current.version == CURRENT_RUN_SNAPSHOT_VERSION
    assert parse_run_snapshot(current) is not None


def test_confirmation_resolved_resumes_execution() -> None:
    runtime = _runtime()
    mutation = _new_task_mutation(
        runtime,
        actor_kind="system",
        mutation_type="task.confirmation_resolved",
    )

    updated = _apply_task_mutation_to_runtime(task_runtime=runtime, mutation=mutation)

    assert updated.state == "executing"
    assert updated.pending_confirmation_reason is None
    assert updated.state_version == runtime.state_version + 1


def test_completed_task_cannot_transition_back_to_blocked() -> None:
    runtime = _runtime(state="completed")
    mutation = _new_task_mutation(
        runtime,
        actor_kind="system",
        mutation_type="task.block",
        patch={"reason": "late failure"},
    )

    decision = evaluate_task_mutation(mutation, task_runtime=runtime)

    assert not decision.accepted
    assert decision.reason_code == "invalid_task_transition"
    assert runtime.state == "completed"


def test_complete_requires_executing_state() -> None:
    runtime = _runtime(state="blocked")
    mutation = _new_task_mutation(
        runtime, actor_kind="loop", mutation_type="task.complete"
    )

    decision = evaluate_task_mutation(mutation, task_runtime=runtime)

    assert not decision.accepted
    assert decision.reason_code == "invalid_task_transition"


def test_block_records_reason() -> None:
    runtime = _runtime()
    mutation = _new_task_mutation(
        runtime,
        actor_kind="system",
        mutation_type="task.block",
        patch={"reason": "工作区已变更"},
    )

    updated = _apply_task_mutation_to_runtime(task_runtime=runtime, mutation=mutation)

    assert updated.state == "blocked"
    assert updated.pending_confirmation_reason == "工作区已变更"


@pytest.mark.asyncio
@pytest.mark.parametrize("attachment_state", ["missing", "changed"])
async def test_deny_confirmation_closes_task_without_restoring_attachment(
    tmp_path: Path, attachment_state: str
) -> None:
    sid = "s1"
    ensure_session_layout(tmp_path, sid)
    source = tmp_path / "sessions/s1/inbox/a.txt"
    source.write_text("original", encoding="utf-8")
    store = FakeRedisSessionStore()
    tree = SessionTree(header=SessionHeader(id=sid, workspace_id="w", agent_id="a"))
    await store.save_header(tree)
    deps = AgentRunnerDeps(
        llm=SimpleNamespace(default_model="m"),
        tools=ToolRegistry(),
        session_store=store,
    )
    spec = TaskSpec(
        task_id="t1",
        session_id=sid,
        goal="review",
        source_message="review",
        attachment_refs=[
            AttachmentManifestEntry(
                path="sessions/s1/inbox/a.txt",
                sha256=hashlib.sha256(source.read_bytes()).hexdigest(),
            )
        ],
        designated_skills=[],
        delivery_contracts=[],
    )
    runtime = _runtime()
    await _persist_task_spec_snapshot(deps, tree, task_spec=spec)
    await _persist_task_runtime_snapshot(deps, tree, task_runtime=runtime)
    snapshot = build_empty_run_snapshot(sid, run_id="run-confirm")
    snapshot.active_context.task_id = "t1"
    snapshot.active_context.task_runtime = runtime
    rt = LoopRuntime(deps=deps, request=None, tree=tree, snapshot=snapshot)
    await persist_snapshot_fn(rt)

    if attachment_state == "missing":
        source.unlink()
    else:
        source.write_text("changed", encoding="utf-8")
    request = RunRequest(
        session_id=sid,
        workspace_id="w",
        agent_id="a",
        user_message="deny",
        request_id="run-deny",
        confirmation_decision="deny",
        sandbox_policy=SimpleNamespace(tier="standard"),
    )

    result = await RunPreparer(request, deps, tool_workspace_path=tmp_path).prepare()

    assert isinstance(result, EarlyExit)
    after = await store.load(sid)
    projection = SessionProjectionEngine(after).task
    latest = projection.get_latest_task_runtime()
    mutations = projection.get_task_mutations()
    assert latest is not None
    assert latest.state == "blocked"
    assert "task.block" in [mutation.mutation_type for mutation in mutations]


@pytest.mark.asyncio
@pytest.mark.parametrize("decision", ["approve", "recovery"])
async def test_restore_rejects_unknown_contract_without_designated_skills(
    tmp_path: Path, decision: str
) -> None:
    sid = "s1"
    ensure_session_layout(tmp_path, sid)
    store = FakeRedisSessionStore()
    tree = SessionTree(header=SessionHeader(id=sid, workspace_id="w", agent_id="a"))
    await store.save_header(tree)
    deps = AgentRunnerDeps(
        llm=SimpleNamespace(default_model="m"),
        tools=ToolRegistry(),
        session_store=store,
    )
    spec = TaskSpec(
        task_id="t1",
        session_id=sid,
        goal="review",
        source_message="review",
        attachment_refs=[],
        designated_skills=[],
        delivery_contracts=["removed-contract"],
    )
    runtime = _runtime()
    await _persist_task_spec_snapshot(deps, tree, task_spec=spec)
    await _persist_task_runtime_snapshot(deps, tree, task_runtime=runtime)
    snapshot = build_empty_run_snapshot(sid, run_id="run-recover")
    snapshot.active_context.task_id = "t1"
    snapshot.active_context.task_runtime = runtime
    rt = LoopRuntime(deps=deps, request=None, tree=tree, snapshot=snapshot)
    await persist_snapshot_fn(rt)
    request = RunRequest(
        session_id=sid,
        workspace_id="w",
        agent_id="a",
        user_message="continue",
        request_id="run-continue",
        confirmation_decision="approve" if decision == "approve" else None,
        recovery_run_id="run-recover" if decision == "recovery" else None,
        sandbox_policy=SimpleNamespace(tier="standard"),
    )

    result = await RunPreparer(request, deps, tool_workspace_path=tmp_path).prepare()

    assert isinstance(result, EarlyExit)
    errors = [
        event
        async for event in result.events
        if getattr(event, "error_code", "").startswith("unknown_delivery_contract")
    ]
    assert len(errors) == 1
