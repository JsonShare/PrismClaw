from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

from pytest import MonkeyPatch

from prismclaw.engine.compression.zone_budget import resolve
from prismclaw.engine.execution.dispatch.execution import postprocess_tool_results
from prismclaw.engine.state.turn_state import TurnState
from prismclaw.engine.toolkit.registry.tool_runtime import ToolContext
from prismclaw.schema.agent.data_types import TextBlock
from prismclaw.schema.content.content_types import StateDeltaArtifact, ToolResult

_BUDGET = resolve(window=131_072, max_output=16_384)


def test_discovery_is_recorded_before_compaction(monkeypatch: MonkeyPatch) -> None:
    turn_state = TurnState()
    context = ToolContext(
        workspace_id="w",
        workspace_path=Path("/tmp"),
        turn_state=turn_state,
    )
    result = ToolResult(
        tool_call_id="call-search",
        content=[TextBlock(text="tool output")],
        state_delta=StateDeltaArtifact(
            delta_type="tool_discoveries",
            tool_discoveries=[{"canonical_name": "bash"}],
        ),
    )

    def _compact(**kwargs: object) -> SimpleNamespace:
        assert turn_state.discovered_tool_names() == {"bash"}
        result.content = [TextBlock(text="compacted")]
        return SimpleNamespace(artifacts=[SimpleNamespace(result=result)], replacement_state=None)

    import prismclaw.engine.execution.dispatch.execution as execution_module

    monkeypatch.setattr(execution_module, "compact_tool_results_for_turn", _compact)
    artifacts = SimpleNamespace(
        tool_calls=[{"id": "call-search"}],
        results=[result],
    )

    processed = asyncio.run(
        postprocess_tool_results(
            deps=SimpleNamespace(),
            tool_ctx=context,
            resolved_budget=_BUDGET,
            execution_artifacts=artifacts,
        )
    )

    assert processed.results[0].content[0].text == "compacted"
    assert turn_state.discovered_tool_names() == {"bash"}


def test_raw_source_and_fingerprint_are_captured_before_compaction(
    monkeypatch: MonkeyPatch,
) -> None:
    from prismclaw.engine.execution.dispatch.execution import (
        execute_tool_calls_for_turn,
    )

    raw = ToolResult(
        tool_call_id="call-law",
        content=[TextBlock(text="raw statute result")],
    )
    raw.source_response = {
        "text": "条文",
        "in_force": True,
        "not_searched_corpora": 998,
    }

    async def _execute(*_args, **_kwargs):
        return [raw]

    import prismclaw.engine.execution.dispatch.execution as execution_module

    monkeypatch.setattr(execution_module, "execute_tool_calls", _execute)
    request = SimpleNamespace(session_id="s")
    deps = SimpleNamespace(
        tools=SimpleNamespace(),
        config=SimpleNamespace(timeouts=SimpleNamespace(tool_seconds=1)),
    )
    artifacts = asyncio.run(
        execute_tool_calls_for_turn(
            deps=deps,
            request=request,
            tool_calls=[
                {
                    "id": "call-law",
                    "type": "function",
                    "function": {
                        "name": "china-law-mcp__read_law",
                        "arguments": '{"path":"china/民法典/585.md"}',
                    },
                }
            ],
            tool_ctx=ToolContext(workspace_id="w", workspace_path=Path("/tmp")),
        )
    )
    assert artifacts.original_fingerprints["call-law"]
    items = artifacts.source_evidence["call-law"]
    assert [item.record_type for item in items] == ["evidence", "attempt"]
    assert items[0].coverage_incomplete is True
    assert items[0].access_scope == "provision_excerpt"
    assert items[1].status == "success"


def test_dict_turn_state_is_normalized_before_discovery_merge(
    monkeypatch: MonkeyPatch,
) -> None:
    context = ToolContext(
        workspace_id="w",
        workspace_path=Path("/tmp"),
        turn_state={},
    )
    result = ToolResult(
        tool_call_id="call-search",
        content=[TextBlock(text="tool output")],
        state_delta=StateDeltaArtifact(
            delta_type="tool_discoveries",
            tool_discoveries=[{"canonical_name": "bash"}],
        ),
    )

    def _compact(**kwargs: object) -> SimpleNamespace:
        return SimpleNamespace(artifacts=[], replacement_state=None)

    import prismclaw.engine.execution.dispatch.execution as execution_module

    monkeypatch.setattr(execution_module, "compact_tool_results_for_turn", _compact)

    asyncio.run(
        postprocess_tool_results(
            deps=SimpleNamespace(),
            tool_ctx=context,
            resolved_budget=_BUDGET,
            execution_artifacts=SimpleNamespace(tool_calls=[], results=[result]),
        )
    )

    assert isinstance(context.turn_state, TurnState)
    assert context.turn_state.discovered_tool_names() == {"bash"}


def test_empty_replacement_marks_seen_without_inventing_text() -> None:
    turn_state = TurnState()

    turn_state.replacement_state.freeze_replacement("call-1", None)

    assert turn_state.replacement_state.seen_ids == {"call-1"}
    assert turn_state.replacement_state.replacements == {}


def test_prepared_turn_state_replaces_snapshot_and_tool_context(
    monkeypatch: MonkeyPatch,
) -> None:
    from prismclaw.engine.execution.loop.turn_prepare import prepare_next_turn
    from prismclaw.engine.execution.loop.types import RunLoopState

    old_state = TurnState()
    prepared_state = TurnState()
    prepared_toolset = object()
    tool_ctx = SimpleNamespace(
        turn_state=old_state,
        callable_tools=frozenset({"old"}),
        resolved_toolset=None,
    )

    async def _pipeline_run(**kwargs: object) -> SimpleNamespace:
        return SimpleNamespace(
            callable_tools=("read",),
            resolved_toolset=prepared_toolset,
            turn_state_delta=prepared_state,
            compression_preparation=None,
            preflight=None,
        )

    decision = SimpleNamespace(
        wrapup_step_to_set=None,
        should_stop=False,
        freeze_tools=False,
    )
    runtime = SimpleNamespace(
        pipeline=SimpleNamespace(run=_pipeline_run),
        request=object(),
        deps=SimpleNamespace(context_assembler=None, session_compressor=None),
        tool_ctx=tool_ctx,
        effective_model="test",
        tool_workspace_path="/tmp",
        abort_event=None,
        attachment_guidance=None,
        tool_loop_state=None,
        run_projector=SimpleNamespace(attach=lambda _assembler: None),
        budget_policy=SimpleNamespace(evaluate=lambda *args, **kwargs: decision),
        run_state=SimpleNamespace(
            loop_state=SimpleNamespace(
                started_at=0.0,
                steps_spent=0,
                tool_calls_spent=0,
                tool_wrapup_step=0,
            )
        ),
        state_machine=SimpleNamespace(update_tool_loop_state=lambda _state: None),
    )
    snapshot = SimpleNamespace(turn_state=old_state, compression_runtime=None)
    state = RunLoopState(tree=object(), snapshot=snapshot)

    import prismclaw.engine.execution.query.context_helpers as context_helpers

    monkeypatch.setattr(
        context_helpers,
        "_build_source_query_loop_state",
        lambda **kwargs: SimpleNamespace(),
    )

    result = asyncio.run(prepare_next_turn(runtime, state))

    assert result is None
    assert snapshot.turn_state is prepared_state
    assert tool_ctx.turn_state is prepared_state
    assert tool_ctx.callable_tools == frozenset({"read"})
    assert tool_ctx.resolved_toolset is prepared_toolset


def test_frozen_replacement_is_replayed_and_persisted_with_seen_id(
    monkeypatch: MonkeyPatch,
) -> None:
    turn_state = TurnState()
    turn_state.replacement_state.freeze_replacement("call-read", "frozen output")
    context = ToolContext(
        workspace_id="w",
        workspace_path=Path("/tmp"),
        turn_state=turn_state,
    )
    result = ToolResult(
        tool_call_id="call-read",
        content=[TextBlock(text="new full output")],
    )
    captured: dict[str, object] = {}

    def _compact(**kwargs: object) -> SimpleNamespace:
        captured.update(kwargs)
        result.content = [TextBlock(text="frozen output")]
        decision = SimpleNamespace(
            source_id="call-read",
            replacement_text="frozen output",
        )
        return SimpleNamespace(
            artifacts=[SimpleNamespace(result=result)],
            replacement_state=SimpleNamespace(latest_by_source_id=lambda: {"call-read": decision}),
        )

    import prismclaw.engine.execution.dispatch.execution as execution_module

    monkeypatch.setattr(execution_module, "compact_tool_results_for_turn", _compact)
    artifacts = SimpleNamespace(
        tool_calls=[{"id": "call-read"}],
        results=[result],
    )

    asyncio.run(
        postprocess_tool_results(
            deps=SimpleNamespace(),
            tool_ctx=context,
            resolved_budget=_BUDGET,
            execution_artifacts=artifacts,
        )
    )

    assert captured["frozen_replacement_state"] == {"call-read": "frozen output"}
    assert turn_state.replacement_state.seen_ids == {"call-read"}
    assert turn_state.replacement_state.replacements == {"call-read": "frozen output"}
