from __future__ import annotations

import contextlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from prismclaw.engine.foundation.metrics import emit

_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.S)

SOFT_BUDGET_WARNING_RATIO: Final = 0.90
"""软预算警告阈值，分母是 ``effective_window``（毛窗口 − 输出预留）。

与 ``EMERGENCY_RATIO`` 数值相同但**分母不同，不得合并**：并成一个常量，
改一处会同时移动"历史占满"和"整窗占满"两条互不相干的判据。
"""

SOFT_BUDGET_TERMINATE_RATIO: Final = 0.95
"""软预算强制收尾阈值，分母同 ``effective_window``。"""


def _strip_comments(template: str) -> str:
    """剥离模板中的 HTML 注释——注释是给人看的，不能随模板注入模型。"""
    return _HTML_COMMENT_RE.sub("", template).strip()


# Soft Budget


class SoftBudgetExhaustedError(Exception):
    """Raised by the runner when the soft-budget terminate threshold is
    crossed mid-turn.

    Caller must catch and stop dispatching new turns; the current
    turn is allowed to finish.
    """


@dataclass(frozen=True)
class SoftBudgetVerdict:
    action: str  # "none" | "warn" | "terminate"
    ratio: float
    effective_window: int
    token_usage: int

    @property
    def should_warn(self) -> bool:
        return self.action in ("warn", "terminate")

    @property
    def should_terminate(self) -> bool:
        return self.action == "terminate"


_METRIC_SOFT_BUDGET_TERMINATE = "soft_budget.terminate_triggered"


_METRIC_SOFT_BUDGET_INJECTED = "soft_budget.warning_injected"
_METRIC_SOFT_BUDGET_RATIO = "soft_budget.ratio_at_warning"


def emit_soft_budget_warning(ratio: float) -> None:
    """记一次**真正注入**的软预算警告。

    两个指标同点发：它们描述同一件事的两个侧面（发了几次 / 发的时候窗口多满），
    拆成两个调用点迟早会漂移。名字沿用删除 ``inject_budget_warning`` 之前的
    两个字符串——但那两个名字此前**从未被发出过**（只有声明，没有活路径），
    所以对下游而言这是新增数据，不是恢复旧数据。

    只在警告写进请求的 system **之后**调用。判定处就发是不准的：``last_turn``
    会把上下文 advisory 整条压掉，system 形态异常时写入也会返回 False——这两种
    情况都算"已注入"的话，计数就与模型实际看到的东西对不上。

    Best-effort：观测失败绝不能影响请求。
    """
    with contextlib.suppress(Exception):
        emit(_METRIC_SOFT_BUDGET_RATIO, ratio, kind="histogram")
        emit(_METRIC_SOFT_BUDGET_INJECTED, 1.0, kind="counter")


def evaluate_soft_budget(token_usage: int, effective_window: int) -> SoftBudgetVerdict:
    """判定是否注入警告或强制收尾。

    两层阈值（常量，不可配）：
    - ``token_usage / effective_window`` >= ``SOFT_BUDGET_WARNING_RATIO`` → warn
    - >= ``SOFT_BUDGET_TERMINATE_RATIO`` → terminate

    分母是 ``effective_window``（毛窗口 − 输出预留），**不是**历史预算 h。
    零/负窗口返回 ``action="none"``：没有可用的分母就没有占用率可言。
    """
    if effective_window <= 0:
        return SoftBudgetVerdict(
            action="none",
            ratio=0.0,
            effective_window=effective_window,
            token_usage=token_usage,
        )
    ratio = float(token_usage) / float(effective_window)
    if ratio >= SOFT_BUDGET_TERMINATE_RATIO:
        action = "terminate"
    elif ratio >= SOFT_BUDGET_WARNING_RATIO:
        action = "warn"
    else:
        action = "none"
    return SoftBudgetVerdict(
        action=action,
        ratio=ratio,
        effective_window=effective_window,
        token_usage=token_usage,
    )


def render_budget_warning(verdict: SoftBudgetVerdict) -> str:
    """把当前占用率渲染进警告正文。

    正文只有一个来源：随包发布的 ``prompts/budget_warning.md``。原先还有
    「配置内联字符串」和「配置值当路径读文件」两条分支——后者靠"含不含换行符"
    猜是正文还是路径，运维写一行正文就会被当成相对路径。正文属产品语义，
    不该由部署覆写，这两条分支一并删除。
    """
    default_path = Path(__file__).resolve().parent / "prompts" / "budget_warning.md"
    try:
        template = default_path.read_text(encoding="utf-8")
    except OSError:
        template = (
            '<system_directive scope="context_advisory">\n'
            "上下文窗口已使用 {ratio:.0%}。"
            "优先收敛：不要开启新的探索方向，先交付已有证据支持的结论。\n"
            "</system_directive>"
        )
    try:
        return _strip_comments(template).format(ratio=verdict.ratio)
    except Exception:
        # 占位符被改坏时的兜底：宁可少一句也必须有合法标签。
        return (
            '<system_directive scope="context_advisory">\n'
            f"上下文窗口已使用 {verdict.ratio:.0%}；请优先收敛已有结论。\n"
            "</system_directive>"
        )


def maybe_raise_soft_budget_exhausted(
    verdict: SoftBudgetVerdict,
    *,
    enabled: bool = True,
) -> None:
    """Raise :class:`SoftBudgetExhaustedError` when the verdict crosses
    the terminate ratio and the kill switch is on.

    ``enabled`` 由调用方从 ``compaction.safety.enable_soft_budget`` 传入；
    关掉时只保留 "warn" 行为，不再强制回合收尾。
    """
    if not enabled:
        return
    if verdict.should_terminate:
        with contextlib.suppress(Exception):
            emit(_METRIC_SOFT_BUDGET_TERMINATE, 1.0, kind="counter")
        raise SoftBudgetExhaustedError(verdict)
