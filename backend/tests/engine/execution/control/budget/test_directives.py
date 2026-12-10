"""Directive 渲染：结构、强度、压制规则、文案红线。"""

from __future__ import annotations

from prismclaw.engine.execution.control.budget import (
    BudgetDecision,
    BudgetSignal,
    DirectiveAudience,
    DirectiveStrength,
    render,
)

_CONTEXT_TEXT = '<system_directive scope="context_advisory">\n上下文接近上限。\n</system_directive>'


def _decision(
    *, last_turn: bool = False, near_limit: bool = False, tools_left: int | None = None
) -> BudgetDecision:
    signals: tuple[BudgetSignal, ...] = ()
    if near_limit and not last_turn:
        signals = (BudgetSignal.RUN_BUDGET_NEAR_LIMIT,)
    return BudgetDecision(last_turn=last_turn, signals=signals, tools_left=tools_left)


def test_no_signal_no_directive() -> None:
    directives = render(_decision(), audience=DirectiveAudience.USER, context_advisory=None)
    assert directives == ()


def test_near_limit_is_advisory_and_allows_tools() -> None:
    (directive,) = render(
        _decision(near_limit=True),
        audience=DirectiveAudience.USER,
        context_advisory=None,
    )
    assert directive.scope == "budget_advisory"
    assert directive.strength is DirectiveStrength.ADVISORY
    assert directive.text.startswith('<system_directive scope="budget_advisory">')
    # 红线：advisory 不得声称工具被禁用，也不得暴露内部阈值
    assert "不要再调用工具" not in directive.text
    for forbidden in ("九成", "90%", "轮次", "冻结"):
        assert forbidden not in directive.text


def test_near_limit_reports_actual_remaining_tool_calls() -> None:
    (directive,) = render(
        _decision(near_limit=True, tools_left=3),
        audience=DirectiveAudience.USER,
    )
    assert "剩余工具调用 3 次" in directive.text
    assert "提交/验收关键产物" in directive.text


def test_context_advisory_is_passed_through_after_budget_advisory() -> None:
    directives = render(
        _decision(near_limit=True),
        audience=DirectiveAudience.USER,
        context_advisory=_CONTEXT_TEXT,
    )
    assert [d.scope for d in directives] == ["budget_advisory", "context_advisory"]
    assert directives[1].strength is DirectiveStrength.ADVISORY
    assert directives[1].text == _CONTEXT_TEXT


def test_final_turn_is_imperative_and_suppresses_everything() -> None:
    directives = render(
        _decision(last_turn=True, near_limit=True),
        audience=DirectiveAudience.USER,
        context_advisory=_CONTEXT_TEXT,
    )
    assert len(directives) == 1
    (directive,) = directives
    assert directive.scope == "final_turn"
    assert directive.strength is DirectiveStrength.IMPERATIVE
    assert "不要再调用工具" in directive.text
    # 不写死内部阈值，也不写「不要提及 X」式负面指令
    assert "九成" not in directive.text
    assert "不要提及" not in directive.text


def test_final_turn_text_depends_on_audience() -> None:
    user = render(_decision(last_turn=True), audience=DirectiveAudience.USER)[0]
    caller = render(_decision(last_turn=True), audience=DirectiveAudience.CALLER)[0]
    assert "最终回答" in user.text
    assert "任务信封" in caller.text
    assert "open_questions" in caller.text
    assert user.text != caller.text


def test_every_directive_is_a_system_directive_block() -> None:
    directives = render(
        _decision(near_limit=True),
        audience=DirectiveAudience.CALLER,
        context_advisory=_CONTEXT_TEXT,
    )
    for directive in directives:
        assert directive.text.strip().startswith("<system_directive")
        assert directive.text.strip().endswith("</system_directive>")
        assert len(directive.text) <= 400
