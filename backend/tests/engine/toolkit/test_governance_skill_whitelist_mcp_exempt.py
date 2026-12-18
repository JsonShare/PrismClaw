"""skill allowed_tools 白名单只裁决内置工具；MCP 工具（server:tool）豁免。

MCP 工具的可达性由连接器链路裁决（owner 作用域 → server_read_only / 审批），
与 ExpertToolSurfaceReducer「不干预 MCP 工具」同一约定。
"""

from __future__ import annotations

from dataclasses import dataclass

from prismclaw.engine.security.gate.types import AllowedToolsPolicy
from prismclaw.engine.toolkit.registry.governance import (
    GovernanceInput,
    ToolGovernance,
    resolve_registry_tool_governance,
)
from prismclaw.engine.toolkit.registry.registry import ToolRegistry
from prismclaw.engine.toolkit.registry.specs import (
    ToolPermissionTraits,
    ToolSpec,
)
from prismclaw.schema.services.skills import SkillIdentity, SkillInvocationState


@dataclass
class _ServerConfig:
    server_read_only: bool = False


class _StubTool:
    """最小 Tool 协议桩：带 server_config 即被识别为 MCP 导入工具。"""

    def __init__(
        self,
        name: str,
        *,
        tool_class: str = "read",
        server_config: _ServerConfig | None = None,
    ) -> None:
        self.name = name
        self.description = f"{name} stub"
        self.parameters = {"type": "object", "properties": {}}
        self.tool_class = tool_class
        if server_config is not None:
            self.server_config = server_config


def _registry() -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(_StubTool("read"))
    registry.register(_StubTool("write", tool_class="write"))
    registry.register(_StubTool("submit_document_review"))
    registry.register(_StubTool("china-law-mcp:read_law", server_config=_ServerConfig()))
    return registry


def _invocation(allowed: list[str]) -> SkillInvocationState:
    return SkillInvocationState(
        skill_name="nonlit-review-contract",
        allowed_tools_override=allowed,
        is_active=True,
        identities=[SkillIdentity(name="nonlit-review-contract", expert_name="contract-review")],
    )


def test_skill_whitelist_restricts_builtin_but_exempts_mcp() -> None:
    resolved = resolve_registry_tool_governance(
        _registry(),
        skill_invocation=_invocation(["read", "submit_document_review"]),
    )

    # 内置工具仍受白名单约束
    assert "read" in resolved.callable_tools
    assert "submit_document_review" in resolved.callable_tools
    assert "write" not in resolved.visible_tools_for_llm
    assert "write" not in resolved.callable_tools

    # MCP 工具不受白名单约束（名字不列入 allowed_tools 也可见可调）
    assert "china-law-mcp:read_law" in resolved.visible_tools_for_llm
    assert "china-law-mcp:read_law" in resolved.callable_tools

    mcp_traces = [t for t in resolved.decision_trace if t.tool_name == "china-law-mcp:read_law"]
    assert not any(t.action == "deny" for t in mcp_traces)


def test_explicit_policy_does_not_block_mcp() -> None:
    """subagent 路径自建 AllowedToolsPolicy（同样来自技能白名单）时口径一致。"""
    catalog = [
        ToolSpec(
            name="read",
            description="r",
            permission_traits=ToolPermissionTraits(tool_class="read"),
        ),
        ToolSpec(
            name="china-law-mcp:read_law",
            description="m",
            permission_traits=ToolPermissionTraits(tool_class="read"),
            executor_kind="mcp_remote",
        ),
    ]
    resolved = ToolGovernance().resolve(
        GovernanceInput(
            catalog=catalog,
            allowed_tools_policy=AllowedToolsPolicy(allow_all=False, allowed_names=("read",)),
        )
    )
    assert "read" in resolved.callable_tools
    assert "china-law-mcp:read_law" in resolved.callable_tools
    assert "china-law-mcp:read_law" in resolved.visible_tools_for_llm
