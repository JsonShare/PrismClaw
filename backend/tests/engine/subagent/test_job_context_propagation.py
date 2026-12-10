"""子代理 detached job 必须进入父级同一完成状态。"""

from __future__ import annotations

from types import SimpleNamespace

from prismclaw.engine.execution.control.kernel import CompletionState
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
