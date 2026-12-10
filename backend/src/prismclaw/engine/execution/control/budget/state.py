"""预算状态：``LoopState`` 的只读投影。

预算消耗量的唯一存储是 checkpoint 里的 ``LoopState``——它已被持久化、
已被 stream / tools 两处写入。再建一个可写状态就意味着每次消耗要写两份，
必然漂移。这里只做单向读取：策略拿到的是一个冻结快照。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


class LoopStateLike(Protocol):
    """``LoopState`` 的结构子集（不 import checkpoint，保持依赖单向）。"""

    started_at: float
    steps_spent: int
    tool_calls_spent: int
    tool_wrapup_step: int


@dataclass(frozen=True, slots=True)
class BudgetState:
    """一次评估所需的消耗量快照。

    ``started_at`` 是主 run 起点的 epoch 秒；0（以及旧版 monotonic 小值）
    表示尚未初始化为可跨进程比较的墙钟，由策略按「从此刻起算」处理。
    """

    started_at: float = 0.0
    steps_spent: int = 0
    tool_calls_spent: int = 0
    tool_wrapup_step: int = -1

    @classmethod
    def of(cls, loop_state: LoopStateLike) -> BudgetState:
        return cls(
            started_at=float(loop_state.started_at or 0.0),
            steps_spent=int(loop_state.steps_spent),
            tool_calls_spent=int(loop_state.tool_calls_spent),
            tool_wrapup_step=int(loop_state.tool_wrapup_step),
        )
