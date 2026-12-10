"""子代理工具面的唯一定义。

普通成员使用 ``EXPERT_MODE_TOOLS``，不含 ``TEAM_LEAD_TOOLS``，因此不能再
派生/控制子代理。``submit_handoff`` 是按 Agent Manifest 灰度的额外提交工具，
不进入这个全局集合，而由 ``_settle_tool_surface`` 对显式开启的成员临时放行。
``restricted=True`` 表示始终先按白名单收窄，绝不回退成「全放行」。
"""

from __future__ import annotations

from prismclaw.engine.execution.tools.expert_mode import EXPERT_MODE_TOOLS
from prismclaw.engine.experts.scope import ToolSurface

SUBAGENT_TOOL_SURFACE = ToolSurface(
    active=EXPERT_MODE_TOOLS,
    deferred=EXPERT_MODE_TOOLS,
    member=EXPERT_MODE_TOOLS,
    restricted=True,
)

__all__ = ["SUBAGENT_TOOL_SURFACE"]
