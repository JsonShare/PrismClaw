"""批 5：microcompact 双触发批量化 契约测试。

锁定：
1. incremental 语义不变（每轮全量分档表滚动清理）。
2. batch 单轮不触发清理，仅增长累计计数器。
3. batch 计数超预算后触发一次清理，且计数器归零。
4. 历史压缩事件边界复位计数器并把探针快照设为当前全量。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from prismclaw.engine.compression import orchestrator as orch
from prismclaw.engine.compression.history_compaction import CompactionOutcome
from prismclaw.engine.compression.zone_budget import resolve as resolve_zone_budget
from prismclaw.engine.context import microcompact as mc
from prismclaw.schema.session.cache_types import CompressionRuntimeState


def _read_messages(n: int) -> list[dict]:
    """构造 n 组 assistant(tool_use=read) + tool_result 对。"""
    messages: list[dict] = []
    for i in range(n):
        messages.append(
            {
                "role": "assistant",
                "tool_calls": [{"id": f"r{i}", "function": {"name": "read", "arguments": "{}"}}],
            }
        )
        messages.append(
            {
                "role": "tool",
                "tool_call_id": f"r{i}",
                "content": f"content-{i}",
            }
        )
    return messages


def _tool_result_chars(messages: list[dict]) -> int:
    return sum(len(m["content"]) for m in messages if m["role"] == "tool")


# ── 1. incremental 语义不变 ──────────────────────────────────────────────


def test_incremental_mode_per_turn_rolling_cleanup():
    # read 分档 keep_recent=8；10 条结果 → 最旧 2 条被清除。
    msgs = _read_messages(10)
    result = mc.microcompact_query_messages(list(msgs))
    assert result.changed is True
    assert result.cleared_count == 2
    # 顺序不重排（append-only 前缀缓存性质）
    assert [m["tool_call_id"] for m in result.messages if m["role"] == "tool"] == [
        f"r{i}" for i in range(10)
    ]
    # 最旧一条已被替换为清除标记
    assert mc._CLEARED_TAG_PREFIX in str(result.messages[1]["content"])


# ── 2/3. batch 单轮计数、超预算触发并归零 ────────────────────────────────


def test_batch_single_turn_does_not_cleanup_only_accumulates():
    msgs = _read_messages(10)
    new_counter, new_total, result = mc.batch_microcompact_tick(
        messages=list(msgs), counter=0, prev_total=0, threshold=10_000_000
    )
    assert result is None
    assert new_counter == _tool_result_chars(msgs)
    assert new_total == _tool_result_chars(msgs)


def test_batch_tick_counts_only_delta():
    """上一轮已有快照时，计数器只增长「新增」字符（保留段不重复计数）。"""
    msgs = _read_messages(10)
    total = _tool_result_chars(msgs)
    new_counter, new_total, result = mc.batch_microcompact_tick(
        messages=list(msgs), counter=0, prev_total=total, threshold=10_000_000
    )
    assert result is None
    assert new_counter == 0  # 无新增
    assert new_total == total


def test_batch_exceeding_budget_triggers_cleanup_and_resets_counter():
    msgs = _read_messages(10)
    threshold = 10  # 首轮必超
    new_counter, new_total, result = mc.batch_microcompact_tick(
        messages=list(msgs), counter=0, prev_total=0, threshold=threshold
    )
    assert result is not None
    assert result.changed is True
    assert result.cleared_count == 2
    assert new_counter == 0


def test_batch_threshold_equals_dynamic_zone_of_resolved_budget():
    """batch 阈值 = ``ResolvedBudget.dynamic`` × ``RESULT_DYNAMIC_CHARS_FACTOR``。

    重构前由 window 二次推导 dynamic_ratio × window；
    现在直接读预算对象的 dynamic 段。两者必须同值，否则批量清理阈值会漂移。
    """
    from prismclaw.engine.compression._result_budget import RESULT_DYNAMIC_CHARS_FACTOR
    from prismclaw.engine.compression.zone_budget import PROFILE_TABLE, resolve, select_profile

    for window in (32_768, 131_072, 400_000):
        ratios = PROFILE_TABLE[select_profile(window)]
        legacy = int(ratios["dynamic_ratio"] * window) * RESULT_DYNAMIC_CHARS_FACTOR
        budget = resolve(window=window, max_output=16_384)
        assert budget.dynamic * RESULT_DYNAMIC_CHARS_FACTOR == legacy
        assert legacy > 0


# ── 4. 历史压缩边界复位计数器并快照探针 ─────────────────────────────────


def test_compaction_boundary_resets_counter_and_snapshots_probe(monkeypatch):
    """压缩边界不做投影清理（压缩已从树重建历史，投影清理冗余），只复位
    计数器，并把探针快照设为当前全量结果字符——否则下轮 tick 把全量
    误判为新增而立即误触发一次清理。"""
    msgs = [{"role": "tool", "tool_call_id": "t1", "content": "old-result"}]
    qls = SimpleNamespace(
        query_view=SimpleNamespace(messages_for_query=SimpleNamespace(messages=msgs))
    )
    runtime = CompressionRuntimeState(
        tool_result_chars_since_cleanup=123, tool_result_chars_probe=999
    )

    orch._microcompact_at_compaction_boundary(qls, runtime)

    assert runtime.tool_result_chars_since_cleanup == 0
    assert runtime.tool_result_chars_probe == len("old-result")


@pytest.mark.asyncio
async def test_prepare_turn_compaction_branch_calls_boundary_hook(monkeypatch):
    """压缩分支 outcome.compacted 时调用边界钩子。"""
    spy: list[bool] = []
    monkeypatch.setattr(
        orch,
        "_microcompact_at_compaction_boundary",
        lambda qls, runtime: spy.append(True),
    )

    class _Preflight:
        task_profile = None
        history_tokens = 999_999
        packed_request = None

    async def _prepare_turn_callable(**kwargs):
        return _Preflight()

    async def _maybe_pretrim(**kwargs):
        return CompactionOutcome(ok=True, compacted=True, result=None)

    orchestrator = orch.CompressionOrchestrator(
        prepare_turn_callable=_prepare_turn_callable,
        maybe_pretrim_callable=_maybe_pretrim,
    )

    resolved = resolve_zone_budget(window=131_072, max_output=16_384, tools_wire=6_400)
    deps = SimpleNamespace(config=SimpleNamespace())
    static_result = SimpleNamespace(
        history_budget=resolved.history,
        shell_snapshot=SimpleNamespace(resolved_budget=resolved),
    )
    qls = SimpleNamespace(
        query_view=SimpleNamespace(messages_for_query=SimpleNamespace(messages=[]))
    )
    runtime = CompressionRuntimeState()

    await orchestrator.prepare_turn(
        request=SimpleNamespace(),
        deps=deps,
        tree=SimpleNamespace(),
        static_result=static_result,
        attachment_guidance=None,
        query_loop_state=qls,
        compression_runtime=runtime,
        model="test",
        abort_event=None,
        turn_state=None,
        model_max_output=None,
        visible_tool_names=set(),
    )

    assert spy == [True]


# ── 5. 超大工具结果剥骨架 ────────────────────────────────────────────────


def _compaction_deps() -> SimpleNamespace:
    """真实 CompactionConfig（per-result 摘要默认关）；落盘端口返回 None 表示
    不可落盘，用来验证骨架路径在"只能内联"时也成立。"""
    from prismclaw.schema.config.config import CompactionConfig

    return SimpleNamespace(
        config=SimpleNamespace(context=SimpleNamespace(compaction=CompactionConfig())),
        llm=None,
        tools=SimpleNamespace(get=lambda _name: None),
        ports=SimpleNamespace(
            persist_tool_result_sync=lambda **_kwargs: None,
            is_persisted_content=lambda _text: False,
        ),
    )


def _run_compaction(text: str, *, window: int = 131_072, source_response: dict | None = None):
    from prismclaw.engine.compression.result_compaction import (
        compact_tool_results_for_turn,
    )
    from prismclaw.schema.agent.data_types import TextBlock
    from prismclaw.schema.content.content_types import ToolResult

    result = ToolResult(
        tool_call_id="call-kb",
        content=[TextBlock(text=text)],
        source_response=source_response,
    )
    call = {"id": "call-kb", "function": {"name": "kb__search", "arguments": "{}"}}
    turn = compact_tool_results_for_turn(
        tool_calls=[call],
        results=[result],
        deps=_compaction_deps(),
        resolved_budget=resolve_zone_budget(window=window, max_output=16_384),
    )
    return turn.artifacts[0]


def test_oversized_tool_result_is_stripped_to_skeleton():
    """超 ``ResolvedBudget.result_skeleton_bytes`` 的结果剥成骨架，不动历史预算 h。

    阈值按 UTF-8 字节判定：同样的字节量下汉字只有 1/3 的字符数，按字符判会
    漏掉整类中文长结果（法条 / 检索清单）。
    """
    from prismclaw.engine.compression._helpers import _result_bytes
    from prismclaw.engine.compression.zone_budget import complete

    budget = complete(
        resolve_zone_budget(window=131_072, max_output=16_384, tools_wire=6_400),
        shell=6_400,
    )
    threshold = budget.result_skeleton_bytes
    history = budget.history
    # "条文" = 6 字节 / 2 字符：字符数不足阈值 1/2，字节数必定超过阈值。
    text = "条文" * (threshold // 6 + 1)

    artifact = _run_compaction(
        text,
        source_response={"items": [], "next_cursor": None, "total": 0},
    )
    skeleton = artifact.result

    assert len(text) < threshold < len(text.encode("utf-8"))
    assert "result_skeleton" in artifact.strategies
    assert skeleton.metadata["compacted"] is True
    assert skeleton.metadata["structuredContentKeys"] == ["items", "next_cursor", "total"]
    # 正文出上下文：骨架远小于阈值，模型看到的是可恢复指针而不是原文。
    assert _result_bytes(skeleton) < threshold
    assert artifact.original_chars == len(text)
    # 工具结果区按字符段级 cap 处理，与 h 无关，骨架化不得改写几何。
    assert budget.history == history


def test_small_window_lowers_skeleton_threshold():
    """小窗口下阈值随窗口下降，骨架保护对小模型才真的生效。

    同一条 90K 字节结果：131072 窗口的阈值是 262144，不触发；32768 窗口的
    阈值是 65536，必须剥骨架。写死绝对字节时小模型永远不会剥。
    """
    small = resolve_zone_budget(window=32_768, max_output=8_192)
    reference = resolve_zone_budget(window=131_072, max_output=16_384)
    text = "条文" * 30_000  # 60_000 字符 / 90_000 字节
    size = len(text.encode("utf-8"))

    assert small.result_skeleton_bytes < size < reference.result_skeleton_bytes

    artifact = _run_compaction(text, window=32_768)

    assert "result_skeleton" in artifact.strategies
    assert artifact.result.metadata["compacted"] is True
    assert artifact.original_chars == len(text)


def test_large_window_keeps_skeleton_off_until_proportional_size():
    """大窗口阈值等比例放大，不会过早剥掉本该内联的结果。"""
    reference = resolve_zone_budget(window=131_072, max_output=16_384)
    text = "条文" * (reference.result_skeleton_bytes // 6 + 1)  # 刚过 128K 窗口阈值

    assert len(text.encode("utf-8")) > reference.result_skeleton_bytes
    artifact = _run_compaction(text, window=1_048_576)

    assert "result_skeleton" not in artifact.strategies


def test_small_result_is_not_skeletonized():
    """未超阈值的普通结果不剥骨架：仍由逐级披露（截断/落盘）处理。"""
    artifact = _run_compaction("ok " * 1_000)

    assert "result_skeleton" not in artifact.strategies
    assert artifact.result.metadata.get("compacted") is None
