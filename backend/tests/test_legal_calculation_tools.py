"""Mechanical TR-8.1–8.3 tests for the independent legal arithmetic scripts."""

from __future__ import annotations

import copy
import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest

BACKEND = Path(__file__).resolve().parents[1]
EXPERTS = BACKEND / ".prismclaw" / "experts"


def _find_pkg_skill(pkg_hint: str, skill_hint: str) -> Path:
    """动态查找包含指定技能的专家包路径（恰好命中一个，否则报错）。"""
    matches = [
        d for d in sorted(EXPERTS.iterdir())
        if d.is_dir() and (d / "skills" / skill_hint / "SKILL.md").exists()
    ]
    if len(matches) != 1:
        raise RuntimeError(f"期望恰好 1 个包含 {skill_hint} 的包，实际 {len(matches)}: {matches}")
    return matches[0]


PERSONAL_ROOT = _find_pkg_skill("family-team", "lit-case-intake")
CORPORATE_ROOT = _find_pkg_skill("equity-dispute", "nonlit-corporate-governance")


def _load_script(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


lending = _load_script(
    "task8_calculate_lending",
    PERSONAL_ROOT / "scripts" / "calculate_lending.py",
)
corporate = _load_script(
    "task8_calculate_corporate_facts",
    CORPORATE_ROOT
    / "skills"
    / "equity-dispute-playbook"
    / "scripts"
    / "calculate_corporate_facts.py",
)


@pytest.fixture
def r6_input() -> dict[str, Any]:
    path = PERSONAL_ROOT / "tests" / "fixtures" / "lending-r6.json"
    return json.loads(path.read_text(encoding="utf-8"), parse_float=lending.Decimal)


def _r6_calculate(raw: dict[str, Any], allocation: str) -> dict[str, Any]:
    config = copy.deepcopy(raw)
    config["allocation"] = allocation
    return lending.calculate_from_dict(config)


def _corporate_call(operation: str, facts: dict[str, Any], as_of: str = "2026-12-08") -> dict:
    return corporate.calculate_from_dict(
        {"operation": operation, "as_of_date": as_of, "facts": facts}
    )


def test_r6_interest_first_replays_each_repayment(r6_input: dict[str, Any]) -> None:
    result = _r6_calculate(r6_input, "interest_first")

    assert result["assumptions"]["include_start"] is True
    assert result["assumptions"]["include_end"] is False
    assert result["assumptions"]["day_count"] == 365
    assert result["assumptions"]["rounding"] == {
        "money_quantum": "0.01",
        "mode": "ROUND_HALF_UP",
        "interest_scope": "per_segment",
        "method": "round(raw_interest / money_quantum) * money_quantum per segment",
        "cash_amounts": "must be an integer multiple of money_quantum; never silently rounded",
    }
    assert [segment["days"] for segment in result["segments"]] == [0, 181, 215, 301]
    assert [segment["interest_for_period"] for segment in result["segments"]] == [
        "0.00",
        "2975.34",
        "3427.35",
        "4473.08",
    ]

    first, second, valuation = result["segments"][1:]
    assert first["accrued_interest_before_event"] == "2975.34"
    assert first["paid_interest"] == "2975.34"
    assert first["paid_principal"] == "3024.66"
    assert first["closing_principal"] == "96975.34"
    assert first["closing_unpaid_interest"] == "0.00"

    assert second["opening_principal"] == "96975.34"
    assert second["accrued_interest_before_event"] == "3427.35"
    assert second["paid_interest"] == "3427.35"
    assert second["paid_principal"] == "6572.65"
    assert second["closing_principal"] == "90402.69"
    assert second["closing_unpaid_interest"] == "0.00"

    assert valuation["event_type"] == "valuation_accrual"
    assert valuation["paid_interest"] == "0.00"
    assert valuation["closing_principal"] == "90402.69"
    assert valuation["closing_unpaid_interest"] == "4473.08"
    assert result["totals"] == {
        "total_disbursed": "100000.00",
        "total_repaid": "16000.00",
        "total_interest_accrued": "10875.77",
        "total_interest_paid": "6402.69",
        "total_principal_paid": "9597.31",
        "total_excess_repayments": "0.00",
        "closing_principal": "90402.69",
        "closing_unpaid_interest": "4473.08",
        "closing_principal_plus_unpaid_interest": "94875.77",
    }


def test_r6_principal_first_replays_each_repayment(r6_input: dict[str, Any]) -> None:
    result = _r6_calculate(r6_input, "principal_first")

    assert [segment["days"] for segment in result["segments"]] == [0, 181, 215, 301]
    assert [segment["interest_for_period"] for segment in result["segments"]] == [
        "0.00",
        "2975.34",
        "3322.19",
        "4156.27",
    ]
    first, second, valuation = result["segments"][1:]

    assert first["paid_interest"] == "0.00"
    assert first["paid_principal"] == "6000.00"
    assert first["closing_principal"] == "94000.00"
    assert first["closing_unpaid_interest"] == "2975.34"

    assert second["opening_principal"] == "94000.00"
    assert second["accrued_interest_before_event"] == "6297.53"
    assert second["paid_interest"] == "0.00"
    assert second["paid_principal"] == "10000.00"
    assert second["closing_principal"] == "84000.00"
    assert second["closing_unpaid_interest"] == "6297.53"

    assert valuation["closing_principal"] == "84000.00"
    assert valuation["closing_unpaid_interest"] == "10453.80"
    assert result["totals"]["total_interest_accrued"] == "10453.80"
    assert result["totals"]["total_interest_paid"] == "0.00"
    assert result["totals"]["total_principal_paid"] == "16000.00"
    assert result["totals"]["closing_principal_plus_unpaid_interest"] == "94453.80"


def test_lending_output_is_byte_for_byte_replayable(r6_input: dict[str, Any]) -> None:
    first = _r6_calculate(r6_input, "interest_first")
    second = lending.calculate_from_dict(copy.deepcopy(r6_input))
    assert json.dumps(first, ensure_ascii=False, sort_keys=True) == json.dumps(
        second, ensure_ascii=False, sort_keys=True
    )


@pytest.mark.parametrize(
    ("include_start", "include_end", "expected_days", "expected_interest"),
    [
        (True, False, 2, "120.00"),
        (False, True, 2, "120.00"),
        (True, True, 3, "180.00"),
        (False, False, 1, "60.00"),
    ],
)
def test_lending_leap_day_and_endpoint_boundaries(
    include_start: bool,
    include_end: bool,
    expected_days: int,
    expected_interest: str,
) -> None:
    result = lending.calculate(
        [{"date": "2024-02-28", "type": "disbursement", "amount": "365000.00"}],
        annual_rate="0.06",
        valuation_date="2024-03-01",
        day_count=365,
        include_start=include_start,
        include_end=include_end,
        allocation="interest_first",
        rounding={
            "money_quantum": "0.01",
            "mode": "ROUND_HALF_UP",
            "interest_scope": "per_segment",
        },
        currency="CNY",
    )
    valuation = result["segments"][-1]
    assert valuation["days"] == expected_days
    assert valuation["interest_for_period"] == expected_interest


def test_lending_same_day_events_do_not_double_count_interest() -> None:
    result = lending.calculate(
        [
            {"date": "2025-01-10", "type": "disbursement", "amount": "100000.00"},
            {"date": "2025-01-10", "type": "repayment", "amount": "1000.00"},
            {"date": "2025-01-10", "type": "repayment", "amount": "2000.00"},
        ],
        annual_rate="0.06",
        valuation_date="2025-01-10",
        day_count=365,
        include_start=True,
        include_end=True,
        allocation="interest_first",
        rounding={
            "money_quantum": "0.01",
            "mode": "ROUND_HALF_UP",
            "interest_scope": "per_segment",
        },
        currency="CNY",
    )
    assert [segment["days"] for segment in result["segments"]] == [0, 0, 0, 0]
    assert result["totals"]["closing_principal"] == "97000.00"


def test_lending_rejects_future_events_and_missing_explicit_config(
    r6_input: dict[str, Any],
) -> None:
    future = copy.deepcopy(r6_input)
    future["events"].append({"date": "2026-12-09", "type": "repayment", "amount": "1.00"})
    with pytest.raises(ValueError, match="after valuation_date"):
        lending.calculate_from_dict(future)

    missing_date = copy.deepcopy(r6_input)
    del missing_date["valuation_date"]
    with pytest.raises(ValueError, match="missing required keys: valuation_date"):
        lending.calculate_from_dict(missing_date)

    missing_start = copy.deepcopy(r6_input)
    del missing_start["include_start"]
    with pytest.raises(ValueError, match="include_start"):
        lending.calculate_from_dict(missing_start)


def test_lending_rejects_unknown_fees_float_and_unrounded_cash(
    r6_input: dict[str, Any],
) -> None:
    fee = copy.deepcopy(r6_input)
    fee["events"][1]["type"] = "fee"
    with pytest.raises(ValueError, match="must be disbursement, repayment or rate_change"):
        lending.calculate_from_dict(fee)

    floating_rate = copy.deepcopy(r6_input)
    floating_rate["annual_rate"] = 0.06
    with pytest.raises(ValueError, match="must be a decimal string"):
        lending.calculate_from_dict(floating_rate)

    fractional_cent = copy.deepcopy(r6_input)
    fractional_cent["events"][1]["amount"] = "6000.001"
    with pytest.raises(ValueError, match="refusing to silently round"):
        lending.calculate_from_dict(fractional_cent)

    unknown = copy.deepcopy(r6_input)
    unknown["old_valuation_date"] = "2026-12-08"
    with pytest.raises(ValueError, match="unknown keys: old_valuation_date"):
        lending.calculate_from_dict(unknown)


def test_lending_accepts_non_power_of_ten_money_step_for_interest_only() -> None:
    result = lending.calculate(
        [{"date": "2025-01-01", "type": "disbursement", "amount": "1000.00"}],
        annual_rate="0.06",
        valuation_date="2025-01-31",
        day_count=365,
        include_start=True,
        include_end=False,
        allocation="interest_first",
        rounding={
            "money_quantum": "0.05",
            "mode": "ROUND_HALF_UP",
            "interest_scope": "per_segment",
        },
        currency="CNY",
    )
    # raw interest = 1000 * 0.06 * 30 / 365 = 4.9315..., nearest 0.05 = 4.95.
    assert result["segments"][-1]["interest_for_period"] == "4.95"
    assert result["totals"]["closing_unpaid_interest"] == "4.95"

    with pytest.raises(ValueError, match="integer multiple of money_quantum"):
        lending.calculate(
            [{"date": "2025-01-01", "type": "disbursement", "amount": "1000.03"}],
            annual_rate="0.06",
            valuation_date="2025-01-31",
            day_count=365,
            include_start=True,
            include_end=False,
            allocation="interest_first",
            rounding={
                "money_quantum": "0.05",
                "mode": "ROUND_HALF_UP",
                "interest_scope": "per_segment",
            },
            currency="CNY",
        )


def test_lending_rate_change_uses_old_rate_before_change_then_new_rate() -> None:
    result = lending.calculate(
        [
            {"date": "2025-01-01", "type": "disbursement", "amount": "10000.00"},
            {"date": "2025-02-01", "type": "rate_change", "annual_rate": "0.12"},
        ],
        annual_rate="0.06",
        valuation_date="2025-03-01",
        day_count=365,
        include_start=True,
        include_end=False,
        allocation="interest_first",
        rounding={
            "money_quantum": "0.01",
            "mode": "ROUND_HALF_UP",
            "interest_scope": "per_segment",
        },
        currency="CNY",
    )
    assert result["segments"][1]["annual_rate"] == "0.06"
    assert result["segments"][1]["days"] == 31
    assert result["segments"][1]["new_annual_rate"] == "0.12"
    assert result["segments"][2]["annual_rate"] == "0.12"
    assert result["segments"][2]["days"] == 28


def test_tr8_1_r6_contribution_calendar_never_substitutes_run_date() -> None:
    facts = {
        "material_date": "2025-03-10",
        "due_date": "2025-06-30",
        "facts_through": "2025-03-10",
        "paid_status": "unknown",
    }
    result = _corporate_call("contribution_calendar", facts, as_of="2026-12-10")

    assert result["material_date"] == "2025-03-10"
    assert result["as_of_date"] == "2026-12-10"
    assert result["calendar"]["as_of_relation_to_due"] == "after_due_date"
    assert result["calendar"]["signed_days_due_to_as_of"] == 528
    assert result["calendar"]["elapsed_days_material_to_as_of"] == 640
    assert result["reported_contribution"] == {
        "paid_status_at_facts_through": "unknown",
        "current_status_at_as_of": "not_established",
    }
    assert result["scope"]["breach_notice_cure_forfeiture_and_loss_of_rights"] == ("not_assessed")
    assert "overdue" not in json.dumps(result, ensure_ascii=False).lower()

    at_material_date = _corporate_call("contribution_calendar", facts, as_of="2025-03-10")
    assert at_material_date["calendar"]["as_of_relation_to_due"] == "before_due_date"
    assert at_material_date["calendar"]["as_of_relation_to_material"] == "on_material_date"
    assert at_material_date["calendar"]["material_relation_to_due"] == "before_due_date"
    assert at_material_date["reported_contribution"]["current_status_at_as_of"] == (
        "not_established"
    )
    serialized_historical = json.dumps(at_material_date, ensure_ascii=False).lower()
    assert "overdue" not in serialized_historical
    assert '"breach_notice_cure_forfeiture_and_loss_of_rights": "not_assessed"' in (
        serialized_historical
    )
    assert (
        at_material_date["scope"]["breach_notice_cure_forfeiture_and_loss_of_rights"]
        == "not_assessed"
    )

    before_material = _corporate_call(
        "contribution_calendar",
        {"material_date": "2025-03-10", "due_date": "2025-06-30"},
        as_of="2025-03-01",
    )
    assert before_material["calendar"]["as_of_relation_to_material"] == ("before_material_date")
    assert before_material["calendar"]["as_of_relation_to_due"] == "before_due_date"
    assert before_material["calendar"]["elapsed_days_material_to_as_of"] == -9

    without_status = _corporate_call(
        "contribution_calendar",
        {"material_date": "2025-03-10", "due_date": "2025-06-30"},
        as_of="2026-12-10",
    )
    assert without_status["facts_through"] is None
    assert without_status["reported_contribution"]["paid_status_at_facts_through"] == ("unknown")
    assert without_status["reported_contribution"]["current_status_at_as_of"] == ("not_established")

    missing_as_of = {"operation": "contribution_calendar", "facts": facts}
    with pytest.raises(ValueError, match="missing required keys: as_of_date"):
        corporate.calculate_from_dict(missing_as_of)


def test_r6_contribution_example_file_uses_material_date_as_historical_as_of() -> None:
    path = (
        CORPORATE_ROOT
        / "skills"
        / "equity-dispute-playbook"
        / "scripts"
        / "examples"
        / "contribution-r6.json"
    )
    raw = json.loads(path.read_text(encoding="utf-8"), parse_float=corporate.Decimal)
    result = corporate.calculate_from_dict(raw)
    assert result["material_date"] == "2025-03-10"
    assert result["as_of_date"] == "2025-03-10"
    assert result["due_date"] == "2025-06-30"
    assert result["calendar"]["as_of_relation_to_due"] == "before_due_date"
    assert result["calendar"]["signed_days_due_to_as_of"] == -112
    assert result["reported_contribution"]["paid_status_at_facts_through"] == "unknown"
    assert result["reported_contribution"]["current_status_at_as_of"] == "not_established"
    assert result["scope"]["breach_notice_cure_forfeiture_and_loss_of_rights"] == ("not_assessed")


def test_contribution_calendar_known_unpaid_fact_still_is_not_breach_conclusion() -> None:
    result = _corporate_call(
        "contribution_calendar",
        {
            "material_date": "2025-03-10",
            "due_date": "2025-06-30",
            "facts_through": "2026-12-08",
            "paid_status": "unpaid",
        },
    )
    assert result["reported_contribution"]["paid_status_at_facts_through"] == "unpaid"
    assert result["reported_contribution"]["current_status_at_as_of"] == "reported_as_of"
    assert result["scope"]["breach_notice_cure_forfeiture_and_loss_of_rights"] == ("not_assessed")

    with pytest.raises(ValueError, match="must not be after as_of_date"):
        _corporate_call(
            "contribution_calendar",
            {
                "material_date": "2025-03-10",
                "due_date": "2025-06-30",
                "facts_through": "2026-12-09",
                "paid_status": "unknown",
            },
        )


@pytest.mark.parametrize(
    ("include_start", "include_end", "expected"),
    [
        (True, False, 29),
        (False, True, 29),
        (True, True, 30),
        (False, False, 28),
    ],
)
def test_corporate_calendar_days_are_explicit(
    include_start: bool, include_end: bool, expected: int
) -> None:
    result = _corporate_call(
        "date_interval",
        {
            "start_date": "2024-02-10",
            "end_date": "2024-03-10",
            "include_start": include_start,
            "include_end": include_end,
        },
    )
    assert result["days"] == expected
    assert result["calendar_elapsed_days"] == 29

    projected = _corporate_call(
        "date_interval",
        {
            "start_date": "2026-12-01",
            "end_date": "2026-12-11",
            "include_start": True,
            "include_end": False,
        },
        as_of="2026-12-10",
    )
    assert projected["days"] == 10
    assert projected["as_of_date"] == "2026-12-10"
    assert projected["end_date"] == "2026-12-11"


def test_tr8_3_equity_dilution_and_rounding_residual() -> None:
    result = _corporate_call(
        "equity_dilution",
        {
            "change_date": "2025-01-01",
            "basis": "units",
            "shareholders": [
                {"id": "A", "units": "60"},
                {"id": "B", "units": "30"},
                {"id": "C", "units": "10"},
            ],
            "new_shareholders": [{"id": "D", "units": "25"}],
            "rounding": {"percentage_quantum": "0.01", "mode": "ROUND_HALF_UP"},
        },
    )
    rows = {row["id"]: row for row in result["shareholders"]}
    assert {key: rows[key]["pre_percent"] for key in "ABC"} == {
        "A": "60.00",
        "B": "30.00",
        "C": "10.00",
    }
    assert {key: rows[key]["post_percent"] for key in "ABCD"} == {
        "A": "48.00",
        "B": "24.00",
        "C": "8.00",
        "D": "20.00",
    }
    assert [rows[key]["dilution_percentage_points"] for key in "ABC"] == [
        "12.00",
        "6.00",
        "2.00",
    ]
    assert [rows[key]["relative_dilution_percent"] for key in "ABC"] == [
        "20.00",
        "20.00",
        "20.00",
    ]
    assert rows["D"]["pre_percent"] is None
    assert result["totals"]["pre_units"] == "100"
    assert result["totals"]["post_units"] == "125"
    assert result["totals"]["displayed_post_percent_sum"] == "100.00"
    assert result["scope"]["legal_validity_and_shareholder_rights"] == "not_assessed"

    residual = _corporate_call(
        "equity_dilution",
        {
            "change_date": "2025-01-01",
            "basis": "units",
            "shareholders": [
                {"id": "A", "units": "1"},
                {"id": "B", "units": "1"},
                {"id": "C", "units": "1"},
            ],
            "new_shareholders": [],
            "rounding": {"percentage_quantum": "0.01", "mode": "ROUND_HALF_UP"},
        },
    )
    assert [row["post_percent"] for row in residual["shareholders"]] == [
        "33.33",
        "33.33",
        "33.33",
    ]
    assert residual["totals"]["displayed_post_percent_sum"] == "99.99"
    assert residual["totals"]["post_rounding_residual_percentage_points"] == "0.01"


def test_equity_accepts_and_applies_non_power_of_ten_step() -> None:
    result = _corporate_call(
        "equity_dilution",
        {
            "change_date": "2025-01-01",
            "basis": "units",
            "shareholders": [
                {"id": "A", "units": "1"},
                {"id": "B", "units": "1"},
                {"id": "C", "units": "1"},
            ],
            "new_shareholders": [],
            "rounding": {"percentage_quantum": "0.05", "mode": "ROUND_HALF_UP"},
        },
    )
    assert [row["post_percent"] for row in result["shareholders"]] == [
        "33.35",
        "33.35",
        "33.35",
    ]
    assert result["totals"]["displayed_post_percent_sum"] == "100.05"
    assert result["totals"]["post_rounding_residual_percentage_points"] == "-0.05"
    assert result["assumptions"]["rounding"]["percentage_quantum"] == "0.05"
    assert result["assumptions"]["rounding"]["method"] == (
        "round value / quantum to an integer, then multiply by quantum"
    )

    with pytest.raises(ValueError, match="positive Decimal"):
        _corporate_call(
            "equity_dilution",
            {
                "change_date": "2025-01-01",
                "basis": "units",
                "shareholders": [{"id": "A", "units": "1"}],
                "new_shareholders": [],
                "rounding": {"percentage_quantum": "0", "mode": "ROUND_HALF_UP"},
            },
        )


def test_corporate_equity_rejects_unknown_shape_and_duplicate_new_holder() -> None:
    facts = {
        "change_date": "2025-01-01",
        "basis": "units",
        "shareholders": [{"id": "A", "units": "1"}],
        "new_shareholders": [{"id": "A", "units": "1"}],
        "rounding": {"percentage_quantum": "0.01", "mode": "ROUND_HALF_UP"},
    }
    with pytest.raises(ValueError, match="already exist: A"):
        _corporate_call("equity_dilution", facts)

    future_change = copy.deepcopy(facts)
    future_change["change_date"] = "2026-12-09"
    with pytest.raises(ValueError, match="change_date must not be after as_of_date"):
        _corporate_call("equity_dilution", future_change)

    facts["shareholders"][0]["percentage"] = "100"
    with pytest.raises(ValueError, match="unknown keys: percentage"):
        _corporate_call("equity_dilution", facts)


def test_skill_docs_require_tools_and_preserve_legal_boundaries() -> None:
    personal_skill = (PERSONAL_ROOT / "skills" / "private-lending-analysis" / "SKILL.md").read_text(
        encoding="utf-8"
    )
    corporate_skill = (CORPORATE_ROOT / "skills" / "equity-dispute-playbook" / "SKILL.md").read_text(
        encoding="utf-8"
    )
    employment_skill = (
        EXPERTS / "labor-dispute-team" / "skills" / "employment-arbitration" / "SKILL.md"
    ).read_text(encoding="utf-8")

    assert "不得自行心算" in personal_skill
    assert "calculate_lending.py" in personal_skill
    assert "不得自行心算" in corporate_skill
    assert "calculate_corporate_facts.py" in corporate_skill
    assert "不得自行心算" in employment_skill
    assert "不判断时效中断、共同债务或条款效力" in personal_skill
    assert "不输出出资违约、催告完成、失权" in corporate_skill
    assert "不判断时效中断、共同债务、条款效力或请求权成立" in employment_skill
