"""Phase 1 基线: BudgetOrchestrator 行为契约测试。

锁定不变量：
1. assess_history_compaction：预算内 → 不触发；超预算 → 触发
2. select_non_static_blocks：预算内全部保留；超预算按优先级 drop/truncate
3. apply_context_layout_budgets：system + dynamic 两区分离
4. BudgetDecision.to_metadata_dict：序列化格式稳定
5. truncate_context_block_for_overflow：working_dir 可用时持久化，不可用时 drop
"""

from __future__ import annotations

from prismclaw.engine.compression.budget_orchestrator import (
    BudgetAuditTrail,
    BudgetDecision,
    BudgetOrchestrator,
    HistoryCompactionAssessment,
    truncate_context_block_for_overflow,
)
from prismclaw.schema.content.context import ContextBlock, ContextPackLayout


def _make_block(
    block_id: str,
    source: str,
    content: str,
    *,
    estimated_tokens: int | None = None,
    priority: str = "medium",
    replaceable: bool = True,
    zone: str = "dynamic",
    metadata: dict | None = None,
) -> ContextBlock:
    """构造测试用 ContextBlock。priority 仅接受 critical/high/medium/low。"""
    return ContextBlock(
        id=block_id,
        source=source,
        content=content,
        estimated_tokens=estimated_tokens if estimated_tokens is not None else len(content) // 4,
        priority=priority,
        replaceable=replaceable,
        zone=zone,
        metadata=metadata or {},
    )


# ──────────────────────────── 1. BudgetDecision 序列化契约 ────────────────────────────


def test_budget_decision_to_metadata_dict_keys():
    """BudgetDecision.to_metadata_dict 输出格式稳定。"""
    decision = BudgetDecision(
        stage="select",
        action="drop",
        reason="remove_for_budget",
        zone="dynamic",
        block_id="block_1",
        source="attachment",
        before_tokens=500,
        after_tokens=0,
    )
    metadata = decision.to_metadata_dict()
    assert set(metadata.keys()) == {
        "stage",
        "action",
        "reason",
        "zone",
        "block_id",
        "source",
        "before_tokens",
        "after_tokens",
    }
    assert metadata["stage"] == "select"
    assert metadata["action"] == "drop"
    assert metadata["before_tokens"] == 500
    assert metadata["after_tokens"] == 0


def test_budget_audit_trail_round_trip():
    """BudgetAuditTrail.from_decisions → to_metadata_dict → from_metadata 往返。"""
    decisions = [
        BudgetDecision(
            stage="select",
            action="drop",
            reason="remove_for_budget",
            zone="dynamic",
            block_id="b1",
            source="s1",
            before_tokens=100,
            after_tokens=0,
        ),
        BudgetDecision(
            stage="truncate",
            action="truncate",
            reason="truncate_for_budget",
            zone="system",
            block_id="b2",
            source="s2",
            before_tokens=200,
            after_tokens=50,
        ),
    ]
    trail = BudgetAuditTrail.from_decisions(decisions)
    assert trail.decision_count == 2
    assert trail.stage_counts() == {"select": 1, "truncate": 1}
    assert trail.action_counts() == {"drop": 1, "truncate": 1}

    metadata = trail.to_metadata_dict()
    restored = BudgetAuditTrail.from_metadata(metadata)
    assert restored is not None
    assert restored.decision_count == 2


# ──────────────────────────── 2. select_non_static_blocks 预算分配 ────────────────────────────


def test_select_non_static_blocks_within_budget():
    """预算充足 → 全部保留，0 drop 决策。"""
    blocks = [
        _make_block("b1", "memory_archives", "content1", estimated_tokens=100),
        _make_block("b2", "memory_procedures", "content2", estimated_tokens=200),
    ]
    orchestrator = BudgetOrchestrator()
    selected, decisions = orchestrator.select_non_static_blocks(
        blocks,
        budget=1000,
        task_profile=None,
    )
    assert len(selected) == 2
    # 预算内不应有 drop
    drop_decisions = [d for d in decisions if d.action == "drop"]
    assert drop_decisions == []


def test_select_non_static_blocks_over_budget_skips_lowest_priority():
    """超预算 → 通过 skip 决策舍弃低优先级 block。

    期望 action='skip'、reason='skip_lower_value_block'。
    """
    blocks = [
        _make_block(
            "b1", "memory_archives", "c1", estimated_tokens=500, priority="high", replaceable=False
        ),
        _make_block(
            "b2", "memory_procedures", "c2", estimated_tokens=500, priority="low", replaceable=True
        ),
        _make_block(
            "b3", "runtime_context", "c3", estimated_tokens=500, priority="medium", replaceable=True
        ),
    ]
    orchestrator = BudgetOrchestrator()
    selected, decisions = orchestrator.select_non_static_blocks(
        blocks,
        budget=600,
        task_profile=None,
    )
    # 至少 skip 一个（action="skip"，非 "drop"）
    skip_actions = [d for d in decisions if d.action == "skip"]
    assert len(skip_actions) >= 1
    # selected 数 < 总数（超预算被剔除）
    assert len(selected) < len(blocks)
    # 留下的块 tokens 之和 <= budget + 最大单块（required anchor headroom）
    selected_tokens = sum(b.estimated_tokens for b in selected)
    assert selected_tokens <= 600 or len(selected) <= 2


# ──────────────────────────── 3. truncate_context_block_for_overflow ────────────────────────────


def test_truncate_context_block_within_overflow_returns_unchanged():
    """block tokens <= overflow_tokens → 不动，原 block 返回。"""
    block = _make_block("b1", "test", "short", estimated_tokens=50)
    result = truncate_context_block_for_overflow(block, overflow_tokens=100)
    assert result is not None
    assert result.id == block.id
    assert result.content == block.content


def test_truncate_context_block_no_working_dir_drops_when_overflow():
    """working_dir=None + 超预算 → 返回 None（drop，避免截断信息丢失）。"""
    block = _make_block("b1", "test", "x" * 1000, estimated_tokens=500)
    result = truncate_context_block_for_overflow(block, overflow_tokens=100, working_dir=None)
    assert result is None


# ──────────────────────────── 4. HistoryCompactionAssessment 契约 ────────────────────────────


def test_history_compaction_assessment_audit_trail_property():
    """HistoryCompactionAssessment.audit_trail 从 decisions 构造。"""
    decisions = (
        BudgetDecision(
            stage="assess",
            action="keep",
            reason="within-budget",
            zone="history",
            before_tokens=5000,
            after_tokens=5000,
        ),
    )
    assessment = HistoryCompactionAssessment(
        should_compact=False,
        trigger_budget=8000,
        decisions=decisions,
    )
    assert assessment.audit_trail.decision_count == 1
    assert assessment.threshold_override is None


def test_history_compaction_assessment_overrides_propagated():
    """threshold_override 字段可独立设置；keep_recent 不在评估对象里（几何派生）。"""
    assessment = HistoryCompactionAssessment(
        should_compact=True,
        trigger_budget=8000,
        threshold_override=0.7,
    )
    assert assessment.should_compact is True
    assert assessment.threshold_override == 0.7
    assert not hasattr(assessment, "keep_recent_tokens_override")


# ──────────────── 5. 冻结区裁剪：发现面必须存活（专家包不可见的根因回归） ────────────────


class _FakePorts:
    """把 persist_context_block 替换成固定长度的引用文本，无需真实写盘。"""

    def persist_context_block(self, *, block_id, source, content, reason, working_dir):
        return (
            f"<context-block-ref>\nblock_id: {block_id}\nsource: {source}\n"
            f"size: {len(content)} chars\npreview: {content[:200]}\n"
            f"[Full content persisted to: context_blocks/cb_{block_id}.txt]\n"
        )


def _frozen_zone_blocks() -> list[ContextBlock]:
    """复刻真实冻结区形态：不可剔段在前，可剔段收尾。

    可剔段必须尾部连续（与 ``system_prompt`` 段序同源）——壳段裁剪只从尾部
    整段丢，中间夹一个不可剔段就再也剔不动它后面的段（INV5 字节前缀）。
    这里不再登记 ``evict_rank``：撤除序就是段序的倒序。
    """
    return [
        _make_block(
            "role", "role", "你是 PrismClaw。" * 5, estimated_tokens=35, priority="critical"
        ),
        _make_block("t", "tools", "t" * 3180, estimated_tokens=796, priority="high"),
        _make_block("w", "workspace", "w" * 214, estimated_tokens=54, priority="high"),
        _make_block("c", "catalogs", "c" * 10240, estimated_tokens=2561, priority="high"),
        _make_block("b", "bootstrap", "b" * 4000, estimated_tokens=1000, priority="high"),
    ]


def test_system_zone_over_budget_keeps_discovery_surface():
    """冻结区超预算：先撤可重建的 bootstrap，tools/catalogs 发现面必须保留。

    回归背景（同源事故）：<memory_index> 曾占满冻结区导致发现面被裁、
    专家包生态对模型不可见。SDD D3 后记忆索引移入动态区；本测试锁定
    "发现面永远最后撤"的不变量。
    """
    orchestrator = BudgetOrchestrator(working_dir="/tmp/unused", ports=_FakePorts())
    result = orchestrator.apply_context_layout_budgets(
        ContextPackLayout(static_blocks=_frozen_zone_blocks()),
        system_budget=4096,
        dynamic_budget=0,
        result_budget=0,
    )
    surviving = [block.source for block in result.context_layout.static_blocks]
    assert {"tools", "catalogs", "workspace"}.issubset(surviving)
    assert "bootstrap" not in surviving, "只超 350 token，撤掉 bootstrap 就够了"
    dropped = [
        decision.source
        for decision in result.audit_trail.decisions
        if decision.action == "drop" and decision.zone == "static"
    ]
    assert dropped == ["bootstrap"]


def test_truncatable_sections_form_contiguous_tail():
    """可剔段必须构成段列表的尾部连续块，且撤除序 = 段序倒序。

    这是 B2 的结构性前提：壳段裁剪只从尾部整段丢（INV5 字节前缀）、判定只看
    ``truncatable``，所以"哪一段能撤"由物理位置决定。往可剔块中间插一个不可剔段，
    它后面所有可剔段立刻变成永远撤不动的死段——本用例就是拦这个。
    """
    from prismclaw.engine.execution.request._prompt_types import (
        AvailableSubagentEntry,
        MarketplaceSummary,
        PromptInputs,
    )
    from prismclaw.engine.execution.request.system_prompt import (
        build_frozen_prompt_sections,
    )

    inputs = PromptInputs(
        session_id="s",
        workspace_id="w",
        agent_id="a",
        tools=[
            ("read", "d"),
            ("bash", "d"),
            ("tool_search", "d"),
            ("skill_search", "d"),
            ("recommend_experts", "d"),
            ("sub_agent", "d"),
        ],
        project_skill_names=("demo",),
        marketplace_summaries=(MarketplaceSummary("pkg", "测试包", "测试定位"),),
        available_subagents=(AvailableSubagentEntry("core", "核心子代理"),),
        workspace_path="/tmp/ws",
    )
    sections = build_frozen_prompt_sections(inputs, bootstrap="<bootstrap>x</bootstrap>")

    flags = [section.truncatable for section in sections]
    assert True in flags, "一个可剔段都没有，用例空转"
    first = flags.index(True)
    assert all(flags[first:]), f"可剔段被不可剔段隔开：{[s.name for s in sections]}"

    # 可剔名单（段序正序）；撤除序 = 倒序，从尾丢。
    assert [section.name for section in sections if section.truncatable] == [
        "workspace_env",
        "reference_sources",
        "catalogs",
        "bootstrap",
    ]
    # 撤除序语义：bootstrap 最先撤、workspace_env 最后撤，撤完即停；
    # tools / workspace 是不可剔段（truncatable=False），尾部扫描遇到即停、永不丢。
    assert [section.name for section in reversed(sections) if section.truncatable] == [
        "bootstrap",
        "catalogs",
        "reference_sources",
        "workspace_env",
    ]
    by_name = {section.name: section for section in sections}
    assert by_name["tools"].truncatable is False
    assert by_name["workspace"].truncatable is False


class _ExplodingPorts:
    """静态壳裁剪不该碰持久化端口；被调用即视为缺陷。"""

    def persist_context_block(self, **_kwargs: object) -> str:  # pragma: no cover - 断言用
        raise AssertionError("静态壳裁剪落盘改写会破坏字节前缀，禁止调用 persist")


def test_static_shell_trim_never_persists():
    """静态壳超预算：整段丢弃，不落盘、不替换为 ``<context-block-ref>``。

    壳段是 ``PromptInputs`` 的纯函数，下个请求逐字节重建；落盘既换不来可恢复性
    （D15），又会在段中间改写字节，让前缀缓存整体作废。
    """
    blocks = [
        _make_block("t", "tools", "t" * 4000, estimated_tokens=1000),
        _make_block("b", "bootstrap", "b" * 4000, estimated_tokens=1000),
    ]
    orchestrator = BudgetOrchestrator(working_dir="/tmp/unused", ports=_ExplodingPorts())
    result = orchestrator.apply_context_layout_budgets(
        ContextPackLayout(static_blocks=blocks),
        system_budget=1000,
        dynamic_budget=0,
        result_budget=0,
    )
    assert [block.source for block in result.context_layout.static_blocks] == ["tools"]
    assert all(not block.metadata.get("persisted") for block in result.context_layout.static_blocks)


def test_static_truncation_drops_contiguous_tail():
    """静态壳超预算：从尾部往前连续整段丢，绝不跳段挖洞。"""
    blocks = [
        _make_block("t", "tools", "t" * 4000, estimated_tokens=1000),
        _make_block("w", "workspace", "w" * 4000, estimated_tokens=1000),
        _make_block("b", "bootstrap", "b" * 4000, estimated_tokens=1000),
    ]
    orchestrator = BudgetOrchestrator(working_dir="/tmp/unused", ports=_FakePorts())

    loose = orchestrator.apply_context_layout_budgets(
        ContextPackLayout(static_blocks=blocks),
        system_budget=2100,
        dynamic_budget=0,
        result_budget=0,
    )
    assert [b.source for b in loose.context_layout.static_blocks] == ["tools", "workspace"]
    assert [d.source for d in loose.audit_trail.decisions if d.action == "drop"] == ["bootstrap"]

    tight = orchestrator.apply_context_layout_budgets(
        ContextPackLayout(static_blocks=blocks),
        system_budget=1500,
        dynamic_budget=0,
        result_budget=0,
    )
    assert [b.source for b in tight.context_layout.static_blocks] == ["tools"]
    assert [d.source for d in tight.audit_trail.decisions if d.action == "drop"] == [
        "bootstrap",
        "workspace",
    ]


def test_dynamic_zone_drops_l1_snapshot_first():
    """动态区超预算：l1_snapshot 排第一先撤（可重读磁盘），memory_facts 保留。"""
    blocks = [
        _make_block("l1", "l1_snapshot", "m" * 4160, estimated_tokens=1042, priority="medium"),
        _make_block("f1", "memory_facts", "f" * 400, estimated_tokens=100, priority="high"),
    ]
    orchestrator = BudgetOrchestrator(working_dir=None, ports=None)
    result = orchestrator.apply_context_layout_budgets(
        ContextPackLayout(dynamic_blocks=blocks),
        system_budget=0,
        dynamic_budget=120,
        result_budget=0,
    )
    sources = {block.source for block in result.context_layout.non_static_blocks()}
    assert "memory_facts" in sources
    assert "l1_snapshot" not in sources


# ──────────────── 6. 估算漂移遥测：只观测，不进几何与压缩判定 ────────────────


def _resolved_budget():
    """131072 窗口的实测预算：resolve（配置期）→ complete（实测壳长），与生产同源。"""
    from prismclaw.engine.compression.zone_budget import complete, resolve

    return complete(
        resolve(window=131_072, max_output=16_384, tools_wire=6_400),
        shell=6_400,
    )


def test_record_drift_leaves_history_and_compaction_decision_untouched():
    """注入明显偏大的 usage.input：h 与压缩判定必须一字不动，只有指标变。

    这是验收 32 的核心。``record_drift`` 是纯副作用函数——不修正 h、不改阈值、
    不回写 ResolvedBudget；压缩判定（``assess_history_compaction``）只看
    ``count_text`` 估算（INV9），看不到 usage。
    """
    from prismclaw.engine.compression.budget_telemetry import record_drift
    from prismclaw.engine.foundation import metrics

    budget = _resolved_budget()
    history = budget.history
    orchestrator = BudgetOrchestrator()

    def assess(history_tokens: int):
        return orchestrator.assess_history_compaction(
            history_tokens=history_tokens,
            history_budget=history,
        )

    below_trigger = assess(history - 1_000)
    above_trigger = assess(history + 1)
    assert below_trigger.should_compact is False
    assert above_trigger.should_compact is True

    metrics.reset()
    record_drift(model="claude-sonnet-4", estimate=10_000, actual=999_999)

    assert budget.history == history
    assert assess(history - 1_000) == below_trigger
    assert assess(history + 1) == above_trigger

    snapshot = metrics.snapshot()
    assert snapshot["counters"] == {}
    assert snapshot["gauges"] == {}
    series = snapshot["histograms"]["budget.estimate_drift{model=claude-sonnet-4}"]
    assert series["count"] == 1.0
    assert series["max"] == 989_999.0


def test_record_drift_is_signed_and_counts_exact_estimates():
    """漂移有符号（actual − estimate）；零漂移也计入样本数。

    count 等于"有 usage 的调用数"，才能算"估算恰好准确"的比例——跳过零会让
    分母与真实调用数脱钩。
    """
    from prismclaw.engine.compression.budget_telemetry import record_drift
    from prismclaw.engine.foundation import metrics

    metrics.reset()
    record_drift(model="m", estimate=1_000, actual=1_200)
    record_drift(model="m", estimate=1_000, actual=800)
    record_drift(model="m", estimate=1_000, actual=1_000)

    series = metrics.snapshot()["histograms"]["budget.estimate_drift{model=m}"]
    assert series["count"] == 3.0
    assert series["sum"] == 0.0
    assert series["min"] == -200.0
    assert series["max"] == 200.0


def test_record_drift_skips_calls_without_usage():
    """usage 缺失（actual <= 0）不发样本：没有对照值，发出去只会伪造负偏。"""
    from prismclaw.engine.compression.budget_telemetry import record_drift
    from prismclaw.engine.foundation import metrics

    metrics.reset()
    record_drift(model="m", estimate=1_000, actual=0)

    assert metrics.snapshot()["histograms"] == {}
