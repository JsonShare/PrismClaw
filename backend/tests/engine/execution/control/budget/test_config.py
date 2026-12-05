"""BudgetConfig：入口归一、派生值、非法组合。"""

from __future__ import annotations

import pytest

from prismclaw.engine.execution.control.budget import BudgetConfig
from prismclaw.schema.config.config import RunBudgetConfig


def test_unlimited_has_no_limits_and_zero_derived() -> None:
    config = BudgetConfig.unlimited()
    assert config.is_unlimited
    assert config.reserve_seconds == 0.0
    assert config.per_call_cap == 0.0
    assert config.converge_tools == 0


def test_from_run_config_defaults() -> None:
    config = BudgetConfig.from_run_config(RunBudgetConfig())
    assert config.max_steps == 50
    assert config.max_tool_calls == 24
    assert config.max_seconds == 600.0
    assert config.soft_seconds == 300.0
    assert config.is_unlimited is False


def test_from_run_config_zero_seconds_disable_time_dimension() -> None:
    config = BudgetConfig.from_run_config(RunBudgetConfig(soft_s=0.0, hard_s=0.0))
    assert config.max_seconds is None
    assert config.soft_seconds is None
    assert config.reserve_seconds == 0.0
    assert config.per_call_cap == 0.0


def test_derived_values_follow_old_formula() -> None:
    # hard=600 → reserve clamp(150,20,120)=120；cap clamp(360,90,240)=240
    assert BudgetConfig(max_seconds=600.0).reserve_seconds == 120.0
    assert BudgetConfig(max_seconds=600.0).per_call_cap == 240.0
    # hard=200 → reserve clamp(50,20,120)=50；cap clamp(120,90,240)=120
    assert BudgetConfig(max_seconds=200.0).reserve_seconds == 50.0
    assert BudgetConfig(max_seconds=200.0).per_call_cap == 120.0
    # hard=60 → reserve clamp(15,20,120)=20；cap clamp(36,90,240)=90
    assert BudgetConfig(max_seconds=60.0).reserve_seconds == 20.0
    assert BudgetConfig(max_seconds=60.0).per_call_cap == 90.0


def test_converge_tools_threshold() -> None:
    assert BudgetConfig(max_tool_calls=24).converge_tools == 8
    assert BudgetConfig(max_tool_calls=4).converge_tools == 2
    assert BudgetConfig(max_tool_calls=2).converge_tools == 2
    assert BudgetConfig().converge_tools == 0


def test_soft_without_hard_is_rejected() -> None:
    with pytest.raises(ValueError):
        BudgetConfig(soft_seconds=300.0)


def test_soft_not_less_than_hard_is_rejected() -> None:
    with pytest.raises(ValueError):
        BudgetConfig(max_seconds=300.0, soft_seconds=300.0)
    with pytest.raises(ValueError):
        BudgetConfig(max_seconds=300.0, soft_seconds=400.0)


def test_from_manifest_normalizes_missing_to_unlimited() -> None:
    assert BudgetConfig.from_manifest(max_turns=None, timeout_seconds=None).is_unlimited
    assert BudgetConfig.from_manifest(max_turns=0, timeout_seconds=0.0).is_unlimited


def test_from_manifest_maps_both_dimensions() -> None:
    config = BudgetConfig.from_manifest(max_turns=3, timeout_seconds=90.0)
    assert config.max_steps == 3
    assert config.max_seconds == 90.0
    assert config.max_tool_calls is None
    assert config.soft_seconds is None
