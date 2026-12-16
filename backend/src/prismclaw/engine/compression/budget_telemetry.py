"""预算漂移遥测（SDD §5.5 / INV9 / 验收 32）。

``count_text`` 是 ``s``/``h``/压力比/压缩收益的唯一来源（INV9）；provider 返回的
usage 只是它的外部对照。本模块把两者的差值发成 ``budget.estimate_drift{model}``，
让生产环境能判断估算是否系统性偏移——压缩触发的时机原本对这件事是盲的。

**只读指标**：不修正 ``h``、不改阈值、不参与压缩判定、不回写 ``ResolvedBudget``。
`budget.estimate_drift` 与 ``budget.effective_window`` / ``budget.spec_miss``
同属 ``budget.*`` 命名空间（见 execution/request/model_fallback.py）。
"""

from __future__ import annotations

import contextlib

from prismclaw.engine.foundation.metrics import emit

_METRIC_ESTIMATE_DRIFT = "budget.estimate_drift"


def record_drift(*, model: str, estimate: int, actual: int) -> None:
    """发一个 ``budget.estimate_drift{model}`` 样本 = ``actual - estimate``。

    纯副作用：无返回值、不抛异常（emit 失败被吞掉——遥测不得影响主流程）、
    不碰任何预算对象。

    采样规则：
    - ``actual <= 0`` 不发：后端没回 usage（部分 OpenAI 兼容服务流式缺失），
      没有对照值可算；发出去只会把 ``-estimate`` 灌进直方图，伪造一个系统性
      负偏。此时该轮对漂移就是未知（日志哨兵同样记为 N/A）。
    - 干净写法的零漂移照发：``count`` 因此等于"有 usage 的调用数"，
      才能算出"估算恰好准确"的比例；跳过零会让分母与真实调用数脱钩。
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
