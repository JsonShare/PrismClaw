"""预算漂移遥测：把估算 token 与 provider usage 的差值发成指标。

只读指标：不修正 ``h``、不改阈值、不参与压缩判定、不回写 ``ResolvedBudget``。
"""

from __future__ import annotations

import contextlib

from prismclaw.engine.foundation.metrics import emit

_METRIC_ESTIMATE_DRIFT = "budget.estimate_drift"


def record_drift(*, model: str, estimate: int, actual: int) -> None:
    """发一个 ``budget.estimate_drift{model}`` 样本 = ``actual - estimate``。

    纯副作用，不抛异常（遥测不得影响主流程）。

    ``actual <= 0`` 不发：后端没回 usage，没有对照值，发出去只会把 ``-estimate``
    灌进直方图伪造系统性负偏。零漂移照发，所以 ``count`` 等于"有 usage 的调用数"，
    跳过零会让分母与真实调用数脱钩。
    """
    if actual <= 0:
        return
    with contextlib.suppress(Exception):
        emit(
            _METRIC_ESTIMATE_DRIFT,
            float(int(actual) - int(estimate)),
            kind="histogram",
            labels={"model": model},
        )


__all__ = ["record_drift"]
