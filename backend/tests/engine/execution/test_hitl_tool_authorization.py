from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from prismclaw.engine.execution.loop.terminal import check_hitl
from prismclaw.engine.toolkit.registry.tool_runtime import ToolContext


def test_unauthorized_ask_user_question_does_not_create_clarification() -> None:
    created: list[object] = []
    queue = SimpleNamespace(create_pending=lambda **kwargs: created.append(kwargs))
    context = ToolContext(
        workspace_id="w",
        workspace_path=Path("/tmp"),
        session_id="s",
        callable_tools=frozenset(),
    )
    runtime = SimpleNamespace(
        deps=SimpleNamespace(session_queue=queue, tools=SimpleNamespace()),
        tool_ctx=context,
        request=SimpleNamespace(session_id="s"),
    )
    call = SimpleNamespace(
        name="ask_user_question",
        arguments={"questions": [{"question": "继续？"}]},
        call={"id": "ask-1"},
    )

    result = check_hitl(runtime, [call])  # type: ignore[arg-type]

    assert result is not None
    assert result.needs_clarification is False
    assert created == []
