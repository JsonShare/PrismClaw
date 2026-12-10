"""Regression for the bundled linear-regression enter/selection reporting split."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pandas as pd

BACKEND_ROOT = Path(__file__).resolve().parents[3]
SCRIPT_DIR = (
    BACKEND_ROOT
    / ".prismclaw"
    / "experts"
    / "biostatistics-med"
    / "skills"
    / "sino-regression"
    / "scripts"
)


def _load_analyzer() -> type:
    if str(SCRIPT_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPT_DIR))
    spec = importlib.util.spec_from_file_location(
        "sino_linear_regression_enter_contract",
        SCRIPT_DIR / "linear_regression.py",
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module.LinearRegressionAnalyzer


def test_enter_keeps_all_predictors_and_does_not_report_univariate_screen_out() -> None:
    analyzer_cls = _load_analyzer()
    rows = []
    for index in range(80):
        age = 40 + index * 0.5
        treatment = index % 2
        outcome = 5 + 1.2 * age + 2.0 * treatment + (index % 5) * 0.1
        rows.append({"age": age, "treatment": treatment, "outcome": outcome})
    frame = pd.DataFrame(rows)

    result = analyzer_cls().analyze(
        df=frame,
        outcome_var="outcome",
        predictor_vars=["age", "treatment"],
        selection_method="enter",
    )

    predictors = {item["variable"] for item in result["predictors"]}
    assert {"age", "treatment"} <= predictors
    assert result["selection_steps"] == []
    assert result["univariate_results"]["treatment"]["p_value"] > 0.05
