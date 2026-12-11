"""子代理工具面的唯一定义与裁决。

两件事分开：

- ``SUBAGENT_TOOL_SURFACE``：无专家作用域的子代理用这份——内置专家面，不含
  ``TEAM_LEAD_TOOLS``，因此不能再派生/控制子代理。``restricted=True`` 表示始终
  先按白名单收窄，绝不回退成「全放行」。
- ``resolve_subagent_surface``：有专家作用域时，工具面由作用域裁决——团队成员取
  ``member`` 面，团队 lead 取 ``active`` 面（含 ``TEAM_LEAD_TOOLS``）。

治理层的 ``ExpertToolSurfaceReducer`` 对子代理只读 ``surface.member`` 槽位，因此
裁决结果直接写进该槽位：一个子代理该用「成员面」还是「lead 面」是在这里算完的，
治理层不需要再猜一次。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from prismclaw.engine.execution.tools.expert_mode import EXPERT_MODE_TOOLS
from prismclaw.engine.experts.scope import ToolSurface

if TYPE_CHECKING:
    from prismclaw.engine.experts.scope import Scope

SUBAGENT_TOOL_SURFACE = ToolSurface(
    active=EXPERT_MODE_TOOLS,
    deferred=EXPERT_MODE_TOOLS,
    member=EXPERT_MODE_TOOLS,
    restricted=True,
)


def resolve_subagent_surface(scope: Scope | None) -> ToolSurface:
    """子代理该用的工具面：专家作用域优先，缺省为内置专家面。

    团队 lead 的子代理（``expert_type="team"`` 且 ``member=False``）拿到含
    ``TEAM_LEAD_TOOLS`` 的 lead 面；团队成员的子代理拿到 ``member`` 面。
    """
    if scope is None or scope.kind != "expert":
        return SUBAGENT_TOOL_SURFACE
    chosen = scope.tool_surface.member if scope.member else scope.tool_surface.active
    return ToolSurface(active=chosen, deferred=chosen, member=chosen, restricted=True)


__all__ = ["SUBAGENT_TOOL_SURFACE", "resolve_subagent_surface"]
