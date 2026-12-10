#!/usr/bin/env python3
"""Corporate calendar and ownership arithmetic without legal conclusions.

Operations:
- ``date_interval``: count calendar dates with explicit endpoint treatment;
- ``contribution_calendar``: compare material, due, fact-cutoff and as-of dates
  while preserving the explicitly reported contribution status;
- ``equity_dilution``: calculate pre/post percentages from one common unit
  basis and newly issued units.

The process clock is never read. ``as_of_date`` is supplied by the caller and
does not prove facts after ``facts_through``. This script does not determine
overdue contribution, breach, notice/cure, forfeiture, loss of rights, the
validity of corporate acts, or the legal effect of an equity transfer.
"""

from __future__ import annotations

import argparse
import json
from datetime import date as calendar_date
from datetime import datetime
from decimal import Decimal, DecimalException, ROUND_HALF_EVEN, ROUND_HALF_UP, localcontext
from pathlib import Path
from typing import Any

PRECISION = 50
ROUNDING_MODES = {"ROUND_HALF_UP": ROUND_HALF_UP, "ROUND_HALF_EVEN": ROUND_HALF_EVEN}
TOP_LEVEL_KEYS = {"operation", "as_of_date", "facts"}
DATE_KEYS = {"start_date", "end_date", "include_start", "include_end"}
CONTRIBUTION_KEYS = {"material_date", "due_date", "facts_through", "paid_status"}
EQUITY_KEYS = {"change_date", "basis", "shareholders", "new_shareholders", "rounding"}
ROUNDING_KEYS = {"percentage_quantum", "mode"}
HOLDER_KEYS = {"id", "units"}
PAID_STATUSES = {"unknown", "unpaid", "partially_paid", "paid"}
ZERO = Decimal("0")
HUNDRED = Decimal("100")


def _object(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be an object")
    return value


def _keys(
    value: dict[str, Any],
    *,
    allowed: set[str],
    label: str,
    required: set[str] | None = None,
) -> None:
    unknown = sorted(value.keys() - allowed)
    missing = sorted((allowed if required is None else required) - value.keys())
    if missing:
        raise ValueError(f"{label} missing required keys: {', '.join(missing)}")
    if unknown:
        raise ValueError(f"{label} has unknown keys: {', '.join(unknown)}")


def _date(value: Any, label: str) -> calendar_date:
    if isinstance(value, datetime):
        raise ValueError(f"{label} must be YYYY-MM-DD, not datetime")
    if isinstance(value, calendar_date):
        return value
    if not isinstance(value, str) or len(value) != 10 or value[4] != "-" or value[7] != "-":
        raise ValueError(f"{label} must be an ISO date string (YYYY-MM-DD)")
    try:
        return calendar_date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"{label} is not a valid ISO date: {value}") from exc


def _boolean(value: Any, label: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{label} must be true or false")
    return value


def _decimal(value: Any, label: str) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (str, int, Decimal)):
        raise ValueError(f"{label} must be a decimal string, integer or Decimal")
    try:
        result = Decimal(str(value))
    except DecimalException as exc:
        raise ValueError(f"{label} is not a valid decimal: {value}") from exc
    if not result.is_finite():
        raise ValueError(f"{label} must be finite")
    return result


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _iso(value: calendar_date) -> str:
    return value.isoformat()


def date_interval(as_of_date: calendar_date, facts: dict[str, Any]) -> dict[str, Any]:
    _keys(facts, allowed=DATE_KEYS, label="facts")
    start = _date(facts["start_date"], "facts.start_date")
    end = _date(facts["end_date"], "facts.end_date")
    include_start = _boolean(facts["include_start"], "facts.include_start")
    include_end = _boolean(facts["include_end"], "facts.include_end")
    if end < start:
        raise ValueError("facts.end_date must not precede start_date")

    delta = (end - start).days
    if delta == 0:
        days = int(include_start and include_end)
    else:
        days = delta - 1 + int(include_start) + int(include_end)
    return {
        "operation": "date_interval",
        "as_of_date": _iso(as_of_date),
        "start_date": _iso(start),
        "end_date": _iso(end),
        "days": days,
        "calendar_elapsed_days": delta,
        "assumptions": {
            "calendar": "actual calendar days; no business-day or holiday adjustment",
            "include_start": include_start,
            "include_end": include_end,
            "same_day_rule": "closed [same date, same date] counts 1; other endpoint combinations count 0",
            "as_of_role": "explicit caller-supplied report date only; it does not replace either endpoint or restrict projected future endpoints",
        },
        "scope": {"arithmetic_only": True, "legal_deadline_or_limitation": "not_assessed"},
    }


def contribution_calendar(as_of_date: calendar_date, facts: dict[str, Any]) -> dict[str, Any]:
    _keys(
        facts,
        allowed=CONTRIBUTION_KEYS,
        required={"material_date", "due_date"},
        label="facts",
    )
    material = _date(facts["material_date"], "facts.material_date")
    due = _date(facts["due_date"], "facts.due_date")
    raw_facts_through = facts.get("facts_through")
    facts_through = (
        _date(raw_facts_through, "facts.facts_through")
        if raw_facts_through is not None
        else None
    )
    status = facts.get("paid_status", "unknown")
    if not isinstance(status, str) or status not in PAID_STATUSES:
        raise ValueError(
            "facts.paid_status must be unknown, unpaid, partially_paid or paid"
        )
    if facts_through is not None and facts_through > as_of_date:
        raise ValueError("facts.facts_through must not be after as_of_date")

    def relation(value: calendar_date, reference: calendar_date, label: str) -> str:
        if value < reference:
            return f"before_{label}"
        if value == reference:
            return f"on_{label}"
        return f"after_{label}"

    as_of_due_relation = relation(as_of_date, due, "due_date")
    as_of_material_relation = relation(as_of_date, material, "material_date")
    material_due_relation = relation(material, due, "due_date")
    return {
        "operation": "contribution_calendar",
        "as_of_date": _iso(as_of_date),
        "material_date": _iso(material),
        "due_date": _iso(due),
        "facts_through": None if facts_through is None else _iso(facts_through),
        "calendar": {
            "elapsed_days_material_to_as_of": (as_of_date - material).days,
            "signed_days_due_to_as_of": (as_of_date - due).days,
            "as_of_relation_to_due": as_of_due_relation,
            "as_of_relation_to_material": as_of_material_relation,
            "material_relation_to_due": material_due_relation,
            "elapsed_days_facts_through_to_as_of": (
                None if facts_through is None else (as_of_date - facts_through).days
            ),
        },
        "reported_contribution": {
            "paid_status_at_facts_through": status if facts_through is not None else "unknown",
            "current_status_at_as_of": (
                "reported_as_of"
                if facts_through == as_of_date and status != "unknown"
                else "not_established"
            ),
        },
        "assumptions": {
            "clock": "never uses the process date; material_date and as_of_date remain distinct",
            "signed_day_convention": "material_to_as_of and due_to_as_of are as_of minus the reference; negative means as_of precedes it, same date = 0",
            "missing_payment_facts": "use paid_status='unknown'; do not infer non-payment from silence",
            "facts_cutoff": (
                "a status at facts_through is not extended to a later as_of_date; "
                "if facts_through is omitted, paid_status is unknown and no current "
                "payment status is established"
            ),
        },
        "scope": {
            "calendar_and_reported_facts_only": True,
            "breach_notice_cure_forfeiture_and_loss_of_rights": "not_assessed",
            "legal_validity": "not_assessed",
        },
    }


def _holders(value: Any, label: str) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        raise ValueError(f"{label} must be a list")
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, raw in enumerate(value):
        item_label = f"{label}[{index}]"
        item = _object(raw, item_label)
        _keys(item, allowed=HOLDER_KEYS, label=item_label)
        holder_id = item["id"]
        if not isinstance(holder_id, str) or not holder_id.strip():
            raise ValueError(f"{item_label}.id must be a non-empty string")
        if holder_id in seen:
            raise ValueError(f"duplicate holder id: {holder_id}")
        seen.add(holder_id)
        units = _decimal(item["units"], f"{item_label}.units")
        if units < 0:
            raise ValueError(f"{item_label}.units must be non-negative")
        result.append({"id": holder_id, "units": units})
    return result


def equity_dilution(as_of_date: calendar_date, facts: dict[str, Any]) -> dict[str, Any]:
    _keys(facts, allowed=EQUITY_KEYS, label="facts")
    change_date = _date(facts["change_date"], "facts.change_date")
    if change_date > as_of_date:
        raise ValueError("facts.change_date must not be after as_of_date")
    if facts["basis"] != "units":
        raise ValueError("facts.basis must be 'units'")
    raw_rounding = _object(facts["rounding"], "facts.rounding")
    _keys(raw_rounding, allowed=ROUNDING_KEYS, label="facts.rounding")
    quantum = _decimal(
        raw_rounding["percentage_quantum"], "facts.rounding.percentage_quantum"
    )
    if quantum <= 0 or quantum > 100:
        raise ValueError("percentage_quantum must be a positive Decimal no greater than 100")
    mode = raw_rounding["mode"]
    if not isinstance(mode, str) or mode not in ROUNDING_MODES:
        raise ValueError("rounding.mode must be ROUND_HALF_UP or ROUND_HALF_EVEN")

    existing = _holders(facts["shareholders"], "facts.shareholders")
    incoming = _holders(facts["new_shareholders"], "facts.new_shareholders")
    existing_ids = {holder["id"] for holder in existing}
    incoming_ids = {holder["id"] for holder in incoming}
    collision = sorted(existing_ids & incoming_ids)
    if collision:
        raise ValueError("new shareholder ids already exist: " + ", ".join(collision))
    if not existing:
        raise ValueError("facts.shareholders must not be empty")
    pre_total = sum((holder["units"] for holder in existing), ZERO)
    new_total = sum((holder["units"] for holder in incoming), ZERO)
    if pre_total <= 0:
        raise ValueError("existing total units must be positive")
    if any(holder["units"] <= 0 for holder in incoming):
        raise ValueError("each new shareholder units must be positive")
    post_total = pre_total + new_total
    rounding = ROUNDING_MODES[mode]

    def percent(numerator: Decimal, denominator: Decimal) -> Decimal:
        return numerator * HUNDRED / denominator

    def rounded(value: Decimal) -> Decimal:
        try:
            # Decimal.quantize(0.05) only fixes the exponent; it does not round
            # to a multiple of five hundredths. Round scaled integer units.
            units = (value / quantum).to_integral_value(rounding=rounding)
            stepped = units * quantum
            if not stepped.is_finite():
                raise ValueError("non-finite rounded percentage")
            # Restoring the quantum exponent is formatting only: ``stepped``
            # is already an integer multiple of non-decimal steps such as 0.05.
            return stepped.quantize(quantum, rounding=rounding)
        except DecimalException as exc:
            raise ValueError("percentage cannot be represented by percentage_quantum") from exc

    def text(value: Decimal) -> str:
        return format(value, "f")

    rows: list[dict[str, Any]] = []
    displayed_pre_total = ZERO
    displayed_post_total = ZERO
    for holder in existing + incoming:
        is_new = holder["id"] in incoming_ids
        units = holder["units"]
        pre_units = ZERO if is_new else units
        pre_raw = percent(pre_units, pre_total) if not is_new else None
        post_raw = percent(units, post_total)
        pre_display = None if pre_raw is None else rounded(pre_raw)
        post_display = rounded(post_raw)
        if pre_display is not None:
            displayed_pre_total += pre_display
        displayed_post_total += post_display
        rows.append(
            {
                "id": holder["id"],
                "pre_units": text(pre_units),
                "new_units": text(units if is_new else ZERO),
                "post_units": text(units),
                "pre_percent": None if pre_display is None else text(pre_display),
                "post_percent": text(post_display),
                "dilution_percentage_points": (
                    None
                    if pre_raw is None
                    else text(rounded(pre_raw - post_raw))
                ),
                "relative_dilution_percent": (
                    None
                    if pre_raw is None or pre_raw == 0
                    else text(rounded((pre_raw - post_raw) / pre_raw * HUNDRED))
                ),
            }
        )

    return {
        "operation": "equity_dilution",
        "as_of_date": _iso(as_of_date),
        "change_date": _iso(change_date),
        "totals": {
            "basis": "units",
            "pre_units": text(pre_total),
            "new_units": text(new_total),
            "post_units": text(post_total),
            "displayed_pre_percent_sum": text(displayed_pre_total),
            "displayed_post_percent_sum": text(displayed_post_total),
            "pre_rounding_residual_percentage_points": text(HUNDRED - displayed_pre_total),
            "post_rounding_residual_percentage_points": text(HUNDRED - displayed_post_total),
        },
        "shareholders": rows,
        "assumptions": {
            "formula_pre_percent": "holder pre_units / pre_total_units * 100",
            "formula_post_percent": "(pre_units + new_units) / post_total_units * 100",
            "dilution_percentage_points": "unrounded pre_percent minus unrounded post_percent, then rounded",
            "relative_dilution_percent": "(pre_percent - post_percent) / pre_percent * 100, then rounded",
            "change_date": "caller-supplied arithmetic event date only; not proof of corporate approval, agreement effectiveness or registration",
            "new_issuance": "new_shareholders are newly issued units; no transfer, option, convertible or buyback is inferred",
            "rounding": {
                "percentage_quantum": text(quantum),
                "mode": mode,
                "method": "round value / quantum to an integer, then multiply by quantum",
            },
            "displayed_total_residual": "rounding only; no largest-holder or last-row adjustment",
        },
        "scope": {
            "arithmetic_only": True,
            "legal_validity_and_shareholder_rights": "not_assessed",
        },
    }


def calculate_from_dict(raw: dict[str, Any]) -> dict[str, Any]:
    with localcontext() as context:
        context.prec = PRECISION
        config = _object(raw, "input")
        _keys(config, allowed=TOP_LEVEL_KEYS, label="input")
        as_of = _date(config["as_of_date"], "as_of_date")
        facts = _object(config["facts"], "facts")
        operation = config["operation"]
        if operation == "date_interval":
            return date_interval(as_of, facts)
        if operation == "contribution_calendar":
            return contribution_calendar(as_of, facts)
        if operation == "equity_dilution":
            return equity_dilution(as_of, facts)
        raise ValueError(
            "operation must be date_interval, contribution_calendar or equity_dilution"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True, help="complete JSON calculation input")
    args = parser.parse_args(argv)
    try:
        raw = json.loads(
            args.input.read_text(encoding="utf-8"),
            parse_float=Decimal,
            object_pairs_hook=_reject_duplicate_keys,
        )
        result = calculate_from_dict(raw)
    except (OSError, ValueError, TypeError, DecimalException) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
