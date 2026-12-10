"""绝对截止时点与剩余预算的唯一派生函数。

主运行的 ``LoopState.started_at`` 使用 epoch 秒，配合既有 ``hard_s`` 即可
得到绝对截止；子代理内部仍可使用 monotonic 起点。``ToolContext`` 只携带
派生出的 ``run_deadline_at``，不另存一份倒计时或预算配置。
"""

from __future__ import annotations

import time

#: 小于该值的起点只可能是进程内 monotonic（或尚未初始化的 0）。
EPOCH_ORIGIN_MIN_S = 1_000_000_000.0


def is_epoch_origin(value: float) -> bool:
    return value >= EPOCH_ORIGIN_MIN_S


def absolute_deadline(started_at: float, hard_s: float | None) -> float | None:
    if hard_s is None or hard_s <= 0 or not is_epoch_origin(started_at):
        return None
    return started_at + hard_s


def clock_now_for_origin(started_at: float) -> float:
    """纯策略注入时钟：epoch 起点配 time.time，monotonic 起点配 monotonic。"""
    return time.time() if is_epoch_origin(started_at) else time.monotonic()


def elapsed_seconds(started_at: float) -> float:
    if started_at <= 0:
        return 0.0
    current = time.time() if is_epoch_origin(started_at) else time.monotonic()
    return current - started_at


def remaining_seconds(deadline_at: float | None, *, now: float | None = None) -> float | None:
    if deadline_at is None or deadline_at <= 0:
        return None
    current = time.time() if now is None else now
    return deadline_at - current


def capped_timeout_s(
    timeout_s: float,
    deadline_at: float | None,
    *,
    now: float | None = None,
) -> float:
    """把外层工具/子代理超时夹到父级剩余 hard deadline。

    ``timeout_s <= 0`` 原本表示“不另设上限”，但父 deadline 存在时不再无限。
    截止已过时返回极小正数：调用方的 0 表示无上限，不能用 0 表达立即超时。
    """
    if deadline_at is None or deadline_at <= 0:
        return timeout_s
    remaining = max(0.0, remaining_seconds(deadline_at, now=now) or 0.0)
    bounded = remaining if timeout_s <= 0 else min(timeout_s, remaining)
    return max(bounded, 1e-6)
