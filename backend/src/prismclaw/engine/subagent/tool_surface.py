"""子代理工具面的唯一定义与裁决。

两件事分开：

- ``SUBAGENT_TOOL_SURFACE``：无专家作用域的子代理用这份——内置专家面，不含
  ``TEAM_LEAD_TOOLS``，因此不能再派生/控制子代理。``restricted=True`` 表示始终
  先按白名单收窄，绝不回退成「全放行」。
- ``resolve_subagent_surface``：有专家作用域时，工具面由作用域裁决——团队成员取
  ``member`` 面；团队 lead 取 ``active`` 面（含 ``TEAM_LEAD_TOOLS``）并保留
  ``deferred`` 槽位（含 ``DEFERRED_TEAM_TOOLS``，与主循环同一检索面）。

治理层 ``ExpertToolSurfaceReducer`` 对子代理读 ``member`` 槽位、对主循环读
``active``/``deferred`` 槽位；lead 分支把 ``active`` 同步进 ``member``，因此
「成员面还是 lead 面」在这里一次算完，治理层不需要再猜一次。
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
    ``TEAM_LEAD_TOOLS`` 的 lead 面，并保留 ``deferred`` 槽位供工具检索；
    团队成员的子代理拿到 ``member`` 面（无延迟解锁）。
    """
    if scope is None or scope.kind != "expert":
        return SUBAGENT_TOOL_SURFACE
    if scope.member:
        member = scope.tool_surface.member
        return ToolSurface(active=member, deferred=member, member=member, restricted=True)
    return ToolSurface(
        active=scope.tool_surface.active,
        deferred=scope.tool_surface.deferred,
        member=scope.tool_surface.active,
        restricted=True,
    )


__all__ = ["SUBAGENT_TOOL_SURFACE", "resolve_subagent_surface"]
