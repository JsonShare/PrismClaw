#!/usr/bin/env python3
"""Preliminary normal-approximation sample sizes for two independent groups.

Standard library only. This is not a validated trial-design system and does
not cover paired, survival, cluster, non-inferiority or adjusted designs.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from statistics import NormalDist
from typing import Any


def _positive(name: str, value: float) -> float:
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be a finite number greater than 0")
    return value


def _probability(name: str, value: float, *, exclusive: bool = False) -> float:
    valid = 0 < value < 1 if exclusive else 0 < value < 1
    if not math.isfinite(value) or not valid:
        interval = "between 0 and 1 (exclusive)" if exclusive else "between 0 and 1"
        raise ValueError(f"{name} must be {interval}")
    return value


def _ceil_group(raw_n1: float, ratio: float, dropout: float) -> dict[str, int]:
    n1 = math.ceil(raw_n1)
    n2 = math.ceil(raw_n1 * ratio)
    retention = 1 - dropout
    return {
        "group1_evaluable": n1,
        "group2_evaluable": n2,
        "total_evaluable": n1 + n2,
        "group1_enroll": math.ceil(n1 / retention),
        "group2_enroll": math.ceil(n2 / retention),
        "total_enroll": math.ceil(n1 / retention) + math.ceil(n2 / retention),
    }


def calculate_continuous(args: argparse.Namespace) -> dict[str, Any]:
    delta = _positive("delta", args.delta)
    sd = _positive("sd", args.sd)
    ratio = _positive("allocation", args.allocation)
    alpha = _probability("alpha", args.alpha)
    power = _probability("power", args.power)
    dropout = args.dropout
    if not math.isfinite(dropout) or not 0 <= dropout < 1:
        raise ValueError("dropout must satisfy 0 <= dropout < 1")
    z_alpha = NormalDist().inv_cdf(1 - alpha / (2 if args.sides == 2 else 1))
    z_power = NormalDist().inv_cdf(power)
    raw_n1 = (z_alpha + z_power) ** 2 * sd**2 * (1 + 1 / ratio) / delta**2
    return {
        "type": "continuous_two_independent_groups_normal_approximation",
        "inputs": {
            "delta": delta,
            "common_sd": sd,
            "alpha": alpha,
            "sides": args.sides,
            "power": power,
            "allocation_n2_over_n1": ratio,
            "dropout": dropout,
        },
        "raw_n1": raw_n1,
        "sample_size": _ceil_group(raw_n1, ratio, dropout),
        "status": "calculated_preliminary_assumptions_unverified",
    }


def calculate_proportion(args: argparse.Namespace) -> dict[str, Any]:
    p1 = _probability("p1", args.p1, exclusive=True)
    p2 = _probability("p2", args.p2, exclusive=True)
    if p1 == p2:
        raise ValueError("p1 and p2 must differ; delta cannot be zero")
    ratio = _positive("allocation", args.allocation)
    alpha = _probability("alpha", args.alpha)
    power = _probability("power", args.power)
    dropout = args.dropout
    if not math.isfinite(dropout) or not 0 <= dropout < 1:
        raise ValueError("dropout must satisfy 0 <= dropout < 1")
    z_alpha = NormalDist().inv_cdf(1 - alpha / (2 if args.sides == 2 else 1))
    z_power = NormalDist().inv_cdf(power)
    pbar = (p1 + ratio * p2) / (1 + ratio)
    numerator = (
        z_alpha * math.sqrt((1 + 1 / ratio) * pbar * (1 - pbar))
        + z_power * math.sqrt(p1 * (1 - p1) + p2 * (1 - p2) / ratio)
    ) ** 2
    raw_n1 = numerator / (p2 - p1) ** 2
    return {
        "type": "two_proportions_normal_approximation",
        "inputs": {
            "p1": p1,
            "p2": p2,
            "alpha": alpha,
            "sides": args.sides,
            "power": power,
            "allocation_n2_over_n1": ratio,
            "dropout": dropout,
            "pooled_pbar": pbar,
        },
        "raw_n1": raw_n1,
        "sample_size": _ceil_group(raw_n1, ratio, dropout),
        "status": "calculated_preliminary_assumptions_unverified",
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="type", required=True)

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--alpha", type=float, default=0.05)
    common.add_argument("--power", type=float, default=0.80)
    common.add_argument("--sides", type=int, choices=(1, 2), default=2)
    common.add_argument("--allocation", type=float, default=1.0, help="n2/n1")
    common.add_argument("--dropout", type=float, default=0.0)
    common.add_argument("--format", choices=("json", "markdown"), default="json")

    continuous = sub.add_parser("continuous", parents=[common])
    continuous.add_argument("--delta", type=float, required=True, help="Absolute mean difference")
    continuous.add_argument("--sd", type=float, required=True, help="Common standard deviation")
    continuous.set_defaults(calculator=calculate_continuous)

    proportion = sub.add_parser("proportion", parents=[common])
    proportion.add_argument("--p1", type=float, required=True)
    proportion.add_argument("--p2", type=float, required=True)
    proportion.set_defaults(calculator=calculate_proportion)
    return parser


def render_markdown(result: dict[str, Any]) -> str:
    size = result["sample_size"]
    inputs = result["inputs"]
    lines = [
        "# 初步样本量计算",
        "",
        f"- 方法：`{result['type']}`",
        f"- alpha / 单双侧：{inputs['alpha']} / {inputs['sides']}",
        f"- 把握度：{inputs['power']}",
        f"- 分配比例 n2/n1：{inputs['allocation_n2_over_n1']}",
        f"- 失访率：{inputs['dropout']}",
        f"- 第 1 组可评估 / 入组：{size['group1_evaluable']} / {size['group1_enroll']}",
        f"- 第 2 组可评估 / 入组：{size['group2_evaluable']} / {size['group2_enroll']}",
        f"- 总可评估 / 总入组：{size['total_evaluable']} / {size['total_enroll']}",
        "- 状态：初步计算；参数来源和临床合理性未核验，需统计负责人复核。",
        "",
        "未覆盖配对、生存、聚类、非劣效、重复测量、多组或多重性调整。",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        result = args.calculator(args)
    except ValueError as exc:
        parser.error(str(exc))
    if args.format == "markdown":
        print(render_markdown(result))
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
