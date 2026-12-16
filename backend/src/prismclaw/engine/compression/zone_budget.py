"""预算几何的唯一实现。

``resolve()`` 只依赖模型能力（window / max_output）与 tools_wire，产出全部几何；
``complete(budget, shell=...)`` 再用段级 cap 后的实测壳长收口 ``history``。

几何常量定义在本模块；本模块不读 config，其它模块不得另立数值或二次求窗口。
其它模块只能消费 ``ResolvedBudget``，不得自行推导。

恒等式：``s + d + r + tools + h ≡ w``（s 在 resolve 后是 s_budget，complete 后是实测壳长）。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Final

UNKNOWN_WINDOW_TOKENS: Final = 32_768
"""模型未登记 context_window 时的保守兜底。"""

RESERVE_FLOOR: Final = 1_024
"""输出预留 r 的下界。"""

RESERVE_CAP_DIVISOR: Final = 4
"""输出预留 r 的上界 = w // RESERVE_CAP_DIVISOR。"""

KEEP_RECENT_CAP_RATIO: Final = 0.5
"""保留最近段的硬上限占 h 的比例（clamp_keep_recent）。"""

PROFILE_THRESHOLD_SMALL: Final = 65_536
"""w < 64K → conservative。"""

PROFILE_THRESHOLD_LARGE: Final = 262_144
"""w ≥ 256K → aggressive；其间 balanced。"""


def select_profile(window: int) -> str:
    """按窗口大小自动选档。用户不可配，纯代码逻辑。"""
    if window < PROFILE_THRESHOLD_SMALL:
        return "conservative"
    if window < PROFILE_THRESHOLD_LARGE:
        return "balanced"
    return "aggressive"


PROFILE_TABLE: Final[dict[str, dict[str, float]]] = {
    "conservative": {
        "output_ratio": 0.25,
        "dynamic_ratio": 0.06,
        "system_cap_ratio": 0.20,
        "working_set_ratio": 0.06,
        "compact_trigger": 0.60,
    },
    "balanced": {
        "output_ratio": 0.1875,
        "dynamic_ratio": 0.09375,
        "system_cap_ratio": 0.25,
        "working_set_ratio": 0.0916,
        "compact_trigger": 0.65,
    },
    "aggressive": {
        "output_ratio": 0.125,
        "dynamic_ratio": 0.125,
        "system_cap_ratio": 0.30,
        "working_set_ratio": 0.15,
        "compact_trigger": 0.75,
    },
}

TOOL_RESULT_SKELETON_BYTES_PER_TOKEN: Final = 2
"""工具结果超过「窗口 token 数 × 本倍数」个 UTF-8 字节即剥成骨架。

单位是 UTF-8 字节而非字符：CJK 结果 100K 字符就是 300K 字节，按字符判会漏。
用倍数而非绝对字节，阈值才能跟着窗口缩放——写死 262144 在 32K 窗口下等于
永不触发。派生入口唯一：``ResolvedBudget.result_skeleton_bytes``。
"""


@dataclass(frozen=True, slots=True)
class ResolvedBudget:
    """唯一预算对象。几何量全部在这里，下游模块只读不算。

    frozen + slots：防止中途被改写导致预算与钳制不一致。
    """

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

    tools_wire: int = 0
    """工具 schema 实际线上开销，已从 h 中扣除。"""
    shell: int = 0
    """实测壳长（段级 cap 后），complete 前为 0。"""
    keep_recent: int = 0
    """保留最近段预算 = working_set_ratio × h。"""

    @property
    def effective_window(self) -> int:
        """soft_budget 的分母：毛窗口减输出预留，不二次扣减。"""
        return max(0, self.window - self.reserve)

    @property
    def result_skeleton_bytes(self) -> int:
        """工具结果剥骨架的 UTF-8 字节阈值 = ``window × 倍数``。

        派生而不是字段：存一份就会与 ``window`` 漂移，小模型下骨架保护会静默失效。
        """
        return self.window * TOOL_RESULT_SKELETON_BYTES_PER_TOKEN


def resolve(
    *,
    window: int,
    max_output: int,
    tools_wire: int = 0,
    profile: str | None = None,
) -> ResolvedBudget:
    """按模型能力解析几何。

    - window 必须是激活模型的毛 context_window，调用方保证（无 override）。
    - max_output 来自同一模型的 max_output_tokens。
    - profile 缺省按 window 自动选；显式指定仅供测试注入，生产路径不传。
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

    # h 的保守下界：按壳上限算；实测壳 ≤ s_budget 时 h 只会更大。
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
        # 保守 h 下也算出执行值，保证只调 resolve 的调用方拿不到 0。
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
