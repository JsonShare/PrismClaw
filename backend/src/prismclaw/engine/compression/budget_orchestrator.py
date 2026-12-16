from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from prismclaw.engine.compression.ports import ContextRuntimePorts
from prismclaw.schema.content.context import ContextBlock, ContextPackLayout, TaskProfile
from prismclaw.schema.shared.utils import estimate_tokens

if TYPE_CHECKING:
    # 类型注解所需，runtime 不依赖 task_profile。
    from prismclaw.engine.task_profile.service import TaskCompactionPolicy

logger = logging.getLogger(__name__)

# ``ContextBlock.priority`` → 重要度（**越大越重要**）。这是全仓唯一一份映射：
# 选段排序取负（重要者靠前），剔除排序取正（不重要者先撤）。旧实现有两张语义
# 相反的字面表——选段表 ``critical=0``、剔除表 ``low=0``——同一个 ``critical``
# 在两处数值相反，改档位时要同时改两处并各自取反，属典型一符两义。
_PRIORITY_IMPORTANCE: dict[str, int] = {
    "low": 0,
    "medium": 1,
    "high": 2,
    "critical": 3,
}
_PRIORITY_IMPORTANCE_DEFAULT = 1
"""未知优先级按 medium 兜底：既不偏袒也不打压（等价旧两表各自的 medium 默认值）。"""

# 动态区超预算时的裁剪顺序（越靠前越先被持久化/丢弃）。
# 注意：动态区的 ``priority`` 同时服务预清理与归档特殊处理等多处语义，
# 与静态壳的"尾部连续剔除"不是同一机制，故保持名单式排序不变。
DYNAMIC_TRUNCATION_PRIORITY = [
    # l1_snapshot 是索引面（已在渲染时按行数与 token 上限截断），条目正文随时
    # 可用 memory search 取回；动态区吃紧时先撤它，代价最低。
    "l1_snapshot",
    "hooks_prepend",
    "hooks_append",
    "memory_archives",
    "memory_procedures",
    "attachment_guidance",
    "memory_facts",
    "runtime_context",
]


def truncate_context_block_for_overflow(
    block: ContextBlock,
    *,
    overflow_tokens: int,
    working_dir: str | Path | None = None,
    ports: ContextRuntimePorts | None = None,
) -> ContextBlock | None:
    """逐级披露模式：persist → drop。

    当上下文块超出预算时，将完整内容持久化到磁盘并替换为引用，
    模型可通过 Read 工具按需查阅。仅当持久化不可用时才完全丢弃。

    信息零丢失：永远不做部分截断（截断会丢失信息且无法恢复），
    而是通过持久化 + 引用实现"完整内容离线、摘要在线"的逐级披露。

    ports 注入 persist_context_block，避免反向 import。
    ports=None 时跳过持久化直接丢弃。
    """
    content_tokens = estimate_tokens(block.content)
    if content_tokens <= overflow_tokens:
        # Not actually overflowing — no action needed
        return block

    # Path 1: 持久化优先 —— 将完整内容写入磁盘，原位替换为引用
    if working_dir is not None and ports is not None:
        persisted_ref = ports.persist_context_block(
            block_id=block.id,
            source=block.source,
            content=block.content,
            reason="budget_overflow",
            working_dir=working_dir,
        )
        if persisted_ref is not None:
            logger.info(
                "budget_overflow: persisted context block %s (id=%s) → reference",
                block.source,
                block.id,
            )
            return block.model_copy(
                update={
                    "content": persisted_ref,
                    "estimated_tokens": estimate_tokens(persisted_ref),
                    "metadata": {
                        **dict(block.metadata),
                        "persisted": True,
                    },
                }
            )

    # Path 2: 持久化失败 —— 完全丢弃但记录元信息
    logger.warning(
        "budget_overflow: context block %s (id=%s) dropped (persist unavailable, "
        "refusing to truncate — truncation loses information irrecoverably)",
        block.source,
        block.id,
    )
    return None


@dataclass(frozen=True)
class BudgetDecision:
    stage: str
    action: str
    reason: str
    zone: str
    block_id: str | None = None
    source: str | None = None
    before_tokens: int = 0
    after_tokens: int = 0

    def to_metadata_dict(self) -> dict[str, object]:
        return {
            "stage": self.stage,
            "action": self.action,
            "reason": self.reason,
            "zone": self.zone,
            "block_id": self.block_id,
            "source": self.source,
            "before_tokens": self.before_tokens,
            "after_tokens": self.after_tokens,
        }


@dataclass
class BudgetAuditTrail:
    decisions: list[BudgetDecision] = field(default_factory=list)

    @classmethod
    def from_decisions(
        cls, decisions: list[BudgetDecision] | tuple[BudgetDecision, ...]
    ) -> BudgetAuditTrail:
        return cls(decisions=list(decisions))

    @property
    def decision_count(self) -> int:
        return len(self.decisions)

    def stage_counts(self) -> dict[str, int]:
        return _count_by(self.decisions, key=lambda decision: decision.stage)

    def action_counts(self) -> dict[str, int]:
        return _count_by(self.decisions, key=lambda decision: decision.action)

    def reason_counts(self) -> dict[str, int]:
        return _count_by(self.decisions, key=lambda decision: decision.reason)

    def to_metadata_dict(self) -> dict[str, object]:
        return {
            "decision_count": self.decision_count,
            "stage_counts": self.stage_counts(),
            "action_counts": self.action_counts(),
            "reason_counts": self.reason_counts(),
            "decisions": [decision.to_metadata_dict() for decision in self.decisions],
        }

    @classmethod
    def from_metadata(cls, data: dict[str, object] | None) -> BudgetAuditTrail | None:
        if not isinstance(data, dict):
            return None
        raw_decisions = data.get("decisions")
        if not isinstance(raw_decisions, list):
            return None
        decisions: list[BudgetDecision] = []
        for item in raw_decisions:
            if not isinstance(item, dict):
                continue
            stage = item.get("stage")
            action = item.get("action")
            reason = item.get("reason")
            zone = item.get("zone")
            if (
                not isinstance(stage, str)
                or not stage
                or not isinstance(action, str)
                or not action
                or not isinstance(reason, str)
                or not reason
                or not isinstance(zone, str)
                or not zone
            ):
                continue
            decisions.append(
                BudgetDecision(
                    stage=stage,
                    action=action,
                    reason=reason,
                    zone=zone,
                    block_id=item.get("block_id")
                    if isinstance(item.get("block_id"), str)
                    else None,
                    source=item.get("source") if isinstance(item.get("source"), str) else None,
                    before_tokens=_coerce_non_negative_int(item.get("before_tokens")),
                    after_tokens=_coerce_non_negative_int(item.get("after_tokens")),
                )
            )
        return cls(decisions=decisions)


@dataclass
class BudgetApplicationResult:
    context_layout: ContextPackLayout
    audit_trail: BudgetAuditTrail = field(default_factory=BudgetAuditTrail)

    @property
    def decisions(self) -> list[BudgetDecision]:
        return self.audit_trail.decisions


@dataclass(frozen=True)
class HistoryCompactionAssessment:
    should_compact: bool
    trigger_budget: int
    threshold_override: float | None = None
    decisions: tuple[BudgetDecision, ...] = ()
    # 实测上轮 usage.input_tokens 与估算 history_tokens 的取大者——观测字段，
    # 不参与 should_compact 的现有判定（absolute 原逻辑不变）。
    total_input_tokens: int | None = None

    @property
    def audit_trail(self) -> BudgetAuditTrail:
        return BudgetAuditTrail.from_decisions(self.decisions)


class BudgetOrchestrator:
    def __init__(
        self,
        *,
        working_dir: str | Path | None = None,
        ports: ContextRuntimePorts | None = None,
    ) -> None:
        self._working_dir = working_dir
        self._ports = ports

    def select_non_static_blocks(
        self,
        blocks: list[ContextBlock],
        *,
        budget: int,
        task_profile: TaskProfile | None,
        zone: str = "dynamic",
    ) -> tuple[list[ContextBlock], list[BudgetDecision]]:
        if not blocks:
            return [], []
        total = sum(block.estimated_tokens for block in blocks)
        if budget <= 0 or total <= budget:
            return list(blocks), [
                BudgetDecision(
                    stage="context_value_selection",
                    action="keep",
                    reason="within_budget",
                    zone=zone,
                    before_tokens=total,
                    after_tokens=total,
                )
            ]

        decisions: list[BudgetDecision] = []
        required = [block for block in blocks if _is_required_state_anchor(block)]
        optional = [block for block in blocks if not _is_required_state_anchor(block)]
        selected = list(required)
        selected_ids = {block.id for block in selected}
        selected_tokens = sum(block.estimated_tokens for block in selected)

        for block in required:
            decisions.append(
                BudgetDecision(
                    stage="context_value_selection",
                    action="keep",
                    reason="required_state_anchor",
                    zone=zone,
                    block_id=block.id,
                    source=block.source,
                    before_tokens=block.estimated_tokens,
                    after_tokens=block.estimated_tokens,
                )
            )

        ranked_optional = sorted(
            optional,
            key=lambda block: _context_selection_sort_key(block, task_profile),
        )
        for block in ranked_optional:
            next_tokens = selected_tokens + block.estimated_tokens
            if next_tokens <= budget:
                selected.append(block)
                selected_ids.add(block.id)
                selected_tokens = next_tokens
                decisions.append(
                    BudgetDecision(
                        stage="context_value_selection",
                        action="keep",
                        reason="selected_by_value",
                        zone=zone,
                        block_id=block.id,
                        source=block.source,
                        before_tokens=block.estimated_tokens,
                        after_tokens=block.estimated_tokens,
                    )
                )
                continue
            decisions.append(
                BudgetDecision(
                    stage="context_value_selection",
                    action="skip",
                    reason="skip_lower_value_block",
                    zone=zone,
                    block_id=block.id,
                    source=block.source,
                    before_tokens=block.estimated_tokens,
                    after_tokens=0,
                )
            )

        if selected_tokens > budget:
            decisions.append(
                BudgetDecision(
                    stage="context_value_selection",
                    action="keep",
                    reason="over_budget_required_state_headroom",
                    zone=zone,
                    before_tokens=total,
                    after_tokens=selected_tokens,
                )
            )
        elif len(selected_ids) != len(blocks):
            decisions.append(
                BudgetDecision(
                    stage="context_value_selection",
                    action="keep",
                    reason="reduced_by_value",
                    zone=zone,
                    before_tokens=total,
                    after_tokens=selected_tokens,
                )
            )
        return selected, decisions

    def apply_context_layout_budgets(
        self,
        plan: ContextPackLayout,
        *,
        system_budget: int,
        dynamic_budget: int,
        result_budget: int | None = None,
    ) -> BudgetApplicationResult:
        # 缺陷3修复：硬隔离静态与动态预算池
        # 静态池 (static_blocks) 只受 system_budget 约束，绝对不参与动态裁剪竞争
        # 动态池 (dynamic_blocks/result_blocks) 受 dynamic_budget 约束

        # 1. 处理静态池 (严格硬隔离)
        # 静态池不接受 working_dir / ports：壳段裁剪只整段丢尾部，从不落盘改写
        # （改写会破坏字节前缀，见 _apply_static_shell_budget）。
        static_blocks, static_decisions = _apply_static_shell_budget(
            plan.static_blocks,
            budget=system_budget,
            zone="static",
            stage="system_budget",
        )

        # 2. 处理动态池与结果池 (独立竞争，结果池受独立 result_budget 约束)
        non_static_blocks, dynamic_decisions = self.apply_dynamic_budget(
            plan.non_static_blocks(),
            budget=dynamic_budget,
            zone="dynamic",
            result_budget=result_budget,
        )

        trimmed_plan = ContextPackLayout(static_blocks=static_blocks)
        trimmed_plan.replace_non_static_blocks(non_static_blocks)
        return BudgetApplicationResult(
            context_layout=trimmed_plan,
            audit_trail=BudgetAuditTrail(decisions=[*static_decisions, *dynamic_decisions]),
        )

    def apply_dynamic_budget(
        self,
        blocks: list[ContextBlock],
        *,
        budget: int,
        zone: str = "dynamic",
        result_budget: int | None = None,
    ) -> tuple[list[ContextBlock], list[BudgetDecision]]:
        decisions: list[BudgetDecision] = []
        current_blocks = list(blocks)

        result_blocks = [block for block in current_blocks if block.zone == "result"]
        if result_blocks:
            effective_result_budget = max(0, min(budget, result_budget or budget))
            enforced_result_blocks, result_decisions = _apply_priority_budget(
                result_blocks,
                budget=effective_result_budget,
                zone=zone,
                stage="result_budget",
                truncation_priority=DYNAMIC_TRUNCATION_PRIORITY,
                working_dir=self._working_dir,
                ports=self._ports,
            )
            normalized_result_decisions = [
                decision
                if not (
                    decision.stage == "result_budget"
                    and decision.action == "keep"
                    and decision.reason == "within_budget"
                )
                else BudgetDecision(
                    stage=decision.stage,
                    action=decision.action,
                    reason="result_compaction_applied_upstream",
                    zone=decision.zone,
                    block_id=decision.block_id,
                    source=decision.source,
                    before_tokens=decision.before_tokens,
                    after_tokens=decision.after_tokens,
                )
                for decision in result_decisions
            ]
            non_result_blocks = [block for block in current_blocks if block.zone != "result"]
            current_blocks = [*non_result_blocks, *enforced_result_blocks]
            decisions.extend(normalized_result_decisions)

        total_after_result = sum(block.estimated_tokens for block in current_blocks)
        if total_after_result <= budget:
            decisions.append(
                BudgetDecision(
                    stage="dynamic_budget",
                    action="keep",
                    reason="within_budget_after_result_budget"
                    if result_blocks
                    else "within_budget",
                    zone=zone,
                    before_tokens=total_after_result,
                    after_tokens=total_after_result,
                )
            )
            return current_blocks, decisions

        result: list[ContextBlock | None] = list(current_blocks)
        overflow = total_after_result - budget

        overflow = _drop_low_priority_volatile_blocks(
            result,
            overflow=overflow,
            zone=zone,
            decisions=decisions,
        )
        overflow = _trim_low_value_memory_archives(
            result,
            overflow=overflow,
            zone=zone,
            decisions=decisions,
            working_dir=self._working_dir,
            ports=self._ports,
        )

        remaining = [block for block in result if block is not None]
        remaining_blocks, final_decisions = _apply_priority_budget(
            remaining,
            budget=budget,
            zone=zone,
            stage="dynamic_budget",
            truncation_priority=DYNAMIC_TRUNCATION_PRIORITY,
            working_dir=self._working_dir,
            ports=self._ports,
        )
        decisions.extend(final_decisions)
        return remaining_blocks, decisions

    def assess_history_compaction(
        self,
        *,
        history_tokens: int,
        history_budget: int,
        compaction_policy: TaskCompactionPolicy | None = None,
        last_prompt_tokens: int | None = None,
    ) -> HistoryCompactionAssessment:
        threshold_override = None
        if compaction_policy is not None:
            threshold_override = compaction_policy.threshold_override

        # last_usage 作为 total_input 的上限来源之一：真实上轮 input 与历史
        # 估算取大。
        total_input = max(int(history_tokens), int(last_prompt_tokens or 0))

        trigger_budget = history_budget
        if compaction_policy is not None:
            trigger_budget = compaction_policy.pretrim_trigger_tokens or history_budget
        should_compact = history_budget > 0 and history_tokens > trigger_budget

        reason = "history_over_trigger" if should_compact else "history_within_budget"
        return HistoryCompactionAssessment(
            should_compact=should_compact,
            trigger_budget=trigger_budget,
            threshold_override=threshold_override,
            total_input_tokens=total_input,
            decisions=(
                BudgetDecision(
                    stage="history_budget",
                    action="compact_history" if should_compact else "keep",
                    reason=reason,
                    zone="history",
                    before_tokens=history_tokens,
                    after_tokens=history_tokens,
                ),
            ),
        )


def _count_by(
    decisions: list[BudgetDecision], *, key: Callable[[BudgetDecision], str]
) -> dict[str, int]:
    counts: dict[str, int] = {}
    for decision in decisions:
        bucket = str(key(decision))
        counts[bucket] = counts.get(bucket, 0) + 1
    return counts


def merge_budget_audit_trails(*trails: BudgetAuditTrail | None) -> BudgetAuditTrail:
    merged: list[BudgetDecision] = []
    for trail in trails:
        if trail is None:
            continue
        merged.extend(trail.decisions)
    return BudgetAuditTrail(decisions=merged)


def load_budget_audit_trail(metadata: dict[str, Any] | None) -> BudgetAuditTrail | None:
    if not isinstance(metadata, dict):
        return None
    raw_audit = metadata.get("budget_audit")
    if not isinstance(raw_audit, dict):
        return None
    return BudgetAuditTrail.from_metadata(raw_audit)


def _coerce_non_negative_int(value: object) -> int:
    return value if isinstance(value, int) and value >= 0 else 0


def _is_required_state_anchor(block: ContextBlock) -> bool:
    if block.source in {"session_state", "history_compaction", "extra_system"}:
        return True
    if block.priority == "critical":
        return True
    return bool(block.metadata.get("required_state_anchor"))


def _has_operational_state(block: ContextBlock) -> bool:
    payload = block.state_payload
    if not isinstance(payload, dict):
        return False
    for key in ("primary_goal", "constraints", "decisions", "open_questions"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return True
        if isinstance(value, list) and value:
            return True
    return False


def _context_value_category(block: ContextBlock, task_profile: TaskProfile | None) -> int:
    """动态块的价值档（**数值越小越先被保留**），选段排序的第一关键字。

    五档语义（不要按 priority 理解，priority 是第二关键字）：
    - 0 状态锚点：任务状态机本体，丢了就接不上活。
    - 1 操作面：作业状态、附件/运行时提示、以及 task_profile 要求的接地或工具面。
    - 2 强相关：工具偏好下的记忆流程、接地要求下的记忆事实、high 优先级块。
    - 3 弱相关：归档记忆、medium 优先级块。
    - 4 其余：无信号可依，最后才留。
    """
    prefers_tooling = bool(task_profile.prefers_tooling) if task_profile is not None else False
    requires_grounding = (
        bool(task_profile.requires_grounding) if task_profile is not None else False
    )
    if _is_required_state_anchor(block):
        return 0
    if _has_operational_state(block):
        return 1
    if block.source in {"attachment_guidance", "runtime_context"}:
        return 1
    if block.zone == "history" and requires_grounding:
        return 1
    if block.zone == "result" and prefers_tooling:
        return 1
    if block.source == "memory_procedures":
        return 1 if prefers_tooling else 2
    if block.source == "memory_facts":
        return 1 if requires_grounding else 2
    if block.source == "memory_archives":
        return 3
    if block.priority == "high":
        return 2
    if block.priority == "medium":
        return 3
    return 4


def _context_selection_sort_key(
    block: ContextBlock,
    task_profile: TaskProfile | None,
) -> tuple[int, int, int, int, int]:
    return (
        _context_value_category(block, task_profile),
        0 if block.metadata.get("grounding_required") else 1,
        # 取负：选段要重要度高的排前面，而 _PRIORITY_IMPORTANCE 是「越大越重要」。
        -_PRIORITY_IMPORTANCE.get(block.priority, _PRIORITY_IMPORTANCE_DEFAULT),
        0 if not block.replaceable else 1,
        block.estimated_tokens,
    )


def _drop_low_priority_volatile_blocks(
    blocks: list[ContextBlock | None],
    *,
    overflow: int,
    zone: str,
    decisions: list[BudgetDecision],
) -> int:
    candidates = [
        (idx, block)
        for idx, block in enumerate(blocks)
        if block is not None
        and block.priority == "low"
        and block.stability == "volatile"
        and block.source != "memory_archives"
    ]
    candidates.sort(key=lambda item: (0 if item[1].replaceable else 1, item[0]))
    for idx, block in candidates:
        if overflow <= 0:
            break
        if block.estimated_tokens <= 0:
            continue
        blocks[idx] = None
        overflow -= block.estimated_tokens
        decisions.append(
            BudgetDecision(
                stage="dynamic_budget",
                action="drop",
                reason="drop_low_priority_volatile",
                zone=zone,
                block_id=block.id,
                source=block.source,
                before_tokens=block.estimated_tokens,
                after_tokens=0,
            )
        )
    return overflow


def _trim_low_value_memory_archives(
    blocks: list[ContextBlock | None],
    *,
    overflow: int,
    zone: str,
    decisions: list[BudgetDecision],
    working_dir: str | Path | None = None,
    ports: ContextRuntimePorts | None = None,
) -> int:
    candidates = [
        (idx, block)
        for idx, block in enumerate(blocks)
        if block is not None
        and block.source == "memory_archives"
        and block.priority in {"low", "medium"}
        and block.truncatable
    ]
    for idx, block in candidates:
        if overflow <= 0:
            break
        if block.estimated_tokens <= overflow:
            blocks[idx] = None
            overflow -= block.estimated_tokens
            decisions.append(
                BudgetDecision(
                    stage="dynamic_budget",
                    action="drop",
                    reason="trim_low_value_memory_archives",
                    zone=zone,
                    block_id=block.id,
                    source=block.source,
                    before_tokens=block.estimated_tokens,
                    after_tokens=0,
                )
            )
            continue

        truncated = truncate_context_block_for_overflow(
            block, overflow_tokens=overflow, working_dir=working_dir, ports=ports
        )
        if truncated is None:
            blocks[idx] = None
            overflow -= block.estimated_tokens
            decisions.append(
                BudgetDecision(
                    stage="dynamic_budget",
                    action="drop",
                    reason="trim_low_value_memory_archives",
                    zone=zone,
                    block_id=block.id,
                    source=block.source,
                    before_tokens=block.estimated_tokens,
                    after_tokens=0,
                )
            )
            continue

        blocks[idx] = truncated
        decisions.append(
            BudgetDecision(
                stage="dynamic_budget",
                action="truncate",
                reason="trim_low_value_memory_archives",
                zone=zone,
                block_id=block.id,
                source=block.source,
                before_tokens=block.estimated_tokens,
                after_tokens=truncated.estimated_tokens,
            )
        )
        overflow = 0
    return overflow


def _keep_all_decision(*, stage: str, zone: str, total: int) -> list[BudgetDecision]:
    return [
        BudgetDecision(
            stage=stage,
            action="keep",
            reason="within_budget",
            zone=zone,
            before_tokens=total,
            after_tokens=total,
        )
    ]


def _still_over_decision(
    *, stage: str, zone: str, before: int, after: int
) -> BudgetDecision:
    return BudgetDecision(
        stage=stage,
        action="keep",
        reason="still_over_budget_non_truncatable",
        zone=zone,
        before_tokens=before,
        after_tokens=after,
    )


def _apply_static_shell_budget(
    blocks: list[ContextBlock],
    *,
    budget: int,
    zone: str,
    stage: str,
) -> tuple[list[ContextBlock], list[BudgetDecision]]:
    """静态壳裁剪：**只从尾部连续整段丢弃**。

    「字节前缀」是硬约束（INV5 / 验收 13）：壳一旦在中间挖洞，就不再是上一次
    全壳的前缀，provider 的前缀缓存从洞起全部作废。因此这里不按重要性挑"最可弃
    的那一段"，而是从尾往前逐段丢、遇到第一个不可剔段立即停——**可剔段必须在
    布局上构成尾部连续块**，这条由 ``system_prompt`` 的段序保证，并被
    ``test_frozen_prompt_contract.test_truncatable_sections_form_contiguous_tail``
    钉死。段自带 ``evict_rank`` 的旧机制已删除：名次与物理位置不一致时，它只能
    撒一个代码兑现不了的谎（tools/workspace 被夹在不可剔段之间，说"可撤"却撤不
    了，只能靠挖洞硬撤，正是缓存前缀作废的根因）。

    这里也**不做**"持久化为磁盘引用"：引用文本会原位替换段内容，同样破坏前缀；
    而静态段内容是 ``PromptInputs`` 的纯函数，下个请求逐字节重建（D15 可逆性靠
    重建而非靠落盘），落盘换不来任何可恢复性。
    """
    total = sum(block.estimated_tokens for block in blocks)
    if total <= budget:
        return list(blocks), _keep_all_decision(stage=stage, zone=zone, total=total)

    overflow = total - budget
    result: list[ContextBlock | None] = list(blocks)
    decisions: list[BudgetDecision] = []

    for idx in range(len(result) - 1, -1, -1):
        block = result[idx]
        if block is None:
            continue
        if not block.truncatable or _is_required_state_anchor(block):
            break
        overflow -= block.estimated_tokens
        result[idx] = None
        decisions.append(
            BudgetDecision(
                stage=stage,
                action="drop",
                reason="trim_shell_tail",
                zone=zone,
                block_id=block.id,
                source=block.source,
                before_tokens=block.estimated_tokens,
                after_tokens=0,
            )
        )
        logger.warning(
            "budget_overflow: static section %s (id=%s) dropped (tail trim, prefix-safe)",
            block.source,
            block.id,
        )
        if overflow <= 0:
            break

    if overflow > 0:
        decisions.append(
            _still_over_decision(
                stage=stage,
                zone=zone,
                before=total,
                after=sum(block.estimated_tokens for block in result if block is not None),
            )
        )
    return [block for block in result if block is not None and block.content], decisions


def _apply_priority_budget(
    blocks: list[ContextBlock],
    *,
    budget: int,
    zone: str,
    stage: str,
    truncation_priority: list[str] | None = None,
    working_dir: str | Path | None = None,
    ports: ContextRuntimePorts | None = None,
) -> tuple[list[ContextBlock], list[BudgetDecision]]:
    """结果区 / 动态区裁剪：按信息价值排序，逐块 persist 或丢弃。

    这块不追求字节前缀：结果区内容是本轮新增的，``<context-block-ref>`` 落盘
    引用是设计内的降级形态（信息零丢失优先于缓存命中）。
    """
    total = sum(block.estimated_tokens for block in blocks)
    if total <= budget:
        return list(blocks), _keep_all_decision(stage=stage, zone=zone, total=total)

    overflow = total - budget
    result: list[ContextBlock | None] = list(blocks)
    decisions: list[BudgetDecision] = []
    named_priority_index = {name: idx for idx, name in enumerate(truncation_priority or ())}

    candidates = [
        (idx, block)
        for idx, block in enumerate(result)
        if block is not None and block.truncatable and not _is_required_state_anchor(block)
    ]
    candidates.sort(
        key=lambda item: (
            _PRIORITY_IMPORTANCE.get(item[1].priority, _PRIORITY_IMPORTANCE_DEFAULT),
            0 if item[1].replaceable else 1,
            1 if item[1].metadata.get("grounding_required") else 0,
            named_priority_index.get(item[1].source, len(named_priority_index)),
            item[0],
        )
    )

    for idx, _block in candidates:
        current = result[idx]
        if current is None or overflow <= 0:
            continue
        # 逐级披露：一律先尝试持久化为磁盘引用（信息零丢失），只有引用
        # 也无法腾出空间时才整块丢弃。旧实现按"块是否装得进溢出量"分流，
        # 装得下的块被直接 drop——tools/skills 这类索引块因此连同指向
        # 磁盘的引用一起消失，模型彻底失去技能发现面。
        persisted = truncate_context_block_for_overflow(
            current, overflow_tokens=0, working_dir=working_dir, ports=ports
        )
        if persisted is not None and persisted.estimated_tokens < current.estimated_tokens:
            delta = current.estimated_tokens - persisted.estimated_tokens
            overflow -= delta
            result[idx] = persisted
            decisions.append(
                BudgetDecision(
                    stage=stage,
                    action="truncate",
                    reason="persist_for_budget",
                    zone=zone,
                    block_id=current.id,
                    source=current.source,
                    before_tokens=current.estimated_tokens,
                    after_tokens=persisted.estimated_tokens,
                )
            )
            continue

        overflow -= current.estimated_tokens
        result[idx] = None
        decisions.append(
            BudgetDecision(
                stage=stage,
                action="drop",
                reason="remove_for_budget",
                zone=zone,
                block_id=current.id,
                source=current.source,
                before_tokens=current.estimated_tokens,
                after_tokens=0,
            )
        )

    if overflow > 0:
        decisions.append(
            _still_over_decision(
                stage=stage,
                zone=zone,
                before=total,
                after=sum(block.estimated_tokens for block in result if block is not None),
            )
        )
    return [block for block in result if block is not None and block.content], decisions
