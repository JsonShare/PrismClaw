"""Result types and pure helper functions for AgentInstance.

Extracted from ``instance.py`` to keep the AgentInstance class focused
on orchestration logic while standalone data classes and pure functions
live in a lighter module.
"""

from __future__ import annotations

from dataclasses import dataclass

from prismclaw.engine.execution.skills.runtime_state import coerce_active_invocation
from prismclaw.schema.content.content_types import ToolResult
from prismclaw.schema.services.skills import SkillInvocationState

# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------


def _coerce_skill_invocation(invoked_skill_state: object) -> SkillInvocationState | None:
    return coerce_active_invocation(invoked_skill_state)


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------


@dataclass
class AgentRunResult:
    """Aggregate returned by ``AgentInstance.run()``."""

    tool_result: ToolResult
    outcome: str
    turns: int
    tokens_input: int
    tokens_output: int
    duration_seconds: float
    model_used: str


@dataclass(frozen=True)
class SettledSubagentToolSurface:
    visible_tool_names: tuple[str, ...]
    callable_tool_names: tuple[str, ...]
