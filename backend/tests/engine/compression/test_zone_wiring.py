"""区域接线 + 预算几何契约测试（v6：zone_budget 单一实现，complete 在生产路径调用）。"""

from __future__ import annotations

import inspect

import prismclaw.engine.execution.request.packing as packing_module
from prismclaw.engine.compression.context_zones import (
    clamp_keep_recent,
    resolve_runtime_zones,
)
from prismclaw.engine.compression.zone_budget import complete, resolve
from prismclaw.engine.context.context_constants import (
    KEEP_RECENT_CAP_RATIO,
    PROFILE_TABLE,
    select_profile,
)

_WINDOWS = (8192, 16384, 32768, 65536, 131072, 1048576)


def _identity(budget) -> int:
    """s + d + r + tools + h：必须恒等于毛窗口。"""
    s = budget.shell if budget.shell else budget.s_budget
    return s + budget.dynamic + budget.reserve + budget.tools_wire + budget.history


def test_profile_selection_tiers():
    """档位按窗口自动选；65536 是 balanced 的下界（<65536 为 conservative）。"""
    assert select_profile(8192) == "conservative"
    assert select_profile(16384) == "conservative"
    assert select_profile(32768) == "conservative"
    assert select_profile(65535) == "conservative"
    assert select_profile(65536) == "balanced"
    assert select_profile(131072) == "balanced"
    assert select_profile(262144) == "aggressive"
    assert select_profile(1048576) == "aggressive"


def test_identity_after_resolve_all_tiers():
    """resolve 后恒等式成立，且 keep_recent 已非 0（不得留待请求期）。"""
    for w in _WINDOWS:
        b = resolve(window=w, max_output=32768, tools_wire=0)
        assert _identity(b) == b.window, f"geometry broken at resolve w={w}: {b}"
        assert b.history > 0
        assert b.keep_recent == int(PROFILE_TABLE[b.profile]["working_set_ratio"] * b.history)
        assert b.keep_recent > 0, f"resolve 后 keep_recent 为 0（档位派生链断裂）w={w}"


def test_identity_after_complete_all_tiers():
    """complete 后恒等式同样成立，keep_recent 按档位比例随实测 h 重算。"""
    for w in _WINDOWS:
        b = resolve(window=w, max_output=32768, tools_wire=0)
        c = complete(b, shell=min(b.s_budget, 6400))
        assert _identity(c) == c.window, f"geometry broken at complete w={w}: {c}"
        assert c.shell == min(b.s_budget, 6400)
        assert c.compact_ratio == PROFILE_TABLE[c.profile]["compact_trigger"]
        ratio = PROFILE_TABLE[c.profile]["working_set_ratio"]
        assert c.keep_recent == int(ratio * c.history)


def test_complete_is_idempotent_on_geometry():
    """同一 shell 重复 complete 不漂移（下游可能重放)。"""
    b = resolve(window=131072, max_output=16384, tools_wire=6400)
    once = complete(b, shell=6400)
    twice = complete(once, shell=6400)
    assert once.history == twice.history
    assert once.keep_recent == twice.keep_recent


def test_behavior_rebaseline_keep_recent():
    """D34/V10：131072 + 实测壳 6400 下 keep_recent 重基线到 7k~9k 区间。"""
    b = resolve(window=131072, max_output=16384, tools_wire=6400)
    c = complete(b, shell=6400)
    assert c.profile == "balanced"
    assert 7000 <= c.keep_recent <= 9000, f"keep_recent={c.keep_recent} 越出重基线区间"
    assert c.history == c.window - c.reserve - c.shell - c.dynamic - c.tools_wire


def test_larger_shell_shrinks_history():
    """壳越长 h 越小（complete 的实测语义）。"""
    b = resolve(window=131072, max_output=16384, tools_wire=6400)
    near_cap = complete(b, shell=b.s_budget)
    small_shell = complete(b, shell=6400)
    assert near_cap.history < small_shell.history
    assert near_cap.keep_recent < small_shell.keep_recent


def test_zones_from_resolved_budget():
    """分区从唯一预算对象派生，不再读配置键。"""
    b = resolve(window=131072, max_output=32768, tools_wire=6588)
    zones = resolve_runtime_zones(budget=b, tools_wire=6588)
    assert zones.system == b.s_budget
    assert zones.dynamic == b.dynamic
    assert zones.result == b.dynamic
    assert zones.tools == 6588


def test_clamp_keep_recent_ratio():
    """clamp_keep_recent 硬上限 = KEEP_RECENT_CAP_RATIO × history_budget。"""
    assert clamp_keep_recent(20_000, 40_000) == int(KEEP_RECENT_CAP_RATIO * 40_000)
    assert clamp_keep_recent(10_000, 40_000) == 10_000
    # 生产几何：壳长被 s_budget 封顶，keep_recent 永远落在硬上限之内。
    for w in _WINDOWS:
        b = resolve(window=w, max_output=16384)
        c = complete(b, shell=min(b.s_budget, 6400))
        assert clamp_keep_recent(c.keep_recent, c.history) == c.keep_recent
        assert c.keep_recent <= int(KEEP_RECENT_CAP_RATIO * c.history)


def test_packing_no_tool_projection():
    """哨兵：禁止旧 tool_projection 逻辑回潮。"""
    src = inspect.getsource(packing_module)
    assert "tool_projection" not in src


def test_result_skeleton_bytes_derives_from_window():
    """骨架字节阈值随毛窗口派生，不再是对所有模型同一个绝对值。

    131072 窗口是重基线锚点：派生值必须等于重构前的硬编码 262144，行为不变。
    """
    assert resolve(window=131072, max_output=16384).result_skeleton_bytes == 262_144
    assert resolve(window=32768, max_output=8192).result_skeleton_bytes == 65_536
    assert resolve(window=1048576, max_output=32768).result_skeleton_bytes == 2_097_152


def test_compaction_trigger_threshold_derives_from_budget():
    """压缩触发阈值 = 档位 compact_ratio × h，从预算对象推导而非配置常量。"""
    from types import SimpleNamespace

    from prismclaw.engine.compression.budget_orchestrator import BudgetOrchestrator
    from prismclaw.engine.compression.orchestrator import _build_compaction_policy
    from prismclaw.engine.task_profile.service import TaskProfileService
    from prismclaw.schema.content.context import TaskProfile

    budget = resolve(window=131_072, max_output=16_384)
    policy = _build_compaction_policy(
        deps=SimpleNamespace(task_runtime_policy=TaskProfileService()),
        budget=budget,
        task_profile=TaskProfile(),
    )

    assert policy is not None
    assert policy.pretrim_trigger_tokens == int(budget.history * budget.compact_ratio)

    orchestrator = BudgetOrchestrator()
    at_threshold = orchestrator.assess_history_compaction(
        history_tokens=policy.pretrim_trigger_tokens,
        history_budget=budget.history,
        compaction_policy=policy,
    )
    over_threshold = orchestrator.assess_history_compaction(
        history_tokens=policy.pretrim_trigger_tokens + 1,
        history_budget=budget.history,
        compaction_policy=policy,
    )
    assert at_threshold.should_compact is False
    assert over_threshold.should_compact is True
    assert over_threshold.trigger_budget == policy.pretrim_trigger_tokens
