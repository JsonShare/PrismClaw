"""子代理 detached job 必须进入父级同一完成状态。"""

from __future__ import annotations

from types import SimpleNamespace

from prismclaw.engine.execution.control.kernel import CompletionState
from prismclaw.engine.state.turn_state import TurnState
from prismclaw.engine.subagent.core._context_mixin import ContextMixin
from prismclaw.engine.toolkit.registry.tool_runtime import ToolContext


def test_build_sub_context_shares_completion_state() -> None:
    state = CompletionState()
    parent = ToolContext(
        workspace_id="w",
        workspace_path="/tmp/ws",
        session_id="parent-session",
        request_id="parent-run",
        completion_state=state,
    )
    instance = object.__new__(ContextMixin)
    instance._parent_ctx = parent
    instance._manifest = SimpleNamespace(name="child")
    instance._run_context = None
    instance._run_id = "child-run"

    child = instance._build_sub_context()

    assert child.completion_state is state
    assert child.session_id != parent.session_id
    assert child.parent_session_id == parent.session_id


def test_build_sub_context_resets_discovery_state() -> None:
    parent_state = TurnState()
    parent_state.discovered_tool_ledger.add_records(
        [{"canonical_name": "team_create", "query": "创建团队"}]
    )
    parent = ToolContext(
        workspace_id="w",
        workspace_path="/tmp/ws",
        session_id="parent-session",
        request_id="parent-run",
        turn_state=parent_state,
        callable_tools=frozenset({"read"}),
        resolved_toolset=object(),
    )
    instance = object.__new__(ContextMixin)
    instance._parent_ctx = parent
    instance._manifest = SimpleNamespace(name="child")
    instance._run_context = None
    instance._run_id = "child-run"

    child = instance._build_sub_context()

    assert child.turn_state is not parent_state
    assert child.turn_state.discovered_tool_names() == set()
    assert child.callable_tools is None
    assert child.resolved_toolset is None
