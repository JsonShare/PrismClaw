from __future__ import annotations

from prismclaw.engine.toolkit.registry.tool_runtime import ToolContext


def denied_execution_reason(
    registry: object,
    name: str,
    context: ToolContext | None,
) -> str | None:
    """执行当前轮治理终集；未装配快照的测试/headless 上下文不额外设限。"""
    if context is None:
        return None
    callable_tools = context.callable_tools
    if callable_tools is None:
        return None
    get_tool = getattr(registry, "get", None)
    tool = get_tool(name) if callable(get_tool) else None
    canonical_name = tool.name if tool is not None else name
    if canonical_name not in callable_tools:
        return f"工具 {name!r} 不在当前轮可执行工具集中"
    return None
