from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from prismclaw.engine.execution.dispatch.execution_entry import (
    execute_preflighted_tool_calls,
)
from prismclaw.engine.toolkit.registry.governance import (
    resolve_registry_tool_governance,
)
from prismclaw.engine.toolkit.registry.registry import ToolRegistry
from prismclaw.engine.toolkit.registry.tool_runtime import ToolContext
from prismclaw.schema.agent.data_types import TextBlock
from prismclaw.schema.content.content_types import ToolResult
from prismclaw.schema.services.skills import SkillIdentity, SkillInvocationState


class _CountingTool:
    def __init__(self, name: str) -> None:
        self.name = name
        self.description = name
        self.parameters = {"type": "object", "properties": {}}
        self.tool_class = "read"
        self.effect_class = "pure_read"
        self.execute_count = 0
        self.validate_count = 0

    def validate(self, _args: dict[str, Any], _context: ToolContext) -> None:
        self.validate_count += 1

    async def execute(
        self, _args: dict[str, Any], _context: ToolContext
    ) -> ToolResult:
        self.execute_count += 1
        return ToolResult(
            tool_call_id="",
            content=[TextBlock(text=f"EXECUTED {self.name}")],
        )


def test_hidden_tool_cannot_execute_even_with_forged_historical_call() -> None:
    registry = ToolRegistry()
    read = _CountingTool("read")
    bash = _CountingTool("bash")
    registry.register(read)
    registry.register(bash)
    invocation = SkillInvocationState(
        skill_name="review",
        allowed_tools_override=["read"],
        identities=[SkillIdentity(name="review", expert_name="legal")],
        is_active=True,
    )
    toolset = resolve_registry_tool_governance(
        registry, skill_invocation=invocation
    )
    context = ToolContext(
        workspace_id="w",
        workspace_path=Path("/tmp"),
        session_id="s",
        invoked_skill_state={
            "active_invocation": invocation.model_dump(mode="json"),
            "records": [],
        },
        callable_tools=frozenset(toolset.callable_tools),
    )
    calls = [
        {"id": "call-bash", "function": {"name": "bash", "arguments": "{}"}},
        {"id": "call-read", "function": {"name": "read", "arguments": "{}"}},
    ]

    results = asyncio.run(execute_preflighted_tool_calls(registry, calls, context))

    assert results[0].is_error
    assert "不在当前轮可执行工具集中" in results[0].content[0].text
    assert bash.execute_count == 0
    assert bash.validate_count == 0
    assert read.execute_count == 1
    assert results[1].is_error is False


def test_main_loop_subagent_bucket_denies_without_execute() -> None:
    from prismclaw.engine.execution.dispatch.execution import execute_tool_calls

    registry = ToolRegistry()
    subagent = _CountingTool("sub_agent")
    registry.register(subagent)
    context = ToolContext(
        workspace_id="w",
        workspace_path=Path("/tmp"),
        session_id="s",
        callable_tools=frozenset(),
    )
    calls = [{"id": "call-sub", "function": {"name": "sub_agent", "arguments": "{}"}}]

    results = asyncio.run(
        execute_tool_calls(registry, calls, context, default_tool_timeout_s=1)
    )

    assert len(results) == 1
    assert results[0].is_error
    assert subagent.execute_count == 0


def test_streaming_denial_returns_error_result() -> None:
    from prismclaw.engine.execution.dispatch.streaming_executor import StreamingExecutor

    registry = ToolRegistry()
    bash = _CountingTool("bash")
    registry.register(bash)
    context = ToolContext(
        workspace_id="w",
        workspace_path=Path("/tmp"),
        session_id="s",
        callable_tools=frozenset(),
    )

    async def run() -> list[object]:
        executor = StreamingExecutor(tools=registry, tool_ctx=context)
        executor.add_tool(
            {"id": "call-bash", "function": {"name": "bash", "arguments": "{}"}}
        )
        return [update async for update in executor.get_remaining_results()]

    updates = asyncio.run(run())

    assert len(updates) == 1
    assert updates[0].result.is_error
    assert bash.execute_count == 0
