from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest
from tests.engine.subagent.test_subagent_collaboration import _fixture, _wait_for_idle

from prismclaw.engine.subagent.core._loop_mixin import LoopMixin
from prismclaw.engine.subagent.core._result_types import AgentRunResult
from prismclaw.engine.subagent.core.executor import SubAgentExecutor
from prismclaw.engine.subagent.core.run_context import SubagentRunContext
from prismclaw.engine.subagent.definition.manifest import AgentManifest
from prismclaw.engine.subagent.runtime.collaboration import (
    SubagentCollaborationError,
    SubagentCollaborationService,
    SubagentConflictError,
    SubagentRunLaunch,
)
from prismclaw.engine.subagent.tool import SubAgentTool
from prismclaw.engine.toolkit.registry.registry import ToolRegistry
from prismclaw.engine.toolkit.registry.tool_runtime import ToolContext
from prismclaw.schema.config.config import SubAgentConfig
from prismclaw.schema.content.content_types import SubagentResultItem, TextBlock, ToolResult
from prismclaw.schema.services.skills import SkillIdentity, SkillInvocationState


class _Catalog:
    def __init__(self, launch: SubagentRunLaunch) -> None:
        self.manifest = launch.manifest
        self.tool_registry = launch.tool_registry

    def count_agent_entries(self) -> int:
        return 1

    def get_agent_entry(
        self, name: str, *, expert_name: str | None = None
    ) -> SimpleNamespace | None:
        if name != self.manifest.name:
            return None
        return SimpleNamespace(name=name, manifest=self.manifest, expert_name=None)

    def list_agent_entries(self) -> list[Any]:
        return [self.get_agent_entry(self.manifest.name)]


def _tool(
    service: SubagentCollaborationService,
    executor: SubAgentExecutor,
    launch: SubagentRunLaunch,
    *,
    allow_background: bool = True,
) -> SubAgentTool:
    return SubAgentTool(
        executor=executor,
        registry=SimpleNamespace(),
        settings=SubAgentConfig(),
        capability_catalog=_Catalog(launch),
        collaboration=service,
        allow_background=allow_background,
    )


def test_fork_allowed_tools_constrain_child_surface(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _Tool:
        def __init__(self, name: str) -> None:
            self.name = name
            self.description = name
            self.parameters = {"type": "object", "properties": {}}
            self.tool_class = "read"
            self.effect_class = "pure_read"

    registry = ToolRegistry()
    for name in ("read", "write", "bash", "tool_search"):
        registry.register(_Tool(name))
    invocation = SkillInvocationState(
        skill_name="review",
        allowed_tools_override=["read"],
        identities=[SkillIdentity(name="review", expert_name="legal")],
        is_active=True,
    )
    monkeypatch.setattr(
        "prismclaw.engine.subagent.core._loop_mixin._coerce_skill_invocation",
        lambda _raw: invocation,
    )

    surface = LoopMixin._settle_tool_surface(
        SimpleNamespace(_tools=registry),  # type: ignore[arg-type]
        sub_ctx=SimpleNamespace(
            invoked_skill_state={},
            turn_state=None,
            subagent_depth=1,
            session_scope=None,
        ),
    )

    assert "read" in surface.visible_tool_names
    assert "write" not in surface.visible_tool_names
    assert "bash" not in surface.visible_tool_names
    assert "tool_search" in surface.visible_tool_names


@pytest.mark.asyncio
async def test_sync_result_and_persistent_replay_share_identity() -> None:
    _store, service, executor, launch, _session_id = await _fixture()
    tool = _tool(service, executor, launch)
    args = {
        "_call_id": "sync-call",
        "agents": [
            {
                "agent_name": "explorer",
                "task": "inspect once",
            }
        ],
    }

    live = await tool.execute(args, launch.parent_ctx)
    replay = await tool.execute(args, launch.parent_ctx)

    assert not live.is_error
    assert not replay.is_error
    assert executor.calls == 1
    assert live.subagent_envelope is not None
    assert replay.subagent_envelope is not None
    assert live.subagent_envelope.agent_id == replay.subagent_envelope.agent_id
    assert live.subagent_envelope.run_id == replay.subagent_envelope.run_id
    assert live.subagent_envelope.child_session_id == (replay.subagent_envelope.child_session_id)
    assert replay.metadata["results"][0]["status"] == "success"
    assert "done" in replay.content[0].text


@pytest.mark.asyncio
async def test_json_encoded_agents_array_is_normalized_before_dispatch() -> None:
    _store, service, executor, launch, _session_id = await _fixture()
    tool = _tool(service, executor, launch)
    result = await tool.execute(
        {
            "_call_id": "string-encoded-agents",
            "agents": json.dumps(
                [{"agent_name": "explorer", "task": "inspect once"}],
                ensure_ascii=False,
            ),
        },
        launch.parent_ctx,
    )

    assert not result.is_error
    assert executor.calls == 1


@pytest.mark.parametrize("raw_agents", ["not-json", '{"agent_name":"explorer"}', "null"])
def test_invalid_encoded_agents_remain_invalid(raw_agents: str) -> None:
    from prismclaw.engine.subagent.tool import _normalize_agents_config

    normalized = _normalize_agents_config(raw_agents)
    assert normalized is None or isinstance(normalized, (str, dict))
    assert not isinstance(normalized, list)


def test_nested_single_agents_wrapper_is_unwrapped_only_when_unambiguous() -> None:
    from prismclaw.engine.subagent.tool import _normalize_agents_config

    nested = json.dumps([{"agents": [{"agent_name": "explorer", "task": "x"}]}])
    assert _normalize_agents_config(nested) == [{"agent_name": "explorer", "task": "x"}]

    ambiguous = json.dumps([{"agents": [], "extra": True}])
    assert isinstance(_normalize_agents_config(ambiguous), list)
    assert _normalize_agents_config(ambiguous) == [{"agents": [], "extra": True}]


@pytest.mark.asyncio
async def test_child_execution_context_inherits_workspace_runtime() -> None:
    _store, service, executor, launch, _session_id = await _fixture()
    runtime = object()
    hook_dispatcher = object()
    launch.parent_ctx.runtime = runtime  # type: ignore[assignment]
    launch.parent_ctx.hook_dispatcher = hook_dispatcher
    tool = _tool(service, executor, launch)
    original_run = executor.run
    contexts = []

    async def record_context(
        manifest: AgentManifest,
        task: str,
        parent_ctx: ToolContext,
        **kwargs: object,
    ) -> AgentRunResult:
        contexts.append(parent_ctx)
        return await original_run(manifest, task, parent_ctx, **kwargs)

    executor.run = record_context
    result = await tool.execute(
        {
            "_call_id": "runtime-inheritance",
            "agents": [{"agent_name": "explorer", "task": "read workspace"}],
        },
        launch.parent_ctx,
    )

    assert not result.is_error
    assert len(contexts) == 1
    assert contexts[0].runtime is runtime
    assert contexts[0].hook_dispatcher is hook_dispatcher


@pytest.mark.asyncio
async def test_multi_replica_rejects_one_shot_background_but_allows_persistent() -> None:
    started = asyncio.Event()
    release = asyncio.Event()

    async def handler(_call_number: int, run_context: SubagentRunContext) -> None:
        started.set()
        await release.wait()
        await run_context.persist_assistant("done", [])

    _store, service, executor, launch, session_id = await _fixture(handler=handler)
    tool = _tool(service, executor, launch, allow_background=False)
    assert "dispatch_mode" in tool.parameters["properties"]

    rejected = await tool.execute(
        {
            "_call_id": "one-shot-background",
            "dispatch_mode": "background",
            "agents": [{"agent_name": "explorer", "task": "reject"}],
        },
        launch.parent_ctx,
    )
    assert rejected.is_error
    assert "one_shot 后台派发" in rejected.content[0].text
    assert executor.calls == 0

    accepted = await tool.execute(
        {
            "_call_id": "persistent-background",
            "dispatch_mode": "background",
            "agents": [
                {
                    "agent_name": "explorer",
                    "task": "accept",
                    "lifecycle": "persistent",
                }
            ],
        },
        launch.parent_ctx,
    )
    assert not accepted.is_error
    text = accepted.content[0].text
    assert "agent_id=ag:" in text
    assert "run_id=ar:" in text
    assert "lifecycle=persistent" in text
    assert "subagent_control" in text
    await asyncio.wait_for(started.wait(), timeout=1)
    release.set()
    agents = await service.list(session_id=session_id)
    assert len(agents) == 1
    await _wait_for_idle(service, session_id, agents[0].agent_id, run_count=1)


@pytest.mark.asyncio
async def test_persistent_spawn_rejects_fan_out() -> None:
    _store, service, executor, launch, _session_id = await _fixture()
    tool = _tool(service, executor, launch)

    result = await tool.execute(
        {
            "_call_id": "persistent-fan-out",
            "agents": [
                {
                    "agent_name": "explorer",
                    "task": "first",
                    "lifecycle": "persistent",
                },
                {
                    "agent_name": "explorer",
                    "task": "second",
                    "lifecycle": "persistent",
                },
            ],
        },
        launch.parent_ctx,
    )

    assert result.is_error
    assert "persistent 每次 spawn 只能包含一个 Agent" in result.content[0].text
    assert executor.calls == 0


def test_stable_spawn_key_ignores_call_id_but_separates_inputs() -> None:
    from prismclaw.engine.subagent.tool import _stable_spawn_key
    from prismclaw.schema.content.subagent import SubagentContextSnapshot

    def key(**changes: Any) -> str:
        values = {
            "root_run_id": "root-run",
            "agent_name": "explorer",
            "purpose": "general",
            "task": "inspect once",
            "context_snapshot": SubagentContextSnapshot(task_goal="inspect once"),
            "overrides": {"model": "model-a"},
        }
        values.update(changes)
        return _stable_spawn_key(**values)

    baseline = key()
    assert baseline == key()
    assert baseline.startswith("root-run:explorer:general:")
    assert len(baseline.rsplit(":", 1)[1]) == 64
    assert key(purpose="independent_review") != baseline
    assert key(task="inspect twice") != baseline
    assert key(
        context_snapshot=SubagentContextSnapshot(
            task_goal="inspect once",
            key_findings=["new evidence"],
        )
    ) != baseline
    assert key(overrides={"model": "model-b"}) != baseline
    assert key(root_run_id="other-root") != baseline
    assert key(agent_name="researcher") != baseline


@pytest.mark.asyncio
async def test_stable_spawn_replay_crosses_call_ids_and_separates_purpose_input_and_root() -> None:
    _store, service, executor, launch, _session_id = await _fixture()
    launch.parent_ctx.request_id = "root-first"
    tool = _tool(service, executor, launch)

    async def spawn(
        call_id: str,
        task: str,
        *,
        purpose: str = "general",
        context_snapshot: dict[str, Any] | None = None,
    ) -> ToolResult:
        agent: dict[str, Any] = {
            "agent_name": "explorer",
            "task": task,
            "purpose": purpose,
        }
        if context_snapshot is not None:
            agent["context_snapshot"] = context_snapshot
        return await tool.execute(
            {"_call_id": call_id, "agents": [agent]},
            launch.parent_ctx,
        )

    first = await spawn("call-first", "first task")
    replay = await spawn("call-second", "first task")
    changed_task = await spawn("call-third", "changed task")
    review = await spawn("call-fourth", "first task", purpose="independent_review")
    changed_context = await spawn(
        "call-fifth",
        "first task",
        context_snapshot={"task_goal": "first task", "key_findings": ["new input"]},
    )

    assert not first.is_error, first.content[0].text
    assert not replay.is_error, replay.content[0].text
    assert not changed_task.is_error, changed_task.content[0].text
    assert not review.is_error, review.content[0].text
    assert not changed_context.is_error, changed_context.content[0].text
    assert executor.calls == 4

    first_envelope = first.subagent_envelope
    replay_envelope = replay.subagent_envelope
    assert first_envelope is not None and replay_envelope is not None
    assert first_envelope.agent_id == replay_envelope.agent_id
    assert first_envelope.run_id == replay_envelope.run_id
    assert replay.metadata["results"][0]["status"] == "success"

    from prismclaw.engine.execution.output.tool_result_rendering import (
        tool_result_to_llm_content,
    )

    rendered = tool_result_to_llm_content(first)
    assert "[child_artifact_locator]" in rendered
    assert first_envelope.child_session_id in rendered
    assert "/outbox/<相对文件名>" in rendered

    launch.parent_ctx.request_id = "root-second"
    other_root = await spawn("call-first", "first task")
    assert not other_root.is_error, other_root.content[0].text
    assert executor.calls == 5
    assert other_root.subagent_envelope is not None
    assert other_root.subagent_envelope.agent_id != first_envelope.agent_id


@pytest.mark.asyncio
async def test_multi_agent_handover_contains_each_child_locator() -> None:
    _store, service, executor, launch, _session_id = await _fixture()
    tool = _tool(service, executor, launch)

    result = await tool.execute(
        {
            "_call_id": "call-parallel",
            "agents": [
                {"agent_name": "explorer", "task": "first parallel task"},
                {"agent_name": "explorer", "task": "second parallel task"},
            ],
        },
        launch.parent_ctx,
    )

    assert not result.is_error
    assert result.subagent_envelope is not None
    items = result.subagent_envelope.results
    assert len(items) == 2
    handover = result.content[0].text
    for item in items:
        assert item.child_session_id is not None
        assert item.child_session_id in handover
        assert "sessions/" in handover


@pytest.mark.asyncio
async def test_removed_tool_request_id_is_rejected() -> None:
    _store, service, executor, launch, _session_id = await _fixture()
    tool = _tool(service, executor, launch)

    result = await tool.execute(
        {
            "_call_id": "call-old-request-id",
            "agents": [
                {
                    "agent_name": "explorer",
                    "task": "original task",
                    "request_id": "operator-supplied-id",
                }
            ],
        },
        launch.parent_ctx,
    )

    assert result.is_error
    assert "request_id 已移除" in result.content[0].text
    assert "request_id" not in tool.parameters["properties"]["agents"]["items"]["properties"]
    assert executor.calls == 0


@pytest.mark.asyncio
async def test_same_spawn_key_with_changed_task_conflicts() -> None:
    _store, service, executor, launch, _session_id = await _fixture()
    spawn_key = "root:explorer:general:fixed-input-hash"

    first = await service.spawn(
        launch,
        task="original task",
        lifecycle="one_shot",
        request_id=spawn_key,
    )
    assert first.run is not None

    with pytest.raises(SubagentConflictError, match="spawn_key.*another task"):
        await service.spawn(
            launch,
            task="different task",
            lifecycle="one_shot",
            request_id=spawn_key,
        )
    assert executor.calls == 1


def _failing_run_result(run_context: SubagentRunContext) -> AgentRunResult:
    from prismclaw.schema.content.content_types import SubagentEnvelopeArtifact
    from prismclaw.schema.content.subagent import SubagentResultEnvelope

    return AgentRunResult(
        tool_result=ToolResult(
            tool_call_id="failure",
            content=[TextBlock(text="execution failed")],
            is_error=True,
            subagent_envelope=SubagentEnvelopeArtifact(
                agent_id=run_context.agent_id,
                run_id=run_context.run_id,
                child_session_id=run_context.child_session_id,
                outcome="error",
                final_text="execution failed",
                result_envelope=SubagentResultEnvelope(summary="execution failed"),
            ),
        ),
        outcome="error",
        turns=0,
        tokens_input=0,
        tokens_output=0,
        duration_seconds=0.0,
        model_used="test-model",
    )


@pytest.mark.asyncio
async def test_failed_spawn_retries_once_then_returns_original_failure() -> None:
    calls: list[tuple[str, int]] = []

    _store, service, executor, launch, session_id = await _fixture()

    async def fail_every_time(manifest, task, parent_ctx, **kwargs):
        del manifest, task, parent_ctx
        run_context = kwargs["run_context"]
        executor.calls += 1
        calls.append((run_context.run_id, run_context.attempt))
        run_context.build_messages()
        return _failing_run_result(run_context)

    executor.run = fail_every_time
    spawn_key = "root:explorer:general:failure"

    first = await service.spawn(
        launch,
        task="fail once",
        lifecycle="one_shot",
        request_id=spawn_key,
    )
    assert first.run is not None and first.run.attempt == 1
    assert first.run.status == "failed"

    second = await service.spawn(
        launch,
        task="fail once",
        lifecycle="one_shot",
        request_id=spawn_key,
    )
    assert second.run is not None
    assert second.run.attempt == 2
    assert second.run.resumed_from_run_id == first.run.run_id
    assert second.run.status == "failed"

    third = await service.spawn(
        launch,
        task="fail once",
        lifecycle="one_shot",
        request_id=spawn_key,
    )
    assert third.run is not None and third.run.run_id == second.run.run_id
    assert third.run.attempt == 2
    assert executor.calls == 2
    assert [attempt for _run_id, attempt in calls] == [1, 2]

    runs = await service.records.list_runs(
        session_id=session_id,
        agent_id=first.agent.agent_id,
    )
    assert len(runs) == 2
    tool_result, outcome = SubAgentTool._collaboration_tool_result(third, "replay-call")
    assert outcome == "error"
    assert tool_result.is_error
    assert "execution failed" in tool_result.content[0].text


@pytest.mark.asyncio
async def test_succeeded_spawn_replay_rebuilds_without_execution() -> None:
    _store, service, executor, launch, _session_id = await _fixture()
    spawn_key = "root:explorer:general:success"
    first = await service.spawn(
        launch,
        task="succeed",
        lifecycle="one_shot",
        request_id=spawn_key,
    )
    assert first.run is not None and first.run.status == "succeeded"

    replay = await service.spawn(
        launch,
        task="succeed",
        lifecycle="one_shot",
        request_id=spawn_key,
    )
    assert replay.result is None
    assert replay.run is not None and replay.run.run_id == first.run.run_id
    assert executor.calls == 1
    tool_result, outcome = SubAgentTool._collaboration_tool_result(replay, "new-call")
    assert outcome == "success"
    assert not tool_result.is_error
    assert "done" in tool_result.content[0].text


@pytest.mark.asyncio
async def test_background_same_key_reuses_running_and_succeeded_run() -> None:
    started = asyncio.Event()
    release = asyncio.Event()

    async def handler(_call_number: int, run_context: SubagentRunContext) -> None:
        started.set()
        await release.wait()
        await run_context.persist_assistant("done", [])

    _store, service, executor, launch, session_id = await _fixture(handler=handler)
    spawn_key = "root:explorer:general:background"

    first = await service.spawn(
        launch,
        task="background",
        lifecycle="persistent",
        request_id=spawn_key,
        background=True,
    )
    assert first.run is not None
    await asyncio.wait_for(started.wait(), timeout=1)
    running_replay = await service.spawn(
        launch,
        task="background",
        lifecycle="persistent",
        request_id=spawn_key,
        background=True,
    )
    assert running_replay.run is not None
    assert running_replay.run.run_id == first.run.run_id
    assert executor.calls == 1

    release.set()
    for _ in range(100):
        latest = await service.records.get_run(
            session_id=session_id,
            run_id=first.run.run_id,
        )
        if latest is not None and latest.status == "succeeded":
            break
        await asyncio.sleep(0.01)
    assert latest is not None and latest.status == "succeeded"

    succeeded_replay = await service.spawn(
        launch,
        task="background",
        lifecycle="persistent",
        request_id=spawn_key,
        background=True,
    )
    assert succeeded_replay.run is not None
    assert succeeded_replay.run.run_id == first.run.run_id
    assert succeeded_replay.run.status == "succeeded"
    assert executor.calls == 1


@pytest.mark.asyncio
async def test_parallel_same_stable_key_executes_once() -> None:
    started = asyncio.Event()
    release = asyncio.Event()

    async def handler(_call_number: int, run_context: SubagentRunContext) -> None:
        started.set()
        await release.wait()
        await run_context.persist_assistant("done", [])

    _store, service, executor, launch, _session_id = await _fixture(handler=handler)
    tool = _tool(service, executor, launch)
    launch.parent_ctx.request_id = "root-parallel"
    args = {
        "_call_id": "parallel-call",
        "execution_mode": "parallel",
        "agents": [
            {"agent_name": "explorer", "task": "same task"},
            {"agent_name": "explorer", "task": "same task"},
        ],
    }

    first = asyncio.create_task(tool.execute(args, launch.parent_ctx))
    await asyncio.wait_for(started.wait(), timeout=1)
    second = asyncio.create_task(
        tool.execute({**args, "_call_id": "later-call"}, launch.parent_ctx)
    )
    await asyncio.sleep(0)
    release.set()
    results = await asyncio.gather(first, second)

    assert all(not result.is_error for result in results)
    assert executor.calls == 1
    envelopes = [
        item
        for result in results
        for item in (result.subagent_envelope.results if result.subagent_envelope else [])
    ]
    assert len({item.run_id for item in envelopes}) == 1


@pytest.mark.asyncio
async def test_succeeded_run_missing_envelope_is_audit_error_not_rerun() -> None:
    _store, service, executor, launch, _session_id = await _fixture()
    spawn_key = "root:explorer:general:missing-envelope"
    first = await service.spawn(
        launch,
        task="succeed",
        lifecycle="one_shot",
        request_id=spawn_key,
    )
    assert first.run is not None
    broken_run = first.run.model_copy(update={"result_envelope": None})
    await service.records.append(broken_run)

    replay = await service.spawn(
        launch,
        task="succeed",
        lifecycle="one_shot",
        request_id=spawn_key,
    )
    assert replay.run is not None and replay.run.run_id == first.run.run_id
    result, outcome = SubAgentTool._collaboration_tool_result(replay, "replay-call")
    assert result.is_error and outcome == "error"
    assert "缺少持久化 result_envelope" in result.content[0].text
    assert first.run.run_id in result.content[0].text
    assert executor.calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("terminal_status", ["cancelled", "interrupted"])
async def test_cancelled_or_interrupted_spawn_is_not_automatically_retried(
    terminal_status: str,
) -> None:
    _store, service, executor, launch, session_id = await _fixture()
    spawn_key = f"root:explorer:general:{terminal_status}"
    first = await service.spawn(
        launch,
        task="cancel me",
        lifecycle="one_shot",
        request_id=spawn_key,
    )
    assert first.run is not None
    terminal_run = first.run.model_copy(
        update={"status": terminal_status, "finished_at": "2026-01-01T00:00:00Z"}
    )
    await service.records.append(terminal_run)
    agent = await service.records.get_session(
        session_id=session_id,
        agent_id=first.agent.agent_id,
    )
    assert agent is not None
    await service.records.append(
        agent.model_copy(update={"status": "closed", "active_run_id": None})
    )

    replay = await service.spawn(
        launch,
        task="cancel me",
        lifecycle="one_shot",
        request_id=spawn_key,
    )
    assert replay.run is not None and replay.run.run_id == first.run.run_id
    assert replay.run.status == terminal_status
    assert executor.calls == 1


@pytest.mark.asyncio
async def test_recovery_blocked_spawn_still_requires_explicit_resume() -> None:
    _store, service, executor, launch, session_id = await _fixture()
    spawn_key = "root:explorer:general:blocked"
    first = await service.spawn(
        launch,
        task="fail",
        lifecycle="persistent",
        request_id=spawn_key,
    )
    assert first.run is not None
    failed = first.run.model_copy(update={"status": "failed", "attempt": 1})
    await service.records.append(failed)
    agent = await service.records.get_session(
        session_id=session_id,
        agent_id=first.agent.agent_id,
    )
    assert agent is not None
    await service.records.append(
        agent.model_copy(update={"status": "recovery_blocked", "active_run_id": None})
    )

    with pytest.raises(SubagentCollaborationError, match="recovery_blocked"):
        await service.spawn(
            launch,
            task="fail",
            lifecycle="persistent",
            request_id=spawn_key,
        )
    assert executor.calls == 1


def test_multi_agent_aggregate_budget_keeps_signals_and_full_metadata() -> None:
    from prismclaw.schema.content.content_types import (
        SubagentEnvelopeArtifact,
        TextBlock,
    )
    from prismclaw.schema.content.subagent import EvidenceRef, SubagentResultEnvelope

    def large_envelope(member: str, *, later_failure: bool) -> SubagentResultEnvelope:
        findings = [
            f"[HIGH] {member} 常规发现 {i} " + "详细证据分析" * 30 for i in range(24)
        ]
        if later_failure:
            findings.append("[LOW] 无法获取文献7数据")
        return SubagentResultEnvelope(
            summary=f"{member} 长摘要 " + "x" * 5000,
            handoff={
                "status": "blocked",
                "evidence_matrix": [
                    {"evidence_id": f"E-{member}-{i}", "row": "y" * 600}
                    for i in range(24)
                ],
                "missing_facts_or_files": [f"{member} 缺少关键全文"],
            },
            findings=findings,
            open_questions=[f"{member} 未决问题 Q-{member}-LATER：需要确认主要终点"],
            artifact_refs=[f"outbox/{member}/evidence-matrix.md"],
            decisions=[f"{member} 决策 " + "z" * 1000],
            evidence=[
                EvidenceRef(
                    source_type="file",
                    source_path=f"/data/{member}/source-{i}.txt",
                    source_location=f"L{i + 1}-L{i + 80}",
                    domain_extensions={
                        "evidence_id": f"EV-{member}-{i}",
                        "note": "q" * 500,
                    },
                )
                for i in range(16)
            ],
            confidence_assessment="low",
        )

    envelopes = {
        "clinical": large_envelope("clinical", later_failure=False),
        "evidence": large_envelope("evidence", later_failure=True),
    }
    results: list[dict[str, Any]] = []
    for index, (name, envelope) in enumerate(envelopes.items()):
        child_session_id = f"child-{name}-session"
        tool_result = ToolResult(
            tool_call_id=f"call-{name}",
            content=[TextBlock(text=envelope.model_dump_json())],
            is_error=False,
            subagent_envelope=SubagentEnvelopeArtifact(result_envelope=envelope),
        )
        results.append(
            {
                "agent_name": name,
                "outcome": "success" if index == 0 else "timeout",
                "child_session_id": child_session_id,
                "tool_result": tool_result,
            }
        )
    results.append(
        {
            "agent_name": "ethics",
            "outcome": "error",
            "child_session_id": "child-ethics-session",
            "error_message": "LLM API error: later member failed",
        }
    )

    from prismclaw.engine.subagent.core.contract import render_result_envelope_handover

    original_length = sum(
        len(render_result_envelope_handover(envelope))
        for envelope in envelopes.values()
    )
    assert original_length > 10000

    aggregated = SubAgentTool._aggregate_results(None, results, "call-bounded")

    assert not aggregated.is_error
    text = aggregated.content[0].text
    assert len(text) <= 8500
    assert "[aggregate_budget]" in text
    assert "不要读主会话 tr_call 归档，除非缺必要字段" in text
    for name, status, child_session_id in (
        ("clinical", "success", "child-clinical-session"),
        ("evidence", "timeout", "child-evidence-session"),
        ("ethics", "error", "child-ethics-session"),
    ):
        assert f"--- {name} [{status}] ---" in text
        assert f"child_session_id={child_session_id}" in text
    assert "[LOW] 无法获取文献7数据" in text
    assert "status=blocked" in text
    assert "缺少关键全文" in text
    assert "Q-evidence-LATER" in text
    assert "outbox/evidence/evidence-matrix.md" in text
    assert "LLM API error: later member failed" in text
    for envelope in envelopes.values():
        assert f"findings[{len(envelope.findings)}]" in text
        for evidence in envelope.evidence:
            evidence_id = evidence.domain_extensions["evidence_id"]
            assert f"evidence_id={evidence_id}" in text
        for row in envelope.handoff["evidence_matrix"]:
            assert f"evidence_id={row['evidence_id']}" in text

    assert aggregated.metadata is not None
    raw_results = aggregated.metadata["results"]
    assert [item["name"] for item in raw_results] == ["clinical", "evidence", "ethics"]
    assert [item["status"] for item in raw_results] == ["success", "timeout", "error"]
    for name, envelope in envelopes.items():
        raw_item = next(item for item in raw_results if item["name"] == name)
        assert raw_item["envelope"] == envelope.model_dump(mode="python", exclude_none=True)
        assert len(raw_item["envelope"]["findings"]) == len(envelope.findings)
        assert len(raw_item["envelope"]["evidence"]) == 16
        assert len(raw_item["envelope"]["handoff"]["evidence_matrix"]) == 24
    assert aggregated.subagent_envelope is not None
    assert aggregated.subagent_envelope.results[1].envelope == envelopes["evidence"]

    from prismclaw.engine.execution.output.tool_result_rendering import (
        tool_result_to_llm_content,
    )

    llm_text = tool_result_to_llm_content(aggregated)
    assert len(llm_text) <= 8500
    assert "[aggregate_budget]" in llm_text


def test_aggregate_budget_overflow_folds_categories_not_later_failures() -> None:
    from prismclaw.schema.content.content_types import (
        SubagentEnvelopeArtifact,
        TextBlock,
    )
    from prismclaw.schema.content.subagent import SubagentResultEnvelope

    results: list[dict[str, Any]] = []
    envelopes: list[SubagentResultEnvelope] = []
    for member in ("clinical", "evidence"):
        envelope = SubagentResultEnvelope(
            summary=f"{member} 大量常规结果",
            findings=[f"[HIGH] {member} 普通发现 {i} " + "长细节" * 20 for i in range(500)],
            open_questions=[f"{member} 关键未决项：主要终点尚未确认"],
        )
        envelope.findings.append(f"[LOW] {member} 无法获取文献7数据")
        envelopes.append(envelope)
        tool_result = ToolResult(
            tool_call_id=f"call-{member}",
            content=[TextBlock(text=envelope.model_dump_json())],
            subagent_envelope=SubagentEnvelopeArtifact(result_envelope=envelope),
        )
        results.append(
            {
                "agent_name": member,
                "outcome": "success",
                "child_session_id": f"child-{member}",
                "tool_result": tool_result,
            }
        )

    aggregated = SubAgentTool._aggregate_results(None, results, "call-overflow")

    text = aggregated.content[0].text
    assert len(text) <= 8500
    assert "ordinary_findings_folded: 500 条" in text
    assert "而非截取前 N 条" in text
    assert text.count("无法获取文献7数据") == 2
    assert "clinical 关键未决项" in text
    assert "evidence 关键未决项" in text
    assert "child-clinical" in text
    assert "child-evidence" in text
    assert aggregated.metadata is not None
    for raw_item, envelope in zip(
        aggregated.metadata["results"], envelopes, strict=True
    ):
        assert len(raw_item["envelope"]["findings"]) == 501
        assert raw_item["envelope"]["findings"][-1].endswith("无法获取文献7数据")
        assert raw_item["envelope"]["summary"] == envelope.summary


def test_child_artifact_locator_uses_physical_session_directory() -> None:
    from prismclaw.engine.subagent.tool import _child_artifact_location_note

    note = _child_artifact_location_note(
        SubagentResultItem(
            name="explorer",
            child_session_id="web:admin:default:s:child#sub:abc",
            status="success",
        )
    )

    assert "child_session_id=web:admin:default:s:child#sub:abc" in note
    assert "sessions/web-admin-default-s-child-sub-abc/outbox/<相对文件名>" in note
    assert "只读路径" in note
    assert (
        _child_artifact_location_note(SubagentResultItem(name="explorer", status="success")) == ""
    )
