"""预算指令：统一的披露结构与压制规则。

三条铁律：

* 只有「最后一轮」是 imperative，且只有它可以要求「不要再调用工具」——
  宿主必须同时冻结工具，否则文案与行为不一致。
* 其余信号只能是 advisory，不得声称工具被禁用。
* 最后一轮压制本轮其它 advisory：同一轮里「收敛」与「收尾」两种强度
  并存会让模型无所适从。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from prismclaw.engine.execution.control.budget.decision import (
    BudgetDecision,
    BudgetSignal,
)


class DirectiveAudience(StrEnum):
    """披露对象：主循环面向最终用户，子代理面向父 Agent。"""

    USER = "user"
    CALLER = "caller"


class DirectiveStrength(StrEnum):
    ADVISORY = "advisory"
    IMPERATIVE = "imperative"


@dataclass(frozen=True, slots=True)
class Directive:
    scope: str
    strength: DirectiveStrength
    text: str


_FINAL_TURN_TEXT: dict[DirectiveAudience, str] = {
    DirectiveAudience.USER: (
        '<system_directive scope="final_turn">\n'
        "本轮到此收尾。基于已有信息给出最终回答；证据不足处明确列出未覆盖项与所需下一步。"
        "不要再调用工具。\n"
        "</system_directive>"
    ),
    DirectiveAudience.CALLER: (
        '<system_directive scope="final_turn">\n'
        "本轮到此收尾。按任务信封要求输出结构化结论；未覆盖项写入 open_questions，"
        "不要解释中断原因。\n"
        "</system_directive>"
    ),
}

_BUDGET_ADVISORY_TEXT = (
    '<system_directive scope="budget_advisory">\n'
    "接近本轮处理上限。优先收敛：不要开启新的探索方向，先交付已有证据支持的结论；"
    "确有必要时只补齐关键证据。\n"
    "</system_directive>"
)


def render(
    decision: BudgetDecision,
    *,
    audience: DirectiveAudience,
    context_advisory: str | None = None,
) -> tuple[Directive, ...]:
    """把决策渲染成本轮要注入的指令序列（只进 system，仅本次请求）。

    ``context_advisory`` 由上下文预算提供（模板可被运维覆盖），此处只负责
    包结构与压制，不掺入 token 阈值判定。
    """
    if decision.last_turn:
        return (
            Directive(
                scope="final_turn",
                strength=DirectiveStrength.IMPERATIVE,
                text=_FINAL_TURN_TEXT[audience],
            ),
        )

    directives: list[Directive] = []
    if BudgetSignal.RUN_BUDGET_NEAR_LIMIT in decision.signals:
        directives.append(
            Directive(
                scope="budget_advisory",
                strength=DirectiveStrength.ADVISORY,
                text=_BUDGET_ADVISORY_TEXT,
            )
        )
    if context_advisory:
        directives.append(
            Directive(
                scope="context_advisory",
                strength=DirectiveStrength.ADVISORY,
                text=context_advisory,
            )
        )
    return tuple(directives)
