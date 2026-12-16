"""Phase 1 基线: history_compaction 行为契约测试。

锁定不变量（重构过程必须持续通过）：
1. CompactResult 字段结构：ok / compacted / summary / tokens_before /
   tokens_after / first_kept_entry_id
2. token 单调下降：tokens_after < tokens_before（成功路径）
3. carry_forward_missing_sections：critical section 缺失时从 prior 摘要 append
4. _query_messages_for_compaction：fact sheet 注入 + meta_messages 渲染顺序
5. predict_compaction_trigger：emergency_ratio 阈值触发 + 样本不足时返回 False
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from types import SimpleNamespace

import pytest

from prismclaw.engine.compression._autocompact_breaker import AutocompactBreaker
from prismclaw.engine.compression._compact_prompt import build_continuation_phrase
from prismclaw.engine.compression.compaction import (
    build_compaction,
    estimate_message_tokens,
    extract_identifiers,
    find_cut_point,
)
from prismclaw.engine.compression.hardening import (
    carry_forward_missing_sections,
)
from prismclaw.engine.compression.history_compaction import (
    OverflowSignal,
    classify_overflow,
    inherit_compaction_prompt_inputs,
    predict_compaction_trigger,
    recover_from_context_overflow,
    render_file_list_block,
    try_compaction,
)
from prismclaw.engine.compression.history_compactor import HistoryCompactor
from prismclaw.engine.compression.state_store import (
    COMPACTION_GATE_POST_RUN,
    COMPACTION_GATE_PRE_SEND,
    CompactionCheckpointState,
    take_checkpoint,
)
from prismclaw.engine.compression.summary_engine import SummaryEngine, SummaryResponse
from prismclaw.engine.compression.zone_budget import ResolvedBudget, resolve
from prismclaw.engine.context.context_constants import (
    CONTEXT_LENGTH_ERROR_MARKERS,
    MAX_COMPACTION_RETRIES,
    MAX_COMPACTIONS_PER_SESSION,
    MAX_OVERFLOW_RETRY,
    OVERFLOW_FILL_RATIO,
    PROFILE_TABLE,
    RATE_LIMIT_TOKENS_MARKER,
)
from prismclaw.schema.agent.session import MessageEntry, SessionHeader
from prismclaw.schema.content.compaction import CompactResult
from prismclaw.schema.session.cache_types import CompressionRuntimeState
from prismclaw.schema.session.types import (
    SESSION_MEMORY_CUSTOM_TYPE,
    CompactionEntry,
    CustomEntry,
    SessionTree,
)


def test_extract_identifiers_does_not_preserve_host_absolute_paths():
    """压缩摘要不得把宿主绝对路径及其 uid/session 哈希重新写回。"""
    long_path = (
        "/Users/json/.prismclaw/workspaces/web_b4464060b8654a4b8df9caadbb99b8ee/"
        "default/sessions/web-b4464060b8654a4b8df9caadbb99b8ee-default-s-a8017054b5a41a57/"
        "context_blocks/images/74fe67c501ae52b6/2025年9月22日陈小朋友（袁）-补充_img_085.jpg"
    )
    ids = extract_identifiers(f"读取 {long_path} 得到结果 abcdef123456")

    assert any(ident.startswith("context_blocks/images/") for ident in ids)
    assert not any(ident.startswith("/") for ident in ids)
    assert "b4464060b8654a4b8df9caadbb99b8ee" not in ids
    assert "a8017054b5a41a57" not in ids
    assert "abcdef123456" in ids


# ─────────────────────────────────── 1. CompactResult 字段契约 ────────────────────────────────────


def test_compact_result_minimal_fields():
    """CompactResult 必须含核心字段，缺省值与文档一致。"""
    result = CompactResult(ok=True, compacted=False, reason="within-budget")
    assert result.ok is True
    assert result.compacted is False
    assert result.reason == "within-budget"
    assert result.reason_code is None
    assert result.summary is None
    assert result.details is None
    assert result.first_kept_entry_id is None
    assert result.tokens_before == 0
    assert result.tokens_after is None
    assert result.validation is None


def test_compact_result_full_fields_round_trip():
    """完整 CompactResult 字段可往返。"""
    result = CompactResult(
        ok=True,
        compacted=True,
        summary="已压缩摘要",
        tokens_before=10000,
        tokens_after=4000,
        first_kept_entry_id="entry_5",
        reason=None,
    )
    assert result.tokens_after is not None
    assert result.tokens_after < result.tokens_before
    assert result.summary  # 非空
    assert result.first_kept_entry_id == "entry_5"


# ─────────────────────────── 2. token 单调下降（build_compaction 决策） ───────────────────────────


def test_build_compaction_within_budget():
    """消息集合在预算内 → 不应压缩。"""
    messages = [
        {"role": "user", "content": "你好"},
        {"role": "assistant", "content": "你好，请问需要什么帮助？"},
    ]
    strategy = build_compaction(
        messages, context_window=131072, threshold=0.8, keep_recent_tokens=20_000
    )
    assert strategy.should_compact is False
    assert strategy.reason == "within-budget"
    assert strategy.estimated_tokens > 0


def test_build_compaction_over_budget_triggers_cut():
    """消息集合超预算 + cut_index 安全 → 触发压缩，kept_tokens < estimated。"""
    # 构造超预算场景：context_window 极小，threshold=1.0
    messages = []
    for i in range(50):
        messages.append({"role": "user", "content": f"问题 {i} " * 100})
        messages.append({"role": "assistant", "content": f"回答 {i} " * 100})

    strategy = build_compaction(
        messages, context_window=2000, threshold=1.0, keep_recent_tokens=200
    )
    assert strategy.should_compact is True
    assert strategy.cut_index is not None and strategy.cut_index > 0
    assert strategy.kept_tokens < strategy.estimated_tokens


def test_find_cut_point_respects_keep_recent():
    """find_cut_point: 保留尾部 keep_recent_tokens 后定位 cut_index。"""
    messages = [
        {"role": "user", "content": "短消息 1"},
        {"role": "assistant", "content": "短回答 1"},
        {"role": "user", "content": "短消息 2 " * 50},
        {"role": "assistant", "content": "短回答 2 " * 50},
    ]
    cut = find_cut_point(messages, keep_recent_tokens=100)
    # 至少能保留尾部，cut_index >= 0 或 None（消息太少）
    assert cut is None or cut > 0


# ───────────────────────────── 3. carry_forward_missing_sections 契约 ─────────────────────────────


_PRIOR_SUMMARY = """\
1. User-Stated Facts
- 通知时间: 周六14:00

2. Pending Tasks
- 调整降糖药剂量

3. Voided Entries
- 二甲双胍: VOID

7. Pending Tasks
- 待办事项 1
"""

_NEW_SUMMARY_MISSING_VOIDED_SECTION = """\
1. User-Stated Facts
- 通知时间: 周六14:00

4. Recent Findings
- 血压正常
"""


def test_carry_forward_appends_voided_section_via_w12():
    """新摘要缺含 voided markers 的 section → 无条件 carry (W12)。"""
    result = carry_forward_missing_sections(_NEW_SUMMARY_MISSING_VOIDED_SECTION, _PRIOR_SUMMARY)
    # W12: voided section 无条件 carry
    assert "Voided Entries" in result
    assert "二甲双胍: VOID" in result
    # 原有 section 不丢
    assert "通知时间" in result
    assert "Recent Findings" in result


def test_carry_forward_appends_section_7_via_carry_forward_set():
    """新摘要缺 section 7 (carry-forward 集合) → 从 prior 摘要 append。"""
    result = carry_forward_missing_sections(_NEW_SUMMARY_MISSING_VOIDED_SECTION, _PRIOR_SUMMARY)
    # section 7 在 _CARRY_FORWARD_SECTION_NUMBERS = frozenset({7})
    assert "7. Pending Tasks" in result
    assert "待办事项 1" in result


def test_carry_forward_no_op_when_all_present():
    """新摘要已含全部 critical section → 不 append。"""
    new_summary = _PRIOR_SUMMARY  # 完整
    result = carry_forward_missing_sections(new_summary, _PRIOR_SUMMARY)
    assert result == new_summary


def test_carry_forward_empty_new_summary():
    """新摘要空 → 整个 prior 摘要 append。"""
    result = carry_forward_missing_sections("", _PRIOR_SUMMARY)
    assert "Pending Tasks" in result
    assert "Voided Entries" in result


# ─────────────────────────────── 4. CompressionRuntimeState 不变量 ────────────────────────────────


def test_compression_runtime_state_defaults():
    """CompressionRuntimeState 缺省值符合契约：从未压缩过。"""
    state = CompressionRuntimeState()
    assert state.consecutive_failures == 0
    assert state.last_successful_summary_text == ""
    assert state.last_compaction_entry_seq == -1
    assert state.recent_history_tokens == []


def test_compression_runtime_state_mutable():
    """runtime state 字段可更新（持久化通过 ports.update_compression_runtime_state）。"""
    state = CompressionRuntimeState()
    state.consecutive_failures = 3
    state.last_compaction_entry_seq = 42
    state.recent_history_tokens = [1000, 2000, 3000]
    state.last_successful_summary_text = "上一次的摘要"
    assert state.consecutive_failures == 3
    assert state.last_compaction_entry_seq == 42
    assert state.recent_history_tokens[-1] == 3000


# ─────────────────────────────── 5. predict_compaction_trigger 契约 ───────────────────────────────


def test_predict_compaction_no_samples_returns_false():
    """样本数 < min_samples → 返回 False（不足以预测）。"""
    runtime = CompressionRuntimeState(recent_history_tokens=[1000, 2000])
    result = predict_compaction_trigger(
        runtime=runtime,
        current_tokens=1500,
        trigger_budget=5000,
        current_entry_seq=10,
        horizon=3,
        min_samples=4,  # 样本不足
        history_budget=5000,
    )
    assert result is False


def test_predict_compaction_emergency_ratio_triggers():
    """current_tokens >= emergency_ratio × history_budget → 紧急触发，绕过 cooldown。"""
    runtime = CompressionRuntimeState(
        recent_history_tokens=[1000, 2000, 3000, 4000, 5000],
        last_compaction_entry_seq=-1,
    )
    # emergency_ratio=0.9, history_budget=10000 → 阈值 9000
    result = predict_compaction_trigger(
        runtime=runtime,
        current_tokens=9100,
        trigger_budget=7500,
        current_entry_seq=10,
        horizon=3,
        min_samples=4,
        emergency_ratio=0.9,
        history_budget=10000,
    )
    assert result is True


def test_predict_compaction_already_over_budget_returns_false():
    """current_tokens >= trigger_budget → 已超预算，由被动路径处理，predictive 返回 False。"""
    runtime = CompressionRuntimeState(recent_history_tokens=[1000, 2000, 3000, 4000, 5000])
    result = predict_compaction_trigger(
        runtime=runtime,
        current_tokens=8000,
        trigger_budget=7500,
        current_entry_seq=10,
        horizon=3,
        min_samples=4,
        emergency_ratio=0.95,
        history_budget=10000,
    )
    assert result is False


# ─────────────────────────────── 6. estimate_message_tokens 单调性 ────────────────────────────────


def test_estimate_message_tokens_chinese_weighted():
    """中文消息 token 估算 ≈ 0.90 tokens/char，远高于 len//4。"""
    chinese_msg = {"role": "user", "content": "液压油改进剂密度调整" * 20}
    tokens = estimate_message_tokens(chinese_msg)
    # 中文字符数 × 0.90 至少大于 len//4
    char_count = len(chinese_msg["content"])
    legacy = char_count // 4
    assert tokens > legacy  # v2 校准生效


def test_estimate_message_tokens_with_tool_calls():
    """带 tool_calls 的消息：name + arguments 都计入。"""
    msg = {
        "role": "assistant",
        "content": "正在调用工具",
        "tool_calls": [
            {
                "function": {
                    "name": "read",
                    "arguments": '{"file_path": "/tmp/test.txt"}',
                }
            }
        ],
    }
    tokens = estimate_message_tokens(msg)
    assert tokens > 8  # base overhead


# ─────────────────────────────────── 7. cooldown 日志的预算事实 ───────────────────────────────────


@pytest.mark.asyncio
async def test_cooldown_log_does_not_claim_over_budget_when_under(caplog) -> None:
    """history_tokens 未超硬预算时，日志不得断言 over budget。

    触发阈值可能低于硬预算（pretrim_trigger_tokens），旧文案一律写
    "over budget" 会在未超硬预算时给出假命题，误导排障方向。
    """
    import logging
    from types import SimpleNamespace

    from prismclaw.engine.compression.history_compaction import maybe_pretrim_history

    deps = SimpleNamespace(
        config=SimpleNamespace(
            context=SimpleNamespace(
                compaction=SimpleNamespace(history=SimpleNamespace(min_interval_entries=5))
            )
        )
    )
    tree = SimpleNamespace(entries={str(i): object() for i in range(2)})
    runtime = CompressionRuntimeState(last_compaction_entry_seq=1)
    assessment = SimpleNamespace(should_compact=True, threshold_override=None)

    with caplog.at_level(logging.WARNING):
        outcome = await maybe_pretrim_history(
            deps=deps,
            tree=tree,
            request=SimpleNamespace(),
            query_loop_state=SimpleNamespace(),
            compression_runtime=runtime,
            resolved_budget=_budget(history=33279, keep_recent=1664),
            history_tokens=30696,
            abort_event=asyncio.Event(),
            keep_recent_tokens=1664,
            history_assessment=assessment,
        )

    assert outcome is None  # cooldown 抑制，未进入压缩
    message = caplog.records[-1].getMessage()
    assert "over_hard_budget=False" in message
    assert "over budget=" not in message


def test_threshold_override_drives_cut_decision():
    """threshold_override 必须真正改变切口判定，而不是被丢弃。

    回归：compact() 曾接受 threshold_override 却在函数体内零使用，导致
    档位 compact_ratio（budget.compact_ratio → TaskCompactionPolicy）被
    静默换回装配期的静态配置值。同一段 messages + 同一 token_budget 下，
    低阈值必须压、高阈值必须不压。
    """
    from prismclaw.engine.compression.compaction import estimate_messages_tokens

    messages: list[dict[str, str]] = []
    for i in range(12):
        messages.append({"role": "user", "content": f"user-{i}: " + "填充内容 " * 40})
        messages.append({"role": "assistant", "content": f"assistant-{i}: " + "回复内容 " * 40})

    estimated = estimate_messages_tokens(messages)
    # 让估算值落在 0.5×budget 与 0.9×budget 之间：0.5 该压，0.9 不该压。
    token_budget = int(estimated / 0.7)

    compactor = HistoryCompactor(
        summary_engine=SummaryEngine(
            summarize=None,  # None → 内置 fallback 摘要，不触 LLM
            compaction_timeout_s=1.0,
        ),
    )

    async def _run(override: float) -> CompactResult:
        return await compactor.compact(
            session_id="s-threshold-override",
            messages=list(messages),
            token_budget=token_budget,
            threshold_override=override,
            keep_recent_tokens=100,
            will_retry=False,
        )

    low = asyncio.run(_run(0.5))
    high = asyncio.run(_run(0.9))

    assert low.compacted is True, f"0.5 阈值应触发压缩，实际 {low.reason!r}"
    assert high.compacted is False, "0.9 阈值不应触发压缩"
    assert high.reason_code == "below_threshold"


def test_keep_recent_is_budget_derived_and_not_configurable():
    """保留最近段只有一个来源：本轮几何（working_set_ratio × h）。

    配置键 ``compaction.history.keep_recent_tokens`` 已删除——它曾经是「双源且
    主流路径不生效」的假旋钮（override 总由 task profile 胜出）。现在：
    ① schema 与两份 yaml 都没有这个键；② 压缩器构造期不再持有它，
    ``compact()`` 必须由调用方按预算给出；③ 预算对象是派生唯一实现。
    """
    import inspect
    from pathlib import Path

    from prismclaw.engine.compression.orchestrator import _build_compaction_policy
    from prismclaw.engine.compression.zone_budget import complete, resolve
    from prismclaw.engine.task_profile.service import TaskProfileService
    from prismclaw.schema.config.config import CompactionConfig
    from prismclaw.schema.content.context import TaskProfile

    # ① 配置面：schema 与两份 yaml 都不再有该键（extra="forbid" 下残留键会启动即炸）
    assert "keep_recent_tokens" not in CompactionConfig.model_fields
    assert "history" not in CompactionConfig.model_fields
    configs = Path(__file__).resolve().parents[3] / "configs"
    for name in ("agent.yaml", "agent.example.yaml"):
        assert "keep_recent_tokens:" not in (configs / name).read_text(encoding="utf-8")

    # ② 装配面：构造期不接收，compact() 的 keep_recent_tokens 是必填参数
    assert "keep_recent_tokens" not in inspect.signature(HistoryCompactor.__init__).parameters
    required = inspect.signature(HistoryCompactor.compact).parameters["keep_recent_tokens"]
    assert required.default is inspect.Parameter.empty

    # ③ 派生面：预算对象给出基准值，任务档位只能放大它
    budget = complete(resolve(window=131_072, max_output=16_384), shell=6_400)
    assert budget.keep_recent == int(
        PROFILE_TABLE[budget.profile]["working_set_ratio"] * budget.history
    )
    policy = _build_compaction_policy(
        deps=SimpleNamespace(task_runtime_policy=TaskProfileService()),
        budget=budget,
        task_profile=TaskProfile(),
    )
    assert policy is not None
    assert policy.keep_recent_tokens == budget.keep_recent

    # ④ 传入值真的决定切口：保留段越大，切口越靠前（保留越多）
    messages = [{"role": "user", "content": "填充内容 " * 300} for _ in range(20)]
    wide = build_compaction(
        messages, context_window=20_000, threshold=0.1, keep_recent_tokens=6_000
    )
    narrow = build_compaction(
        messages, context_window=20_000, threshold=0.1, keep_recent_tokens=300
    )
    assert wide.cut_index is not None and narrow.cut_index is not None
    assert wide.cut_index < narrow.cut_index


def test_soft_budget_terminate_fires_after_compaction():
    """soft budget 是带电的安全阀：压缩后仍越过 terminate_ratio 必须抛出。

    回归：soft budget 的后置判定曾经从 ``deps.config.effective_model`` 取模型名
    回 registry 重算窗口——该属性在 AgentRunConfig 上根本不存在，于是
    ``get_model_window("")`` 恒为 None、必定 raise ValueError 被吞成 debug 日志，
    安全阀从未执行。现在分母直接取本轮 ``ResolvedBudget.effective_window``。
    """
    from prismclaw.engine.compression._soft_budget import SoftBudgetExhaustedError

    budget = resolve(window=8192, max_output=2048)
    compactor = _FakeCompactor(
        [
            CompactResult(
                ok=True,
                compacted=True,
                summary="<summary>压缩完成</summary>",
                first_kept_entry_id="m1",
                tokens_before=9_000,
                # 0.90 × effective_window(6144) = 5529.6 → 6000 越线
                tokens_after=6_000,
            )
        ]
    )

    with pytest.raises(SoftBudgetExhaustedError):
        asyncio.run(
            _run_try_compaction(
                compactor=compactor,
                tree=_tree_with_messages(2),
                messages=_messages(_tree_with_messages(2)),
                budget=budget,
                force=False,
                deps=_deps(compactor, enable_soft_budget=True),
            )
        )
    assert budget.effective_window == 6144

    # 反向对照：同一开关下 tokens_after 未越线就不该抛（证明抛出来自比例判定，
    # 不是别的路径）。
    under = _FakeCompactor(
        [
            CompactResult(
                ok=True,
                compacted=True,
                summary="<summary>压缩完成</summary>",
                first_kept_entry_id="m1",
                tokens_before=9_000,
                tokens_after=60,
            )
        ]
    )
    outcome = asyncio.run(
        _run_try_compaction(
            compactor=under,
            tree=_tree_with_messages(2),
            messages=_messages(_tree_with_messages(2)),
            budget=budget,
            force=False,
            deps=_deps(under, enable_soft_budget=True),
        )
    )
    assert outcome.ok is True


def test_soft_budget_kill_switch_off_does_not_raise():
    """enable_soft_budget=False 时同一份超线输入不抛：开关真的管用。"""
    budget = resolve(window=8192, max_output=2048)
    compactor = _FakeCompactor(
        [
            CompactResult(
                ok=True,
                compacted=True,
                summary="<summary>压缩完成</summary>",
                first_kept_entry_id="m1",
                tokens_before=9_000,
                tokens_after=6_000,
            )
        ]
    )

    outcome = asyncio.run(
        _run_try_compaction(
            compactor=compactor,
            tree=_tree_with_messages(2),
            messages=_messages(_tree_with_messages(2)),
            budget=budget,
            force=False,
            deps=_deps(compactor, enable_soft_budget=False),
        )
    )
    assert outcome.ok is True


# ════════════════ 8. 压缩状态机（检查点 / 配额 / 重试 / 摘要门禁）════════════════
#
# 用一个可编排结果的假 compactor 跑真实 try_compaction：断言的是树的真实状态、
# 真实调用次数与真实 error_code，而不是「某个 mock 被调用过」。


def _tree_with_messages(count: int = 4, *, session_id: str = "sess-1") -> SessionTree:
    tree = SessionTree(header=SessionHeader(id=session_id, workspace_id="ws", agent_id="ag"))
    for i in range(count):
        tree.append(
            MessageEntry(
                id=f"m{i}",
                parent_id=tree.leaf_id,
                role="user" if i % 2 == 0 else "assistant",
                content=f"第 {i} 段对话。" + "填充内容" * 20,
            )
        )
    return tree


def _ok_result(*, summary: str = "<summary>已完成压缩</summary>", first_kept: str | None = "m1"):
    return CompactResult(
        ok=True,
        compacted=True,
        summary=summary,
        first_kept_entry_id=first_kept,
        tokens_before=900,
        tokens_after=300,
    )


def _failed_result(reason: str = "boom"):
    return CompactResult(ok=False, compacted=False, reason_code="compaction_failed", reason=reason)


class _FakeCompactor:
    """按序返回编排结果；超出序列后重复最后一个（模拟持续失败）。"""

    def __init__(self, results: list[CompactResult]) -> None:
        self._results = list(results)
        self.calls: list[dict] = []

    async def compact(self, **kwargs) -> CompactResult:
        self.calls.append(kwargs)
        index = min(len(self.calls) - 1, len(self._results) - 1)
        return self._results[index]


class _FakePorts:
    async def notify_before_compaction(self, ctx) -> None:
        return None

    async def notify_after_compaction(self, ctx, result) -> None:
        return None

    async def invoke_compaction_hooks(self, *, event, ctx, payload=None):
        return None

    def build_compaction_context(self, **kwargs):
        return SimpleNamespace(**kwargs)

    def raise_circuit_breaker(self, *, message: str) -> None:
        raise AssertionError(f"breaker 不该在这里打开: {message}")


class _FakeSessionStore:
    def __init__(self) -> None:
        self.events: list = []

    async def commit_events(self, events) -> None:
        self.events.extend(events)


def _deps(
    compactor: _FakeCompactor,
    *,
    breaker: AutocompactBreaker | None = None,
    enable_soft_budget: bool = False,
):
    # 阈值（0.90 / 0.95）与熔断次数（3）是常量，不在配置面上。
    safety = SimpleNamespace(
        enable_soft_budget=enable_soft_budget,
        enable_autocompact_breaker=True,
    )
    compaction_cfg = SimpleNamespace(
        safety=safety,
        model="fake-model",
    )
    config = SimpleNamespace(
        context=SimpleNamespace(compaction=compaction_cfg),
        effective_model="fake-model",
    )
    return SimpleNamespace(
        context_compactor=compactor,
        session_store=_FakeSessionStore(),
        config=config,
        autocompact_breaker=breaker,
        ports=_FakePorts(),
    )


def _messages(tree: SessionTree) -> list[dict]:
    """树上的消息条目转成压缩输入用的 dict 形态。

    与真实投影（``_message_entry_to_dict``）一致：带 ``__entry_id__`` 与工具
    字段。回退截断要靠 ``__entry_id__`` 把切口映射回会话条目，缺了它就等于
    测一个生产里不会出现的输入。
    """
    messages: list[dict] = []
    for entry in tree.get_branch():
        if not isinstance(entry, MessageEntry):
            continue
        message: dict = {
            "role": entry.role,
            "content": entry.content,
            "__entry_id__": entry.id,
        }
        if entry.tool_calls:
            message["tool_calls"] = entry.tool_calls
        if entry.tool_call_id:
            message["tool_call_id"] = entry.tool_call_id
        messages.append(message)
    return messages


def _query_loop_state(messages: list) -> SimpleNamespace:
    message_set = SimpleNamespace(messages=messages, meta_messages=[])
    return SimpleNamespace(
        query_view=SimpleNamespace(
            messages_for_query=message_set,
            source_messages=SimpleNamespace(messages=messages),
        )
    )


def _request() -> SimpleNamespace:
    return SimpleNamespace(session_id="sess-1", workspace_id="ws", agent_id="ag")


def _budget(*, history: int = 1000, keep_recent: int = 200) -> ResolvedBudget:
    """测试用预算对象：h / keep_recent 显式给，其余几何照真实档位算。"""
    return replace(
        resolve(window=131_072, max_output=16_384),
        history=history,
        keep_recent=keep_recent,
    )


async def _run_try_compaction(
    *,
    compactor,
    tree,
    messages,
    breaker=None,
    gate=COMPACTION_GATE_POST_RUN,
    will_retry=False,
    history_budget=1000,
    keep_recent_tokens=200,
    budget=None,
    force=True,
    deps=None,
):
    return await try_compaction(
        deps=deps if deps is not None else _deps(compactor, breaker=breaker),
        tree=tree,
        request=_request(),
        query_loop_state=_query_loop_state(messages),
        compression_runtime=CompressionRuntimeState(),
        resolved_budget=(
            budget
            if budget is not None
            else _budget(history=history_budget, keep_recent=keep_recent_tokens)
        ),
        abort_event=asyncio.Event(),
        force=force,
        gate=gate,
        reason="over_window" if will_retry else "working_set",
        keep_recent_tokens=keep_recent_tokens,
        will_retry=will_retry,
    )


def test_checkpoint_state_roundtrip_and_missing_fields_fail_loudly():
    """检查点的三字段落盘可还原；缺字段必须显式失败，非法 gate 必须 ValueError。"""
    state = CompactionCheckpointState(
        gate=COMPACTION_GATE_PRE_SEND, will_retry=True, reason="over_window"
    )
    assert CompactionCheckpointState.from_dict(state.to_dict()) == state

    with pytest.raises(KeyError) as excinfo:
        CompactionCheckpointState.from_dict({"gate": COMPACTION_GATE_PRE_SEND})
    assert "will_retry" in str(excinfo.value) and "reason" in str(excinfo.value)

    with pytest.raises(ValueError):
        CompactionCheckpointState(gate="mid_flight", will_retry=False, reason="manual")


def test_checkpoint_restores_tree_and_carries_state():
    tree = _tree_with_messages(3)
    original_ids = list(tree.order)
    original_leaf = tree.leaf_id

    checkpoint = take_checkpoint(
        tree,
        state=CompactionCheckpointState(
            gate=COMPACTION_GATE_POST_RUN, will_retry=False, reason="manual"
        ),
    )
    tree.append(
        CompactionEntry(
            id="extra",
            parent_id=tree.leaf_id,
            summary="<summary>临时</summary>",
            first_kept_entry_id="m0",
            tokens_before=1,
        )
    )
    tree.entries.pop("m1")

    checkpoint.restore_into(tree)
    assert list(tree.order) == original_ids
    assert tree.leaf_id == original_leaf
    assert "m1" in tree.entries and "extra" not in tree.entries
    assert checkpoint.to_dict()["state"] == {
        "gate": COMPACTION_GATE_POST_RUN,
        "will_retry": False,
        "reason": "manual",
    }


@pytest.mark.asyncio
async def test_compaction_limit_reached_after_session_quota():
    """本会话压满 MAX_COMPACTIONS_PER_SESSION 次后直接拒绝，且不再调用模型。"""
    tree = _tree_with_messages(3)
    for i in range(MAX_COMPACTIONS_PER_SESSION):
        tree.append(
            CompactionEntry(
                id=f"c{i}",
                parent_id=tree.leaf_id,
                summary="<summary>旧摘要</summary>",
                first_kept_entry_id="m0",
                tokens_before=10,
            )
        )
    compactor = _FakeCompactor([_ok_result()])

    outcome = await _run_try_compaction(
        compactor=compactor, tree=tree, messages=_messages(tree)
    )

    assert outcome.ok is False
    assert outcome.error_code == "limit-reached"
    assert "新开一个会话" in (outcome.error_message or "")
    assert compactor.calls == []


@pytest.mark.asyncio
async def test_failed_compaction_retries_at_most_twice_and_keeps_history():
    """失败重试不超过 MAX_COMPACTION_RETRIES 次；全部失败后原历史一字不改。"""
    tree = _tree_with_messages(4)
    before_ids = list(tree.order)
    before_leaf = tree.leaf_id
    compactor = _FakeCompactor([_failed_result()])

    outcome = await _run_try_compaction(
        compactor=compactor, tree=tree, messages=_messages(tree)
    )

    assert outcome.ok is False
    assert len(compactor.calls) == 1 + MAX_COMPACTION_RETRIES
    assert list(tree.order) == before_ids
    assert tree.leaf_id == before_leaf
    assert not any(isinstance(entry, CompactionEntry) for entry in tree.get_branch())


@pytest.mark.asyncio
async def test_rejected_summary_is_not_persisted_and_history_is_untouched():
    """INV11 门禁拒绝 ⇒ 不落 CompactionEntry，原历史保持不变。

    压缩层独有的判据是切口锚点（``length`` / ``tool_call`` 由 SummaryEngine
    用 provider 真实信号判，不在这一层）。摘要写得完整但缺锚点时，落盘会让
    后续无法定位保留段起点，因此必须拒绝且不写树。
    """
    tree = _tree_with_messages(4)
    before_ids = list(tree.order)
    without_anchor = _ok_result(summary="<summary>看起来正常的摘要</summary>", first_kept=None)
    compactor = _FakeCompactor([without_anchor])

    outcome = await _run_try_compaction(
        compactor=compactor, tree=tree, messages=_messages(tree)
    )

    assert outcome.ok is False
    assert outcome.error_code == "summary_rejected"
    assert "missing_anchor" in (outcome.error_message or "")
    assert list(tree.order) == before_ids
    assert not any(isinstance(entry, CompactionEntry) for entry in tree.get_branch())
    assert not any(
        isinstance(entry, CustomEntry) and entry.custom_type == SESSION_MEMORY_CUSTOM_TYPE
        for entry in tree.entries.values()
    )


@pytest.mark.asyncio
async def test_empty_summary_is_rejected_before_commit():
    """空摘要直接拒绝：没有可结转内容，落盘只会制造空摘要节点。"""
    tree = _tree_with_messages(3)
    before_ids = list(tree.order)
    compactor = _FakeCompactor([_ok_result(summary="   ", first_kept="m1")])

    outcome = await _run_try_compaction(
        compactor=compactor, tree=tree, messages=_messages(tree)
    )

    assert outcome.ok is False
    assert outcome.error_code == "summary_rejected"
    assert "empty" in (outcome.error_message or "")
    assert list(tree.order) == before_ids


@pytest.mark.asyncio
async def test_accepted_summary_persists_gate_reason_and_file_lists():
    """门禁通过才落盘；details 必须带上闸/原因/续跑标记与文件清单。"""
    tree = _tree_with_messages(4)
    messages = [
        {
            "role": "assistant",
            "tool_calls": [
                {"function": {"name": "read", "arguments": '{"file_path": "src/a.py"}'}},
            ],
        }
    ]
    compactor = _FakeCompactor([_ok_result()])

    outcome = await _run_try_compaction(
        compactor=compactor,
        tree=tree,
        messages=messages,
        gate=COMPACTION_GATE_PRE_SEND,
        will_retry=True,
    )

    assert outcome.ok is True and outcome.compacted is True
    branch = tree.get_branch()
    assert isinstance(branch[-1], CompactionEntry)
    details = branch[-1].details or {}
    assert details["gate"] == COMPACTION_GATE_PRE_SEND
    assert details["reason"] == "over_window"
    assert details["will_retry"] is True
    assert details["read_files"] == ["src/a.py"]


@pytest.mark.asyncio
async def test_summarizer_model_is_compaction_model_only() -> None:
    """摘要器独立选模型：压缩调用收到的 model 只来自 ``context.compaction.model``。

    这是「一键两义」拆分后的另一半契约——结果区预算只认本轮主模型
    （见 ``test_result_budget_model_source.py``）。此处若不成立，运营就无法
    在不动主回合预算的前提下给摘要器换便宜模型。
    """
    tree = _tree_with_messages(3)
    compactor = _FakeCompactor([_ok_result()])

    outcome = await _run_try_compaction(
        compactor=compactor, tree=tree, messages=_messages(tree)
    )

    assert outcome.ok is True
    assert [call["model"] for call in compactor.calls] == ["fake-model"]


# ════════════════════ 9. 溢出三形态 + 续跑恰好一次（C2-3/C2-4）════════════════════


def test_rate_limit_message_is_not_classified_as_overflow():
    """Bedrock 的 "Too many tokens, please wait" 是限流，不是溢出。"""
    signal = OverflowSignal(
        model="m",
        error_message=RATE_LIMIT_TOKENS_MARKER,
        stop_reason="stop",
        input_tokens=10_000_000,
    )
    assert classify_overflow(signal, window=131_072) == "none"


def test_overflow_error_silent_and_filled_forms_are_distinguished():
    window = 100_000
    overflow_error = OverflowSignal(
        model="m", error_message=f"invalid request: {CONTEXT_LENGTH_ERROR_MARKERS[0]}"
    )
    assert classify_overflow(overflow_error, window=window) == "error"

    silent = OverflowSignal(model="m", stop_reason="stop", input_tokens=window + 1)
    assert classify_overflow(silent, window=window) == "silent"
    # 恰好等于窗口不算静默溢出。
    at_window = OverflowSignal(model="m", stop_reason="stop", input_tokens=window)
    assert classify_overflow(at_window, window=window) == "none"

    filled = OverflowSignal(
        model="m",
        stop_reason="length",
        output_tokens=0,
        input_tokens=int(OVERFLOW_FILL_RATIO * window),
    )
    assert classify_overflow(filled, window=window) == "filled"
    # 有输出说明是正常截断，不是填满。
    has_output = OverflowSignal(
        model="m", stop_reason="length", output_tokens=8, input_tokens=window
    )
    assert classify_overflow(has_output, window=window) == "none"


def _overflow_kwargs(compactor, tree, *, signal, breaker):
    return {
        "deps": _deps(compactor, breaker=breaker),
        "tree": tree,
        "request": _request(),
        "query_loop_state": _query_loop_state(_messages(tree)),
        "compression_runtime": CompressionRuntimeState(),
        "resolved_budget": _budget(),
        "abort_event": asyncio.Event(),
        "keep_recent_tokens": 200,
        "signal": signal,
        "model": "fake-model",
    }


@pytest.mark.asyncio
async def test_overflow_continuation_happens_exactly_once():
    """error 形态：第一次压缩后续跑，第二次不再续跑，模型只被调一次。"""
    tree = _tree_with_messages(6)
    compactor = _FakeCompactor([_ok_result()])
    breaker = AutocompactBreaker()
    kwargs = _overflow_kwargs(
        compactor,
        tree,
        signal=OverflowSignal(
            model="fake-model", error_message=CONTEXT_LENGTH_ERROR_MARKERS[0]
        ),
        breaker=breaker,
    )

    first = await recover_from_context_overflow(**kwargs)
    assert first.overflow_form == "error"
    assert first.retry_after is True
    assert first.compacted is True

    second = await recover_from_context_overflow(**kwargs)
    assert second.retry_after is False
    assert second.error_code == "overflow_retry_exhausted"
    assert len(compactor.calls) == 1
    assert kwargs["compression_runtime"].overflow_retries == MAX_OVERFLOW_RETRY


@pytest.mark.asyncio
async def test_silent_overflow_compacts_but_does_not_retry():
    """静默形态：输入已越过毛窗口，压缩但不续跑（重发只会再超一次）。"""
    tree = _tree_with_messages(6)
    compactor = _FakeCompactor([_ok_result()])
    kwargs = _overflow_kwargs(
        compactor,
        tree,
        signal=OverflowSignal(model="fake-model", stop_reason="stop", input_tokens=200_000),
        breaker=AutocompactBreaker(),
    )

    outcome = await recover_from_context_overflow(**kwargs)

    assert outcome.overflow_form == "silent"
    assert outcome.compacted is True
    assert outcome.retry_after is False
    # 静默形态不消耗续跑许可。
    assert kwargs["compression_runtime"].overflow_retries == 0


@pytest.mark.asyncio
async def test_overflow_evidence_from_another_model_is_ignored():
    tree = _tree_with_messages(4)
    compactor = _FakeCompactor([_ok_result()])
    kwargs = _overflow_kwargs(
        compactor,
        tree,
        signal=OverflowSignal(model="other-model", error_message="prompt is too long"),
        breaker=AutocompactBreaker(),
    )

    outcome = await recover_from_context_overflow(**kwargs)

    assert outcome.error_code == "not_overflow"
    assert outcome.retry_after is False
    assert compactor.calls == []


# ════════════════════ 10. 文件清单逐代继承 + 续接语分派（C2-5）════════════════════


def _compaction_entry(tree: SessionTree, entry_id: str, **details) -> None:
    tree.append(
        CompactionEntry(
            id=entry_id,
            parent_id=tree.leaf_id,
            summary="<summary>某代摘要</summary>",
            first_kept_entry_id="m0",
            tokens_before=10,
            details=details,
        )
    )


def test_file_lists_inherit_across_generations():
    """第二代 = 第一代并集 ∪ 本代；本代改过的文件从 read 移到 modified。"""
    tree = _tree_with_messages(2)
    _compaction_entry(tree, "gen1", read_files=["a.py"], modified_files=["b.py"])
    generation_two = [
        {
            "role": "assistant",
            "tool_calls": [
                {"function": {"name": "read", "arguments": '{"file_path": "c.py"}'}},
                {"function": {"name": "edit", "arguments": '{"file_path": "a.py"}'}},
            ],
        }
    ]

    second = inherit_compaction_prompt_inputs(
        tree=tree, messages=generation_two, will_retry=True
    )
    assert second.read_files == ("c.py",)
    assert second.modified_files == ("a.py", "b.py")
    assert second.will_retry is True

    # 把第二代落盘后再取第三代：清单不会因本代无工具调用而丢。
    _compaction_entry(
        tree,
        "gen2",
        read_files=list(second.read_files),
        modified_files=list(second.modified_files),
    )
    third = inherit_compaction_prompt_inputs(tree=tree, messages=[], will_retry=False)
    assert third.read_files == ("c.py",)
    assert third.modified_files == ("a.py", "b.py")
    assert render_file_list_block(third) is not None


def test_inheritance_reads_only_own_branch():
    """兄弟分支的清单不得借给本分支（只认自己的祖先链）。"""
    tree = _tree_with_messages(2)
    _compaction_entry(tree, "gen1", read_files=["shared.py"], modified_files=[])
    shared_leaf = tree.leaf_id

    # 分叉：另一条分支上写一个不属于本分支的清单。
    tree.append(
        MessageEntry(id="branch-msg", parent_id=shared_leaf, role="user", content="分叉")
    )
    _compaction_entry(tree, "sibling", read_files=["sibling.py"], modified_files=[])

    # 回到共享节点再延伸本分支。
    tree.append(MessageEntry(id="own-msg", parent_id=shared_leaf, role="user", content="本分支"))

    inputs = inherit_compaction_prompt_inputs(tree=tree, messages=[], will_retry=False)
    assert inputs.read_files == ("shared.py",)


def test_continuation_phrase_dispatches_on_will_retry():
    """自动续跑用指令式，手动压缩用陈述式——两种语气不得混用。"""
    retry = build_continuation_phrase(will_retry=True)
    manual = build_continuation_phrase(will_retry=False)

    assert retry != manual
    assert "继续" in retry
    assert "背景" in manual


# ═══════════════ 11. 纯截断回退（验收 28：摘要被拒 ≠ 可以继续超预算）═══════════════
#
# 摘要被拒时原历史保持不变，但它仍然超预算——下一轮会撞同一堵墙。回退必须是
# 真的砍短历史（复用 ``truncate_head_for_ptl_retry`` 的整轮丢弃），不是伪造一份
# 摘要，也不是把拒绝当成功。这里全部走真实链路：真 SummaryEngine 门禁、真
# HistoryCompactor、真指标注册表，只把「provider 返回什么」换成脚本。

_TRUNCATION_BUDGET = 16_000


class _ScriptedSummarizer:
    """按脚本返回 provider 侧摘要响应；记录调用次数以断言「拒绝后不重试」。"""

    def __init__(self, *, stop_reason: str | None = None, hang: bool = False) -> None:
        self._stop_reason = stop_reason
        self._hang = hang
        self.calls = 0

    async def __call__(
        self,
        payload: list[dict],
        *,
        model: str | None = None,
        max_tokens: int | None = None,
        cache_retention: str = "none",
    ) -> SummaryResponse:
        self.calls += 1
        if self._hang:
            # 真超时：由 with_safety_timeout 的 asyncio.wait 取消，不是抛假异常。
            await asyncio.sleep(30)
        return SummaryResponse(
            text="<summary>只有前半段，后面被 max_tokens 截断",
            stop_reason=self._stop_reason,
            tool_calls=(),
        )


def _real_compactor(
    summarizer: _ScriptedSummarizer, *, timeout_s: float = 5.0
) -> tuple[HistoryCompactor, _ScriptedSummarizer]:
    compactor = HistoryCompactor(
        summary_engine=SummaryEngine(
            summarize=summarizer,
            compaction_timeout_s=timeout_s,
            # 单阶段：分块预算由 compact() 的 keep_recent 派生，
            # 调用处给足够大的 keep_recent 即可，见下方各用例。
        ),
    )
    return compactor, summarizer


def _tree_with_tool_rounds(rounds: int = 4) -> SessionTree:
    """每轮 = user + assistant(tool_use) + tool(tool_result)。

    体积刻意做到万级 token：``truncate_head_for_ptl_retry`` 有
    ``ptl_min_keep_tokens``（默认 6400）的下限，几百 token 的玩具夹具会被下限
    挡住，测出来的是下限而不是回退逻辑。
    """
    filler = "填充内容"
    tree = SessionTree(header=SessionHeader(id="sess-trunc", workspace_id="ws", agent_id="ag"))
    for i in range(rounds):
        tree.append(
            MessageEntry(
                id=f"u{i}",
                parent_id=tree.leaf_id,
                role="user",
                content=f"第 {i} 个问题 " + filler * 900,
            )
        )
        tree.append(
            MessageEntry(
                id=f"a{i}",
                parent_id=tree.leaf_id,
                role="assistant",
                content=f"第 {i} 次回答 " + filler * 400,
                tool_calls=[
                    {
                        "id": f"call-{i}",
                        "type": "function",
                        "function": {"name": "read", "arguments": "{}"},
                    }
                ],
            )
        )
        tree.append(
            MessageEntry(
                id=f"t{i}",
                parent_id=tree.leaf_id,
                role="tool",
                content=f"第 {i} 份工具结果 " + filler * 900,
                tool_call_id=f"call-{i}",
            )
        )
    return tree


def _assert_tool_pairs_intact(messages: list[dict]) -> None:
    """tool_use / tool_result 必须成对：断了下一轮请求就被 provider 直接拒。"""
    declared: list[str] = []
    answers: list[str] = []
    for message in messages:
        for call in message.get("tool_calls") or ():
            declared.append(str(call.get("id")))
        if message.get("role") == "tool":
            answers.append(str(message.get("tool_call_id")))
    assert declared, "夹具里必须真的存在工具调用，否则这条断言没有意义"
    assert sorted(declared) == sorted(answers), (
        f"工具配对被截断拆开：declared={declared} answers={answers}"
    )


def _summary_rejected_metric() -> float:
    from prismclaw.engine.foundation.metrics import snapshot

    return snapshot()["counters"].get("compaction.summary_rejected{reason=length}", 0.0)


def _compaction_entries(tree: SessionTree) -> list[CompactionEntry]:
    return [entry for entry in tree.get_branch() if isinstance(entry, CompactionEntry)]


async def test_rejected_summary_falls_back_to_pure_truncation() -> None:
    """length 拒绝 → 按 token 缺口砍头：≤预算、无摘要、条目标记为回退、指标落账。"""
    from prismclaw.engine.compression.compaction import estimate_messages_tokens
    from prismclaw.schema.session.projection import MessageProjector

    tree = _tree_with_tool_rounds()
    messages = _messages(tree)
    assert estimate_messages_tokens(messages) > _TRUNCATION_BUDGET
    compactor, summarizer = _real_compactor(_ScriptedSummarizer(stop_reason="length"))
    metric_before = _summary_rejected_metric()

    outcome = await _run_try_compaction(
        compactor=compactor,
        tree=tree,
        messages=messages,
        history_budget=_TRUNCATION_BUDGET,
    )

    # 1. 回退是成功结果，但不是压缩成功：没有摘要可挂。
    assert outcome.ok is True
    assert outcome.compacted is True
    assert outcome.result is not None
    assert outcome.result.summary is None

    # 2. 投影出来的历史真的变短了，且落回预算之内。
    projected = MessageProjector(tree).build_runtime_messages()
    assert len(projected) < len(messages)
    assert estimate_messages_tokens(projected) <= _TRUNCATION_BUDGET

    # 3. 树上只有一条 CompactionEntry，明确标成截断回退，且不带摘要文本。
    entries = _compaction_entries(tree)
    assert len(entries) == 1
    fallback = entries[0]
    assert fallback.summary == ""
    assert fallback.details["fallback"] == "truncate"
    assert fallback.details["reason_code"] == "compacted"
    assert fallback.details["rejection"] == "length"
    assert fallback.details["tokens_after"] < fallback.details["tokens_before"]
    # 回退没有摘要，也就没有续接语：给空摘要配一句「继续完成任务」会让模型
    # 以为自己收到了一份摘要。
    assert "continuation" not in fallback.details

    # 4. 不挂空摘要，但要挂截断提示：首次压缩就被拒，树上一份摘要都没有，
    #    「早期对话被砍掉了」这个真相只能由回退条目自己说。
    meta = MessageProjector(tree).build_runtime_meta_messages()
    assert len(meta) == 1
    assert meta[0].entry_id == fallback.id

    # 5. 指标记的是拒绝本身（reason=length），且拒绝后不再重试摘要。
    assert _summary_rejected_metric() - metric_before == 1.0
    assert summarizer.calls == 1, "摘要被拒是结论，重试只会再拿一份半截文本"

    # 6. 配对不变量：这条最重要，断了下一轮直接 API 报错。
    _assert_tool_pairs_intact(projected)


async def test_timeout_does_not_truncate_history() -> None:
    """超时是暂时性故障，不砍历史：下一轮重试可能就成功了。"""
    from prismclaw.engine.compression.compaction import estimate_messages_tokens
    from prismclaw.schema.session.projection import MessageProjector

    tree = _tree_with_tool_rounds()
    messages = _messages(tree)
    tokens_before = estimate_messages_tokens(messages)
    leaf_before = tree.leaf_id
    compactor, summarizer = _real_compactor(_ScriptedSummarizer(hang=True), timeout_s=0.05)

    outcome = await _run_try_compaction(
        compactor=compactor,
        tree=tree,
        messages=messages,
        history_budget=_TRUNCATION_BUDGET,
    )

    assert outcome.ok is False
    assert outcome.compacted is False
    assert outcome.error_code == "timeout"
    # 历史原样：没有 CompactionEntry，投影长度与 token 都不变。
    assert _compaction_entries(tree) == []
    assert tree.leaf_id == leaf_before
    projected = MessageProjector(tree).build_runtime_messages()
    assert len(projected) == len(messages)
    assert estimate_messages_tokens(projected) == tokens_before
    # 超时仍按失败重试（≤ MAX_COMPACTION_RETRIES 次重试），不属于「拒绝」。
    assert summarizer.calls == 1 + MAX_COMPACTION_RETRIES


def test_truncation_entry_renders_cut_notice_after_older_summary() -> None:
    """截断条目没有摘要文本：一条空摘要会骗模型「我拿到了压缩上下文」。

    正确的组合是「上一代真摘要 + 本次截断提示」：摘要讲更早被归档的内容，
    提示讲刚刚被整段丢弃的内容。回退条目依旧不配续接语。
    """
    from prismclaw.schema.session.projection import MessageProjector

    tree = _tree_with_tool_rounds(rounds=2)
    _compaction_entry(tree, "gen1")
    tree.append(
        CompactionEntry(
            id="gen2-truncate",
            parent_id=tree.leaf_id,
            summary="",
            first_kept_entry_id="u1",
            tokens_before=999,
            details={"fallback": "truncate", "rejection": "length", "tokens_after": 300},
        )
    )

    meta = MessageProjector(tree).build_runtime_meta_messages()

    assert [reminder.entry_id for reminder in meta] == ["gen1", "gen2-truncate"]
    assert "某代摘要" in (meta[0].summary_text or "")
    assert "超出上下文窗口" in (meta[1].text or "")


async def test_successful_truncation_does_not_trip_the_breaker() -> None:
    """回退成功 = 超预算已被解决：连续失败必须归零。

    否则每被拒一次就欠一笔「失败」，三次拒绝后熔断器打开——恰好是长会话里
    压缩最需要工作的时刻，回退反而被自己触发的熔断挡在门外。
    """
    breaker = AutocompactBreaker(consecutive_failures=2)
    tree = _tree_with_tool_rounds()
    compactor, _summarizer = _real_compactor(_ScriptedSummarizer(stop_reason="length"))

    outcome = await _run_try_compaction(
        compactor=compactor,
        tree=tree,
        messages=_messages(tree),
        breaker=breaker,
        history_budget=_TRUNCATION_BUDGET,
    )

    assert outcome.ok is True
    assert breaker.get_consecutive_failures() == 0


# ═══════════════════ 12. 续接语落盘与分派（验收 31）═══════════════════════════════
#
# build_continuation_phrase 原本零调用点：压缩完模型拿到的还是原来那句摘要，不知道
# 自己是「重试中」还是「手动压缩后继续」。这里锁住「落盘 → 渲染」整条链，以及
# 指令式 / 陈述式互斥。


async def test_continuation_phrase_follows_will_retry() -> None:
    """will_retry=True 只发指令式，False 只发陈述式——两种语气不得混用。"""
    from prismclaw.schema.session.projection import MessageProjector

    for will_retry in (True, False):
        tree = _tree_with_messages(4)
        outcome = await _run_try_compaction(
            compactor=_FakeCompactor([_ok_result()]),
            tree=tree,
            messages=_messages(tree),
            will_retry=will_retry,
        )
        assert outcome.ok is True

        expected = build_continuation_phrase(will_retry=will_retry)
        other = build_continuation_phrase(will_retry=not will_retry)
        entry = _compaction_entries(tree)[0]
        # 落盘侧：文案随产物一起存 details（渲染层不能反向 import compression）。
        assert entry.details["continuation"] == expected
        # 渲染侧：接在摘要之后，且另一种语气一个字都不出现。
        rendered = MessageProjector(tree).build_runtime_meta_messages()[0].summary_text or ""
        assert expected in rendered
        assert other not in rendered
        assert "已完成压缩" in rendered


def test_continuation_renders_after_source_ref_note() -> None:
    """回读范围提示在前、续接语在后：模型先知道「摘要到哪」、「该干什么」。"""
    from prismclaw.schema.session.projection import MessageProjector

    continuation = build_continuation_phrase(will_retry=True)
    tree = _tree_with_messages(2)
    _compaction_entry(
        tree,
        "gen1",
        continuation=continuation,
        boundary={"source_head_entry_id": "m0", "source_tail_entry_id": "m1"},
    )

    rendered = MessageProjector(tree).build_runtime_meta_messages()[0].summary_text or ""

    assert "[SYSTEM NOTE:" in rendered
    assert rendered.index("[SYSTEM NOTE:") < rendered.index(continuation)
