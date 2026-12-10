"""坏 JSON 参数修复契约（SDD §9.2）。

覆盖三类形态：截断补全、尾逗号、markdown fence。
并锁定两条不变量：
- ``to_openai_dict`` 永不产出非法 JSON（否则下一轮 provider 400）；
- ``_function_args`` 是执行层唯一解析点，失败只落到空 dict 一条路径。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from prismclaw.engine.execution.dispatch.execution_entry import (
    _dispatch_single,
    _execute_subagent_with_failsoft,
    _function_args,
    _function_args_for_execution,
    repair_json_args,
)
from prismclaw.engine.execution.dispatch.streaming_executor import StreamingExecutor
from prismclaw.engine.toolkit.registry.registry import ToolRegistry
from prismclaw.engine.toolkit.registry.tool_runtime import ToolContext
from prismclaw.schema.agent.data_types import TextBlock
from prismclaw.schema.content.content_types import ToolResult
from prismclaw.schema.llm.tool_call_types import ToolCallSlot


def _call(arguments: str) -> dict:
    return {"function": {"name": "write", "arguments": arguments}}


def test_repair_truncated_json() -> None:
    """流式截断：缺少收尾的 `"` 与 `}`。"""
    args = _function_args(_call('{"path": "a.txt", "content": "hello'))
    assert args == {"path": "a.txt", "content": "hello"}


def test_repair_trailing_comma() -> None:
    args = _function_args(_call('{"path": "a.txt", "content": "hi",}'))
    assert args == {"path": "a.txt", "content": "hi"}


def test_repair_markdown_fence() -> None:
    fenced = '```json\n{"path": "a.txt"}\n```'
    assert repair_json_args(fenced) == {"path": "a.txt"}
    assert _function_args(_call(fenced)) == {"path": "a.txt"}


def test_unrecoverable_returns_empty_dict() -> None:
    """失败路径只有一条：空 dict，交给工具自身校验。"""
    assert _function_args(_call("not json at all")) == {}
    assert _function_args(_call("")) == {}


def test_to_openai_dict_always_emits_valid_json() -> None:
    """非法负载不得原样写入 assistant.tool_calls（回放会 400）。"""
    slot = ToolCallSlot(index=0, name="write", arguments_str="not json at all")
    out = slot.to_openai_dict()
    parsed = json.loads(out["function"]["arguments"])
    assert parsed == {}


def test_to_openai_dict_uses_repaired_args() -> None:
    """历史消息与执行层看到同一份修复后的参数。"""
    slot = ToolCallSlot(index=0, name="write", arguments_str='{"path": "a.txt",}')
    out = slot.to_openai_dict()
    assert json.loads(out["function"]["arguments"]) == {"path": "a.txt"}


def test_execution_call_id_is_internal_and_dispatcher_owned() -> None:
    original_args = {"task": "first", "_call_id": "forged-by-model"}
    call = {
        "id": "call-real",
        "function": {"name": "sub_agent", "arguments": original_args},
    }

    args = _function_args_for_execution(call)

    assert args == {"task": "first", "_call_id": "call-real"}
    assert args is not original_args
    assert original_args["_call_id"] == "forged-by-model"
    # The persisted/model-facing argument parser remains untouched.
    assert _function_args(call) == original_args


class _CapturingTool:
    def __init__(self, name: str = "sub_agent") -> None:
        self.name = name
        self.description = name
        self.parameters = {"type": "object", "properties": {}}
        self.tool_class = "write"
        self.effect_class = "local_mutation"
        self.side_effect = True
        self.is_concurrency_safe = False
        self.received: list[dict[str, Any]] = []

    async def execute(self, args: dict[str, Any], _context: ToolContext) -> ToolResult:
        self.received.append(dict(args))
        return ToolResult(
            tool_call_id=args.get("_call_id", ""),
            content=[TextBlock(text="ok")],
        )


def _execution_context() -> ToolContext:
    return ToolContext(
        workspace_id="w",
        workspace_path=Path("/tmp"),
        session_id="s",
        callable_tools=None,
    )


def test_all_execution_lanes_inject_transport_call_id() -> None:
    async def run() -> None:
        context = _execution_context()

        sequential_tool = _CapturingTool("write")
        sequential_registry = ToolRegistry()
        sequential_registry.register(sequential_tool)
        sequential_call = {
            "id": "call-sequential",
            "function": {"name": "write", "arguments": "{}"},
        }
        result = await _dispatch_single(sequential_registry, sequential_call, context)
        assert not result.is_error
        assert sequential_tool.received == [{"_call_id": "call-sequential"}]

        subagent_tool = _CapturingTool()
        subagent_registry = ToolRegistry()
        subagent_registry.register(subagent_tool)
        subagent_call = {
            "id": "call-subagent",
            "function": {"name": "sub_agent", "arguments": "{}"},
        }
        result = await _execute_subagent_with_failsoft(
            subagent_registry,
            subagent_call,
            context,
            default_timeout_s=1,
        )
        assert not result.is_error
        assert subagent_tool.received == [{"_call_id": "call-subagent"}]

        streaming_tool = _CapturingTool("write")
        streaming_registry = ToolRegistry()
        streaming_registry.register(streaming_tool)
        executor = StreamingExecutor(
            tools=streaming_registry,
            tool_ctx=context,
            default_timeout_s=1,
        )
        executor.add_tool(
            {
                "id": "call-streaming",
                "function": {"name": "write", "arguments": "{}"},
            }
        )
        updates = [update async for update in executor.get_remaining_results()]
        assert len(updates) == 1
        assert not updates[0].result.is_error
        assert streaming_tool.received == [{"_call_id": "call-streaming"}]

    asyncio.run(run())
