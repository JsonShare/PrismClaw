"""预算配置：不可变上限 + 派生值 + 入口归一。

三条约定：

* ``None`` 是唯一的「不限制」表示；0 与缺省在入口被归一为 ``None``。
* 派生值（reserve / per-call cap / 收敛阈值）不配置，由上限推出。
* 时间维度是整体开关：没有 ``max_seconds`` 就没有软/硬时点，
  也不存在「只有软阈值」的配置。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from prismclaw.schema.config.config import RunBudgetConfig

# 派生规则（与重构前逐值一致，不得随意调整）
_RESERVE_FRACTION = 0.25
_RESERVE_FLOOR_S = 20.0
_RESERVE_CEIL_S = 120.0
_CALL_CAP_FRACTION = 0.6
_CALL_CAP_FLOOR_S = 90.0
_CALL_CAP_CEIL_S = 240.0
_CONVERGE_MIN_TOOLS = 2


def _clamp(value: float, floor: float, ceil: float) -> float:
    return min(max(value, floor), ceil)


@dataclass(frozen=True, slots=True)
class BudgetConfig:
    """一次 run 的资源上限。

    ``max_steps`` / ``max_tool_calls`` / ``max_seconds`` 为 ``None`` 即不限制；
    主循环的 step / tool 上限由配置层 ``ge=1`` 保证非空。
    """

    max_steps: int | None = None
    max_tool_calls: int | None = None
    max_seconds: float | None = None
    soft_seconds: float | None = None

    def __post_init__(self) -> None:
        if self.max_seconds is None:
            if self.soft_seconds is not None:
                raise ValueError("soft_seconds 需要 max_seconds；没有硬上限时软阈值无意义")
            return
        if self.soft_seconds is not None and self.soft_seconds >= self.max_seconds:
            raise ValueError("soft_seconds 必须小于 max_seconds")

    # ── 派生值 ──

    @property
    def is_unlimited(self) -> bool:
        return self.max_steps is None and self.max_tool_calls is None and self.max_seconds is None

    @property
    def reserve_seconds(self) -> float:
        """硬截止前的收尾缓冲；无硬上限时为 0。"""
        if self.max_seconds is None:
            return 0.0
        return _clamp(self.max_seconds * _RESERVE_FRACTION, _RESERVE_FLOOR_S, _RESERVE_CEIL_S)

    @property
    def per_call_cap(self) -> float:
        """单次 LLM 调用的墙钟上限；无硬上限时为 0（不设）。"""
        if self.max_seconds is None:
            return 0.0
        return _clamp(self.max_seconds * _CALL_CAP_FRACTION, _CALL_CAP_FLOOR_S, _CALL_CAP_CEIL_S)

    @property
    def converge_tools(self) -> int:
        """工具剩余量进入收敛态的阈值；无工具上限时为 0。"""
        if self.max_tool_calls is None:
            return 0
        return max(_CONVERGE_MIN_TOOLS, self.max_tool_calls // 3)

    # ── 工厂 ──

    @classmethod
    def unlimited(cls) -> BudgetConfig:
        return cls()

    @classmethod
    def from_run_config(cls, config: RunBudgetConfig) -> BudgetConfig:
        """主循环：配置值 0 视为未启用该维度。"""
        return cls(
            max_steps=int(config.steps),
            max_tool_calls=int(config.tool_calls),
            max_seconds=float(config.hard_s) if config.hard_s > 0 else None,
            soft_seconds=float(config.soft_s) if config.soft_s > 0 else None,
        )

    @classmethod
    def from_manifest(
        cls,
        *,
        max_turns: int | None,
        timeout_seconds: float | None,
    ) -> BudgetConfig:
        """子代理：缺省 / 0 / 负数一律视为不限制。"""
        return cls(
            max_steps=max_turns if max_turns and max_turns > 0 else None,
            max_seconds=(timeout_seconds if timeout_seconds and timeout_seconds > 0 else None),
        )
