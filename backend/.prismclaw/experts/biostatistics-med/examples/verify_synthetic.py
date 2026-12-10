#!/usr/bin/env python3
"""Run only the package's synthetic CLI examples and check numerical contracts.

No patient data, network access or dependency installation is used. Third-party
analysis packages must already be available in the executing Python environment.
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile

import numpy as np
import pandas as pd
import statsmodels.formula.api as smf
from scipy import stats

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = ROOT / "examples"


def run(script: Path, *args: str) -> None:
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    completed = subprocess.run(
        [sys.executable, "-B", str(script), *args],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    if completed.returncode:
        raise AssertionError(
            f"{script.name} failed ({completed.returncode})\n"
            f"STDOUT:\n{completed.stdout}\nSTDERR:\n{completed.stderr}"
        )


def close(actual: float, expected: float, label: str, rtol: float = 1e-6) -> None:
    # sino-differential rounds display JSON numbers to four decimals.
    tolerance = 6e-5 if label == "t statistic" else None
    if not math.isclose(
        actual,
        expected,
        rel_tol=rtol,
        abs_tol=tolerance if tolerance is not None else 1e-7,
    ):
        raise AssertionError(f"{label}: {actual!r} != independent value {expected!r}")


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="medical-stats-verify-") as temporary:
        out = Path(temporary)
        differential = out / "differential.json"
        run(
            ROOT / "skills/sino-differential/scripts/main.py",
            "--session_id", "synthetic",
            "--data_path", str(EXAMPLES / "differential_synthetic.csv"),
            "--groupby_vars", '["group"]',
            "--compare_vars", '["value"]',
            "--test_type", "auto",
            "--output_path", str(differential),
        )
        diff = json.loads(differential.read_text())["results"][0]
        frame = pd.read_csv(EXAMPLES / "differential_synthetic.csv")
        a = frame.loc[frame.group == "A", "value"].to_numpy()
        b = frame.loc[frame.group == "B", "value"].to_numpy()
        expected = stats.ttest_ind(a, b, equal_var=True)
        close(diff["statistics"]["statistic"], expected.statistic, "t statistic")
        close(diff["means"]["A"], a.mean(), "A mean")
        close(diff["means"]["B"], b.mean(), "B mean")
        close(diff["mean_difference"]["value"], a.mean() - b.mean(), "mean difference")
        assert diff["n"] == {"A": len(a), "B": len(b)}
        assert diff["excluded_missing"] == 0

        missing_csv = out / "missing.csv"
        frame.loc[len(frame)] = {"group": "A", "value": np.nan, "response": 0}
        frame.to_csv(missing_csv, index=False)
        missing_json = out / "missing.json"
        run(
            ROOT / "skills/sino-differential/scripts/main.py",
            "--session_id", "synthetic", "--data_path", str(missing_csv),
            "--groupby_vars", '["group"]', "--compare_vars", '["value"]',
            "--output_path", str(missing_json),
        )
        missing_result = json.loads(missing_json.read_text())["results"][0]
        assert missing_result["excluded_missing"] == 1
        assert missing_result["n"] == {"A": len(a), "B": len(b)}

        for method, filename, formula in (
            (
                "linear",
                "regression_linear_synthetic.csv",
                "outcome ~ age + treatment",
            ),
            (
                "logistic",
                "regression_logistic_synthetic.csv",
                "outcome ~ age + treatment",
            ),
        ):
            output = out / f"{method}.json"
            run(
                ROOT / "skills/sino-regression/scripts/main.py",
                "--session_id", "synthetic",
                "--data_path", str(EXAMPLES / filename),
                "--method", method,
                "--outcome_var", "outcome",
                "--predictor_vars", "age,treatment",
                "--selection_method", "enter",
                "--output_path", str(output),
            )
            result = json.loads(output.read_text())
            data = pd.read_csv(EXAMPLES / filename)
            model = (
                smf.ols(formula, data).fit()
                if method == "linear"
                else smf.logit(formula, data).fit(disp=0)
            )
            coefficients = {item["variable"]: item["beta"] for item in result["predictors"]}
            assert set(coefficients) == {"age", "treatment"}
            for variable in coefficients:
                close(
                    coefficients[variable],
                    float(model.params[variable]),
                    f"{method} {variable} coefficient",
                )
            assert result["n"] == len(data)
            assert result["excluded_missing"] == 0

        power = out / "power.md"
        run(
            ROOT / "skills/sino-power/scripts/main.py",
            "--session_id", "synthetic", "--test_method", "two_sample_ttest",
            "--effect_size", "0.5", "--alpha", "0.05", "--power", "0.8",
            "--group_ratio", "1:1", "--loss_to_followup", "0.15",
            "--output_path", str(power),
        )
        expected_per_arm = math.ceil(
            2 * (stats.norm.ppf(0.975) + stats.norm.ppf(0.8)) ** 2 / 0.5**2
        )
        expected_adjusted = math.ceil(expected_per_arm / 0.85)
        text = power.read_text()
        assert f"| 每组最小样本量 | {expected_per_arm} : {expected_per_arm} |" in text
        assert f"| 每组样本量(含15%失访) | {expected_adjusted} : {expected_adjusted} |" in text
        assert f"| 总样本量(含失访) | {2 * expected_adjusted} |" in text

        run(
            ROOT / "skills/biomedical-statistics/scripts/analyze.py",
            "--csv", str(EXAMPLES / "biomedical_synthetic.csv"),
            "--plan", str(EXAMPLES / "biomedical_plan.json"),
            "--out-root", str(out / "biomedical"),
        )
        result_path = next((out / "biomedical").rglob("result.json"))
        biomedical = json.loads(result_path.read_text())
        comparison = biomedical["comparisons"][0]
        close(comparison["statistic"], -3 / math.sqrt(2.5), "biomedical Welch statistic")
        close(comparison["df"], 5.882352941176471, "biomedical Welch df")

    print("PASS: differential (including missing exclusion), enter linear/logistic, power, biomedical core")


if __name__ == "__main__":
    main()
