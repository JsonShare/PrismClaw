from __future__ import annotations

from types import SimpleNamespace

from prismclaw.engine.subagent.core._loop_mixin import LoopMixin
from prismclaw.engine.toolkit.registry.registry import ToolRegistry
from prismclaw.schema.services.skills import SkillIdentity, SkillInvocationState


class _Tool:
    def __init__(self, name: str) -> None:
        self.name = name
        self.description = name
        self.parameters = {"type": "object", "properties": {}}
        self.tool_class = "read"
        self.effect_class = "pure_read"


def test_fork_allowed_tools_constrain_child_surface() -> None:
    registry = ToolRegistry()
    for name in ("read", "write", "bash", "tool_search"):
        registry.register(_Tool(name))
    invocation = SkillInvocationState(
        skill_name="review",
        allowed_tools_override=["read"],
        identities=[SkillIdentity(name="review", expert_name="legal")],
        is_active=True,
    )
    instance = SimpleNamespace(_tools=registry)

    def coerce(_raw: object) -> SkillInvocationState:
        return invocation

    import prismclaw.engine.subagent.core._loop_mixin as loop_module

    original = loop_module._coerce_skill_invocation
    loop_module._coerce_skill_invocation = coerce
    try:
        surface = LoopMixin._settle_tool_surface(
            instance,  # type: ignore[arg-type]
            sub_ctx=SimpleNamespace(
                invoked_skill_state={},
                turn_state=None,
                subagent_depth=1,
                session_scope=None,
            ),
        )
    finally:
        loop_module._coerce_skill_invocation = original

    assert "read" in surface.visible_tool_names
    assert "write" not in surface.visible_tool_names
    assert "bash" not in surface.visible_tool_names
    assert "tool_search" in surface.visible_tool_names
