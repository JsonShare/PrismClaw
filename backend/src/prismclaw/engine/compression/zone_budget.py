"""预算几何的单一实现（INV1/INV2/INV4/INV12/INV15）。

``resolve()`` 只依赖模型能力（window / max_output）与 tools_wire，产出全部几何：

- ``history`` 在这一步取 h 的保守下界——按壳上限 ``s_budget`` 代入，因为此刻
  还没有实测壳长。任何只调 resolve 的调用方拿到的 keep_recent 都非 0。
- ``complete(budget, shell=...)`` 用段级 cap 后的实测壳长 s 换掉 ``s_budget``，
  得到实测 h，并按档位比例重算 keep_recent。生产路径在静态壳构建后立刻调用它
  （``context_preparation.build``），所以下游看到的 ``history`` 是实测值。

所有固定值来自 ``context_constants``；本模块不读 config，不写预算数值字面量。
这是几何的唯一实现——其它模块只能消费 ``ResolvedBudget``，不得自行推导。

窗口语义（D40）：``window`` 是模型的毛 context_window，预留 r 在几何里单独扣除。
所以 soft_budget 用的 ``effective_window = window - reserve``，而不是二次扣减的
``get_effective_context_window``（后者已随旧几何废弃）。

恒等式：``s + d + r + tools + h ≡ w``（s 在 resolve 后是 s_budget，complete 后是实测壳长）。
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from prismclaw.engine.context.context_constants import (
    PROFILE_TABLE,
    RESERVE_CAP_DIVISOR,
    RESERVE_FLOOR,
    TOOL_RESULT_SKELETON_BYTES_PER_TOKEN,
    select_profile,
)


@dataclass(frozen=True, slots=True)
class ResolvedBudget:
    """唯一预算对象。几何量全部在这里，下游模块只读不算。

    frozen + slots：防止中途被改写导致预算与钳制不一致（INV3）。
    """

    # ── 几何（窗口四段 + 历史）──
    window: int
    """模型毛 context_window。"""
    reserve: int
    """输出预留 r，已单独从几何扣除。"""
    s_budget: int
    """冻结系统区上限（soft_budget 的段级 cap）。"""
    dynamic: int
    """动态区（工具结果 + 状态）。"""
    history: int
    """可给历史消息的 token 数 h；resolve 后是保守下界，complete 后是实测值。"""
    profile: str
    """档位名（conservative / balanced / aggressive）。"""
    compact_ratio: float
    """历史压缩触发比例，分母是 h（来自档位 compact_trigger）。"""

    # ── 实测与派生 ──
    tools_wire: int = 0
    """工具 schema 实际线上开销，已从 h 中扣除。"""
    shell: int = 0
    """实测壳长（段级 cap 后），complete 前为 0。"""
    keep_recent: int = 0
    """保留最近段预算 = working_set_ratio × h。"""

    @property
    def effective_window(self) -> int:
        """soft_budget 的分母（D38/D40）：毛窗口减输出预留，不再二次扣减。"""
        return max(0, self.window - self.reserve)

    @property
    def result_skeleton_bytes(self) -> int:
        """工具结果剥骨架的 UTF-8 字节阈值（SDD §5.3/§5.7 / 验收 17）。

        随毛窗口缩放：``window × TOOL_RESULT_SKELETON_BYTES_PER_TOKEN``，
        131072 窗口下等于 262144 字节。派生量不是字段——存一份就会与
        ``window`` 漂移，小模型下的骨架保护会静默失效。
        """
        return self.window * TOOL_RESULT_SKELETON_BYTES_PER_TOKEN


def resolve(
    *,
    window: int,
    max_output: int,
    tools_wire: int = 0,
    profile: str | None = None,
) -> ResolvedBudget:
    """按模型能力解析几何（INV2/INV4/INV12）。

    - window 必须是激活模型的毛 context_window；调用方负责保证（无 override）。
    - max_output 来自同一模型的 max_output_tokens。
    - profile 缺省按 window 自动选；允许显式指定仅供测试注入，生产路径不传。
    """
    if window <= 0:
        raise ValueError(f"invalid context window: {window}")

    chosen = profile or select_profile(window)
    ratios = PROFILE_TABLE[chosen]

    w = int(window)
    reserve = min(
        max(int(ratios["output_ratio"] * w), RESERVE_FLOOR),
        w // RESERVE_CAP_DIVISOR,
    )
    if max_output and max_output > 0:
        reserve = min(reserve, max_output) if max_output >= RESERVE_FLOOR else reserve
    s_budget = int(ratios["system_cap_ratio"] * w)
    dynamic = int(ratios["dynamic_ratio"] * w)
    tools = max(0, int(tools_wire))

    # h 的保守下界：按壳上限算（最保守）；实测壳 ≤ s_budget 时 h 只会更大。
    history = w - reserve - s_budget - dynamic - tools

    return ResolvedBudget(
        window=w,
        reserve=reserve,
        s_budget=s_budget,
        dynamic=dynamic,
        history=history,
        profile=chosen,
        compact_ratio=float(ratios["compact_trigger"]),
        tools_wire=tools,
        # 保守 h 下的执行值，保证只调 resolve 的调用方拿不到 0。
        keep_recent=int(ratios["working_set_ratio"] * max(0, history)),
    )


def complete(budget: ResolvedBudget, *, shell: int) -> ResolvedBudget:
    """用实测壳长收口 h。shell 是段级 cap 后的实测壳长，不是 s_budget。"""
    s = max(0, int(shell))
    h = budget.window - budget.reserve - s - budget.dynamic - budget.tools_wire
    ratios = PROFILE_TABLE[budget.profile]

    return replace(
        budget,
        shell=s,
        history=h,
        keep_recent=int(ratios["working_set_ratio"] * max(0, h)),
    )
