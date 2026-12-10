#!/usr/bin/env python3
"""Replayable Decimal arithmetic for explicitly supplied lending events.

This is a calculator, not a legal rules engine. It supports disbursements,
repayments and nominal annual-rate changes. Fees, penalty interest beyond a
supplied rate change, compound interest and capitalization of unpaid interest
are deliberately not inferred or supported.

No clock or implicit default valuation date is used. All calculation choices
must be present in the input JSON and are copied into ``assumptions``.
"""

from __future__ import annotations

import argparse
import json
from datetime import date as calendar_date
from datetime import datetime
from decimal import (
    Decimal,
    DecimalException,
    ROUND_DOWN,
    ROUND_HALF_EVEN,
    ROUND_HALF_UP,
    localcontext,
)
from pathlib import Path
from typing import Any

DECIMAL_PRECISION = 50
ROUNDING_MODES = {
    "ROUND_HALF_UP": ROUND_HALF_UP,
    "ROUND_HALF_EVEN": ROUND_HALF_EVEN,
    "ROUND_DOWN": ROUND_DOWN,
}
ALLOCATIONS = {"interest_first", "principal_first"}
TOP_LEVEL_KEYS = {
    "currency",
    "annual_rate",
    "day_count",
    "include_start",
    "include_end",
    "allocation",
    "rounding",
    "valuation_date",
    "events",
}
ROUNDING_KEYS = {"money_quantum", "mode", "interest_scope"}
COMMON_EVENT_KEYS = {"date", "type", "note", "source"}
CASH_EVENT_KEYS = COMMON_EVENT_KEYS | {"amount"}
RATE_EVENT_KEYS = COMMON_EVENT_KEYS | {"annual_rate"}
ZERO = Decimal("0")


def _require_object(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be an object")
    return value


def _check_keys(
    value: dict[str, Any], *, allowed: set[str], required: set[str], label: str
) -> None:
    missing = sorted(required - value.keys())
    unknown = sorted(value.keys() - allowed)
    if missing:
        raise ValueError(f"{label} missing required keys: {', '.join(missing)}")
    if unknown:
        raise ValueError(f"{label} has unknown keys: {', '.join(unknown)}")


def _parse_date(value: Any, label: str) -> calendar_date:
    if isinstance(value, datetime):
        raise ValueError(f"{label} must be an ISO date (YYYY-MM-DD), not datetime")
    if isinstance(value, calendar_date):
        return value
    if (
        not isinstance(value, str)
        or len(value) != 10
        or value[4] != "-"
        or value[7] != "-"
    ):
        raise ValueError(f"{label} must be an ISO date string (YYYY-MM-DD)")
    try:
        return calendar_date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"{label} must be a valid ISO date: {value}") from exc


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


def _non_negative(value: Any, label: str) -> Decimal:
    result = _decimal(value, label)
    if result < 0:
        raise ValueError(f"{label} must be non-negative")
    return result


def _boolean(value: Any, label: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{label} must be true or false")
    return value


def _parse_rounding(value: Any) -> tuple[Decimal, str, str]:
    raw = _require_object(value, "rounding")
    _check_keys(
        raw,
        allowed=ROUNDING_KEYS,
        required=ROUNDING_KEYS,
        label="rounding",
    )
    quantum = _decimal(raw["money_quantum"], "rounding.money_quantum")
    if quantum <= 0:
        raise ValueError("rounding.money_quantum must be a positive Decimal")
    mode = raw["mode"]
    if not isinstance(mode, str) or mode not in ROUNDING_MODES:
        raise ValueError(
            "rounding.mode must be one of: " + ", ".join(sorted(ROUNDING_MODES))
        )
    scope = raw["interest_scope"]
    if scope != "per_segment":
        raise ValueError("rounding.interest_scope must be 'per_segment'")
    return quantum, mode, scope


def _round_to_step(value: Decimal, quantum: Decimal, mode: str) -> Decimal:
    units = (value / quantum).to_integral_value(rounding=ROUNDING_MODES[mode])
    return units * quantum


def _money(value: Decimal, quantum: Decimal, label: str) -> Decimal:
    try:
        rounded = _round_to_step(value, quantum, "ROUND_DOWN")
    except DecimalException as exc:
        raise ValueError(f"{label} cannot be represented by money_quantum") from exc
    if value != rounded:
        raise ValueError(
            f"{label}={value} is not an integer multiple of money_quantum={quantum}; "
            "refusing to silently round a cash amount"
        )
    return rounded


def _money_text(value: Decimal, quantum: Decimal) -> str:
    try:
        return format(value.quantize(quantum), "f")
    except DecimalException as exc:
        raise ValueError("monetary result exceeds supported decimal precision") from exc


def _event_days(
    start: calendar_date | None,
    end: calendar_date,
    *,
    include_start: bool,
    include_end: bool,
) -> int:
    """Count calendar dates in an interval, with same-day empty intervals.

    For a positive date difference, interior dates count as ``delta - 1`` and
    each included endpoint adds one. Events on the same date always accrue zero
    days; this prevents multiple same-day cash events from creating repeated
    interest. The caller suppresses a repeated start after an included prior
    positive-interval end. A standalone single-date calendar count belongs to
    the corporate ``date_interval`` operation.
    """

    if start is None:
        return 0
    delta = (end - start).days
    if delta < 0:
        raise ValueError("events must be sorted and not precede the previous event")
    if delta == 0:
        # Multiple cash events on one date must not create repeated one-day
        # interest periods. A standalone single-date count belongs to the
        # corporate date_interval operation, not an accrual between events.
        return 0
    return delta - 1 + int(include_start) + int(include_end)


def _reject_duplicate_json_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _normalize_events(
    raw_events: Any,
    *,
    valuation_date: calendar_date,
    quantum: Decimal,
) -> list[dict[str, Any]]:
    if not isinstance(raw_events, list) or not raw_events:
        raise ValueError("events must be a non-empty list")

    normalized: list[dict[str, Any]] = []
    for input_index, item in enumerate(raw_events):
        label = f"events[{input_index}]"
        event = _require_object(item, label)
        event_type = event.get("type")
        if not isinstance(event_type, str):
            raise ValueError(f"{label}.type must be a string")
        if event_type == "rate_change":
            allowed = RATE_EVENT_KEYS
            required = COMMON_EVENT_KEYS - {"note", "source"} | {"type", "annual_rate"}
        elif event_type in {"disbursement", "repayment"}:
            allowed = CASH_EVENT_KEYS
            required = COMMON_EVENT_KEYS - {"note", "source"} | {"type", "amount"}
        else:
            raise ValueError(f"{label}.type must be disbursement, repayment or rate_change")
        _check_keys(event, allowed=allowed, required=required, label=label)

        event_date = _parse_date(event["date"], f"{label}.date")
        if event_date > valuation_date:
            raise ValueError(f"{label}.date is after valuation_date: {event_date}")

        note = event.get("note")
        source = event.get("source")
        if note is not None and not isinstance(note, str):
            raise ValueError(f"{label}.note must be a string when supplied")
        if source is not None and not isinstance(source, str):
            raise ValueError(f"{label}.source must be a string when supplied")

        amount: Decimal | None = None
        new_rate: Decimal | None = None
        if event_type == "rate_change":
            new_rate = _non_negative(event["annual_rate"], f"{label}.annual_rate")
        else:
            amount = _non_negative(event["amount"], f"{label}.amount")
            amount = _money(amount, quantum, f"{label}.amount")

        normalized.append(
            {
                "input_index": input_index,
                "date": event_date,
                "type": event_type,
                "amount": amount,
                "annual_rate": new_rate,
                "note": note,
                "source": source,
            }
        )

    normalized.sort(key=lambda event: (event["date"], event["input_index"]))
    if normalized[0]["type"] != "disbursement":
        raise ValueError("the first event by date and input order must be a disbursement")
    return normalized


def _allocate(
    amount: Decimal,
    principal: Decimal,
    unpaid_interest: Decimal,
    allocation: str,
) -> tuple[Decimal, Decimal, Decimal, Decimal, Decimal]:
    remaining = amount
    paid_interest = ZERO
    paid_principal = ZERO

    def pay_interest() -> None:
        nonlocal remaining, paid_interest, unpaid_interest
        paid = min(remaining, unpaid_interest)
        paid_interest += paid
        unpaid_interest -= paid
        remaining -= paid

    def pay_principal() -> None:
        nonlocal remaining, paid_principal, principal
        paid = min(remaining, principal)
        paid_principal += paid
        principal -= paid
        remaining -= paid

    if allocation == "interest_first":
        pay_interest()
        pay_principal()
    else:
        pay_principal()
        pay_interest()

    return paid_interest, paid_principal, remaining, principal, unpaid_interest


def calculate(
    events: list[dict[str, Any]],
    *,
    annual_rate: str | int | Decimal,
    valuation_date: str | calendar_date,
    day_count: int,
    include_start: bool,
    include_end: bool,
    allocation: str,
    rounding: dict[str, Any],
    currency: str,
) -> dict[str, Any]:
    """Calculate a stable event schedule.

    All keyword parameters are mandatory. ``rounding`` contains
    ``money_quantum``, ``mode`` and ``interest_scope='per_segment'``.
    """

    if not isinstance(currency, str) or not currency.strip():
        raise ValueError("currency must be a non-empty string")
    if isinstance(day_count, bool) or not isinstance(day_count, int) or day_count <= 0:
        raise ValueError("day_count must be a positive integer")
    include_start = _boolean(include_start, "include_start")
    include_end = _boolean(include_end, "include_end")
    if not isinstance(allocation, str) or allocation not in ALLOCATIONS:
        raise ValueError("allocation must be interest_first or principal_first")
    initial_rate = _non_negative(annual_rate, "annual_rate")
    valuation = _parse_date(valuation_date, "valuation_date")
    quantum, rounding_mode, interest_scope = _parse_rounding(rounding)

    with localcontext() as context:
        context.prec = DECIMAL_PRECISION
        normalized = _normalize_events(events, valuation_date=valuation, quantum=quantum)

        principal = ZERO
        unpaid_interest = ZERO
        rate = initial_rate
        previous_date: calendar_date | None = None
        end_consumed = False
        total_disbursed = ZERO
        total_repaid = ZERO
        total_interest_accrued = ZERO
        total_interest_paid = ZERO
        total_principal_paid = ZERO
        total_excess = ZERO
        segments: list[dict[str, Any]] = []

        def effective_start_included() -> bool:
            # The first positive interval may include the initial date. An
            # included positive-interval end owns the shared event date; if it
            # was excluded as an end, include_start can assign it next time.
            return include_start and not end_consumed

        def accrue(end: calendar_date) -> tuple[int, Decimal, Decimal, Decimal]:
            nonlocal unpaid_interest, total_interest_accrued
            start_included = effective_start_included()
            days = _event_days(
                previous_date,
                end,
                include_start=start_included,
                include_end=include_end,
            )
            opening = principal
            raw_interest = opening * rate * days / Decimal(day_count)
            try:
                period_interest = _round_to_step(raw_interest, quantum, rounding_mode)
            except DecimalException as exc:
                raise ValueError("interest result cannot be rounded by money_quantum") from exc
            unpaid_interest += period_interest
            total_interest_accrued += period_interest
            return days, opening, period_interest, start_included

        def append_segment(
            *,
            sequence: int,
            event_index: int | None,
            event_date: calendar_date,
            event_type: str,
            event_amount: Decimal | None,
            days: int,
            start_included: bool | None,
            opening: Decimal,
            period_interest: Decimal,
            accrued_before_event: Decimal,
            paid_interest: Decimal,
            paid_principal: Decimal,
            excess: Decimal,
            new_rate: Decimal | None,
            note: str | None,
            source: str | None,
        ) -> None:
            segments.append(
                {
                    "sequence": sequence,
                    "event_index": event_index,
                    "event_date": event_date.isoformat(),
                    "event_type": event_type,
                    "event_amount": (
                        None if event_amount is None else _money_text(event_amount, quantum)
                    ),
                    "period_start": previous_date.isoformat() if previous_date else None,
                    "period_end": event_date.isoformat() if previous_date else None,
                    "days": days,
                    "start_included": start_included,
                    "end_included": include_end if previous_date else None,
                    "opening_principal": _money_text(opening, quantum),
                    "annual_rate": format(rate, "f"),
                    "interest_for_period": _money_text(period_interest, quantum),
                    "accrued_interest_before_event": _money_text(accrued_before_event, quantum),
                    "paid_interest": _money_text(paid_interest, quantum),
                    "paid_principal": _money_text(paid_principal, quantum),
                    "unapplied_or_excess": _money_text(excess, quantum),
                    "closing_principal": _money_text(principal, quantum),
                    "closing_unpaid_interest": _money_text(unpaid_interest, quantum),
                    "new_annual_rate": None if new_rate is None else format(new_rate, "f"),
                    "note": note,
                    "source": source,
                }
            )

        for event in normalized:
            current_date: calendar_date = event["date"]
            days, opening, period_interest, start_included = accrue(current_date)
            accrued_before_event = unpaid_interest
            paid_interest = ZERO
            paid_principal = ZERO
            excess = ZERO
            new_rate: Decimal | None = None
            event_type = event["type"]
            amount = event["amount"]

            if event_type == "disbursement":
                principal += amount
                total_disbursed += amount
            elif event_type == "repayment":
                total_repaid += amount
                paid_interest, paid_principal, excess, principal, unpaid_interest = _allocate(
                    amount, principal, unpaid_interest, allocation
                )
                total_interest_paid += paid_interest
                total_principal_paid += paid_principal
                total_excess += excess
            else:
                new_rate = event["annual_rate"]

            append_segment(
                sequence=len(segments),
                event_index=event["input_index"],
                event_date=current_date,
                event_type=event_type,
                event_amount=amount,
                days=days,
                start_included=start_included if previous_date else None,
                opening=opening,
                period_interest=period_interest,
                accrued_before_event=accrued_before_event,
                paid_interest=paid_interest,
                paid_principal=paid_principal,
                excess=excess,
                new_rate=new_rate,
                note=event["note"],
                source=event["source"],
            )
            if new_rate is not None:
                rate = new_rate
            if previous_date is not None and current_date > previous_date:
                end_consumed = include_end
            previous_date = current_date

        days, opening, period_interest, start_included = accrue(valuation)
        append_segment(
            sequence=len(segments),
            event_index=None,
            event_date=valuation,
            event_type="valuation_accrual",
            event_amount=ZERO,
            days=days,
            start_included=start_included,
            opening=opening,
            period_interest=period_interest,
            accrued_before_event=unpaid_interest,
            paid_interest=ZERO,
            paid_principal=ZERO,
            excess=ZERO,
            new_rate=None,
            note=None,
            source=None,
        )

        return {
            "ok": True,
            "currency": currency,
            "valuation_date": valuation.isoformat(),
            "assumptions": {
                "initial_annual_rate": format(initial_rate, "f"),
                "rate_basis": "nominal annual rate on opening principal; no interest capitalization",
                "rate_change_rule": "initial rate continues until an explicit rate_change event; no automatic default or overdue rate is inferred",
                "day_count": day_count,
                "day_count_convention": f"actual/{day_count}",
                "include_start": include_start,
                "include_end": include_end,
                "intermediate_boundary_rule": (
                    "the first interval uses include_start; after an included prior end "
                    "the shared event date is not counted again; after an excluded prior "
                    "end, include_start assigns that date to the following interval"
                ),
                "allocation": allocation,
                "allocation_order": (
                    "accrued unpaid interest then principal"
                    if allocation == "interest_first"
                    else "principal then accrued unpaid interest"
                ),
                "rounding": {
                    "money_quantum": format(quantum, "f"),
                    "mode": rounding_mode,
                    "interest_scope": interest_scope,
                    "method": "round(raw_interest / money_quantum) * money_quantum per segment",
                    "cash_amounts": "must be an integer multiple of money_quantum; never silently rounded",
                },
                "decimal_precision": DECIMAL_PRECISION,
                "same_day_event_order": "stable input order after sorting by date",
                "fees": "not_supported",
                "excess_repayment": "unapplied and not carried into later advances",
            },
            "totals": {
                "total_disbursed": _money_text(total_disbursed, quantum),
                "total_repaid": _money_text(total_repaid, quantum),
                "total_interest_accrued": _money_text(total_interest_accrued, quantum),
                "total_interest_paid": _money_text(total_interest_paid, quantum),
                "total_principal_paid": _money_text(total_principal_paid, quantum),
                "total_excess_repayments": _money_text(total_excess, quantum),
                "closing_principal": _money_text(principal, quantum),
                "closing_unpaid_interest": _money_text(unpaid_interest, quantum),
                "closing_principal_plus_unpaid_interest": _money_text(
                    principal + unpaid_interest, quantum
                ),
            },
            "segments": segments,
            "scope": {
                "arithmetic_only": True,
                "not_decided": [
                    "limitation_or_tolling",
                    "joint_debt",
                    "contract_or_term_validity",
                    "interest_rate_cap",
                    "repayment_allocation_legal_effect",
                    "recovery_or_judgment_amount",
                ],
            },
        }


def calculate_from_dict(raw: dict[str, Any]) -> dict[str, Any]:
    config = _require_object(raw, "input")
    _check_keys(
        config,
        allowed=TOP_LEVEL_KEYS,
        required=TOP_LEVEL_KEYS,
        label="input",
    )
    return calculate(
        config["events"],
        annual_rate=config["annual_rate"],
        valuation_date=config["valuation_date"],
        day_count=config["day_count"],
        include_start=config["include_start"],
        include_end=config["include_end"],
        allocation=config["allocation"],
        rounding=config["rounding"],
        currency=config["currency"],
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True, help="complete JSON calculation input")
    args = parser.parse_args(argv)
    try:
        raw = json.loads(
            args.input.read_text(encoding="utf-8"),
            parse_float=Decimal,
            object_pairs_hook=_reject_duplicate_json_keys,
        )
        result = calculate_from_dict(raw)
    except (OSError, ValueError, TypeError, DecimalException) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
