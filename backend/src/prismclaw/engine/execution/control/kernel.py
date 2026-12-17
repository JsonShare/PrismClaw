"""完成控制内核：是否完成 / 是否续跑的唯一决策者。

控制权范围刻意收窄为「完成控制」：

* 工具循环策略（同调用同结果、连续失败、冻结）仍归 ``call_handling``；
* 压缩重启 / 工具全拒的降级仍归各自的既有模块，本内核只按
  ``RecoveryPolicy`` 的咨询结果下发 ``RESTART``；
* 预算（轮次 / 墙钟）是唯一先于完成判定的硬边界。

因此 ``decide`` 是单一决策点，但只对「完成」负责——宣称它统一一切会把
工具执行策略拖进完成内核。
"""

from __future__ import annotations

import logging
import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Literal

from prismclaw.engine.execution.control.budget import (
    BudgetPhase,
    BudgetPolicy,
    BudgetState,
    BudgetStopReason,
)
from prismclaw.engine.execution.control.completion import CompletionContract, ReviewResult
from prismclaw.engine.execution.control.completion import (
    CompletionReviewer as CompletionReviewer,
)
from prismclaw.engine.foundation.metrics import emit
from prismclaw.schema.agent.task_runtime import BackgroundJobState, EvidenceRecord
from prismclaw.schema.agent.task_types import DeliveryContract

if TYPE_CHECKING:
    from prismclaw.engine.execution.checkpoint.models import LoopState
    from prismclaw.schema.agent.task_types import TaskSpec

logger = logging.getLogger(__name__)

Verdict = Literal["PROCEED", "RESTART", "REPAIR", "COMPLETE", "TERMINATE"]
LoopSite = Literal["preflight", "post", "all_blocked"]


def _code_value(code: str) -> str:
    """终态码的 wire 形式。

    ``TerminalReason`` 是 ``str`` 枚举，直接 ``str()`` 会得到
    ``"TerminalReason.BUDGET_ITERATIONS"`` —— 指标标签与日志里出现这个前缀
    会让看板/告警匹配失效。统一取枚举值，普通字符串原样返回。
    """
    value = getattr(code, "value", None)
    return value if isinstance(value, str) else str(code)


class TerminalReason(StrEnum):
    """run 终态标签的闭集词汇（``rt.terminated_by`` / teardown / 轨迹通道）。

    与 ``ErrorEvent.error_code`` 严格区分：error_code 是开放集（LLMError
    code、模型申报的阻塞码等），``terminated_by`` 只允许这里的闭集标签。
    枚举成员即 ``str``，wire 格式与历史字符串完全一致，前端无需改动。
    """

    DONE = "done"
    MAX_TOKENS = "max_tokens"
    ABORTED = "aborted"
    TIMEOUT = "timeout"
    BLOCKED = "blocked"
    ERROR = "error"
    EARLY_EXIT = "early_exit"
    NO_RESPONSE_EXHAUSTED = "no_response_exhausted"
    BUDGET_ITERATIONS = "budget_iterations"
    BUDGET_TOOL_CALLS = "budget_tool_calls"
    BUDGET_SECONDS = "budget_seconds"
    BLOCKED_DECLARED = "blocked_declared"
    NEEDS_USER_INPUT = "needs_user_input"
    BLOCKED_MEMBER = "blocked_member"
    BLOCKED_NO_PROGRESS = "blocked_no_progress"
    BLOCKED_BACKGROUND_JOB = "blocked_background_job"
    BLOCKED_TOOLS_DENIED = "blocked_tools_denied"


@dataclass(frozen=True)
class LoopEvent:
    """循环事件：声明发生位置与语义，不再兼作分支选择器。

    ``is_stop`` 表示模型停止调用工具（完成申报）；``declares_blocked``
    表示本轮之前已通过 declare_blocked 工具申报阻塞。
    """

    site: LoopSite
    iteration: int = 0
    is_stop: bool = False
    declares_blocked: bool = False
    finalization_hint: Literal["budget_exhausted"] | None = None


@dataclass(frozen=True)
class Gap:
    code: str
    detail: str | None = None


@dataclass(frozen=True)
class Decision:
    verdict: Verdict
    code: str
    gaps: tuple[Gap, ...] = ()

    @property
    def should_continue(self) -> bool:
        return self.verdict in {"PROCEED", "RESTART", "REPAIR"}


@dataclass
class CompletionState:
    """一次 run 的完成控制状态（唯一一份）。"""

    task_id: str = ""
    contract: CompletionContract | None = None
    # 每个 run 只有一次契约修复机会；随快照恢复，不能通过重启重置。
    repair_used: bool = False
    # 就绪契约（Phase 2）：区分「未构建」与「已构建且无契约（answer 类）」。
    # 契约在首个消费点惰性构建（分类任务 join + model_copy 回写模式）。
    contract_resolved: bool = False
    ledger: list[EvidenceRecord] = field(default_factory=list)
    # 每次显式追加交付义务递增；仅用于审计与 Web 门禁读取同一版本。
    revision: int = 0
    # 当前 task 唯一的不可变审阅绑定；None 表示普通任务。
    review_contract: DeliveryContract | None = None
    jobs: dict[str, BackgroundJobState] = field(default_factory=dict)
    last_review: ReviewResult | None = None

    def observe_job(self, job: BackgroundJobState) -> None:
        previous = self.jobs.get(job.job_id)
        if previous is not None and previous.status != job.status:
            job = job.model_copy(update={"notified": False})
        self.jobs[job.job_id] = job

    def mark_jobs_notified(self, job_ids: Iterable[str]) -> None:
        for job_id in job_ids:
            job = self.jobs.get(job_id)
            if job is not None and not job.notified:
                self.jobs[job_id] = job.model_copy(update={"notified": True})

    def unsettled_write_jobs_for(
        self, *, run_id: str, session_id: str | None
    ) -> tuple[BackgroundJobState, ...]:
        """Return this run's root and descendant sub-session write jobs.

        Child loops inherit the root request/run id but use
        ``<root-session>#sub:<id>``, so their writes must be included without
        accepting unrelated sessions. Missing identity never matches.
        """

        if not run_id or not session_id:
            return ()
        session_prefix = f"{session_id}#sub:"
        return tuple(
            job
            for job in self.jobs.values()
            if job.kind == "write"
            and job.status in {"running", "unknown"}
            and job.run_id == run_id
            and (job.session_id == session_id or job.session_id.startswith(session_prefix))
        )


def budget_terminal_reason(stop: BudgetStopReason) -> TerminalReason:
    """预算停止维度 → run 终态标签。资源维度与终态码一一对应。"""
    match stop:
        case BudgetStopReason.STEPS:
            return TerminalReason.BUDGET_ITERATIONS
        case BudgetStopReason.TOOL_CALLS:
            return TerminalReason.BUDGET_TOOL_CALLS
        case BudgetStopReason.HARD_SECONDS:
            return TerminalReason.BUDGET_SECONDS


class RecoveryPolicy:
    """恢复性重启的唯一熔断器（压缩重启 / 工具全拒）。无终态权：

    连续恢复轮超过上限时 ``consult`` 返回 ``None``，由内核转
    ``TERMINATE("error")``。链的初始值取自 ``run_state.recovery_state``
    （断点续跑不丢失），之后仅存活于本次 run。

    失败按「可自愈性」分类留额度：

    * ``self._limit`` 是**全局**恢复轮上限——压缩重启等可自愈故障共用；
    * ``NON_SELF_HEALING_LIMITS`` 给不可自愈失败单独的小额度。
      ``all_tools_denied`` 属于此类：同一批工具调用在相同策略下必然再次
      被拒，重启只会原样重发（旧实现空转 4~5 轮才熔断）。额度用尽即
      终止，不再自欺欺人地「再试一次」。

    额度与链一样在真正执行过工具的回合被 ``note_progress`` 清零——
    用户/模型换用可用工具后，新的全拒应重新获得一次重规划机会。
    """

    #: 不可自愈失败的独立额度（覆盖全局 ``limit``，取两者更严者）。
    NON_SELF_HEALING_LIMITS: dict[str, int] = {"all_tools_denied": 1}

    def __init__(
        self,
        *,
        limit: int,
        chain: Sequence[str] = (),
        per_code_limit: Mapping[str, int] | None = None,
    ) -> None:
        self._limit = limit
        self._chain: list[str] = list(chain)
        # 断点续跑：历史链里的同类失败也要计入额度，否则恢复后额度被
        # 重置成满额，旧的空转问题会以「每次重启都重新计数」形式复现。
        self._counts: dict[str, int] = {}
        for code in self._chain:
            self._counts[code] = self._counts.get(code, 0) + 1
        self._per_code = dict(self.NON_SELF_HEALING_LIMITS)
        if per_code_limit:
            self._per_code.update(per_code_limit)

    @property
    def chain(self) -> list[str]:
        return list(self._chain)

    def consult(self, code: str) -> str | None:
        """登记一次恢复请求。返回码表示放行，``None`` 表示熔断。"""
        self._chain.append(code)
        self._counts[code] = self._counts.get(code, 0) + 1
        per_code_cap = self._per_code.get(code)
        if len(self._chain) > self._limit or (
            per_code_cap is not None and self._counts[code] > per_code_cap
        ):
            logger.warning(
                "recovery_chain_exhausted: chain=%s code=%s count=%d per_code_cap=%s global_cap=%d",
                self._chain,
                code,
                self._counts[code],
                per_code_cap,
                self._limit,
            )
            return None
        return code

    def note_progress(self) -> None:
        self._chain.clear()
        self._counts.clear()


class CompletionKernel:
    """唯一完成决策者。``last_review`` 保存最近一次准则评估结果供审计留痕。"""

    def __init__(
        self,
        *,
        state: CompletionState,
        reviewer: CompletionReviewer,
        budget: BudgetPolicy,
        loop_state: LoopState,
        recovery: RecoveryPolicy,
        run_id: str = "",
        session_id: str = "",
        task_id: str = "",
    ) -> None:
        self._state = state
        self._reviewer = reviewer
        self._budget = budget
        self._loop_state = loop_state
        self._recovery = recovery
        self._run_id = run_id
        self._session_id = session_id
        self._task_id = task_id
        self._task_spec: TaskSpec | None = None
        self.last_review: ReviewResult | None = None
        # 收敛提示一次性护栏：after_tool_call 注入"请给出最终答复"提示
        # 后置位，防止后续工具回合重复注入同一个提示。内核完成判定
        # 是 contract satisfied + 模型停手——收敛提示只是引导模型
        # 说出最终答复，不是完成判定的一部分。
        self.finalize_injected: bool = False

    @property
    def state(self) -> CompletionState:
        return self._state

    @property
    def reviewer(self) -> CompletionReviewer:
        return self._reviewer

    def ensure_base_contract(self, task_spec: TaskSpec) -> None:
        """把持久 TaskSpec 的基础义务与恢复快照对账；追加而非覆盖精确证据。"""
        state = self._state
        self._task_spec = task_spec
        from prismclaw.engine.execution.control.completion import build_completion_contract

        if state.review_contract != task_spec.review_contract:
            if state.review_contract is not None and task_spec.review_contract is not None:
                raise RuntimeError("review_engine_binding_immutable")
            if state.review_contract is None:
                state.review_contract = task_spec.review_contract
        base = build_completion_contract(task_spec)
        if base is not None:
            state.contract, _ = self._reviewer.merge_criteria(state.contract, base.criteria)
        elif not state.contract_resolved:
            state.contract = None
        state.contract_resolved = True

    def review_current_contract(
        self, evidence: Iterable[EvidenceRecord] | None = None
    ) -> ReviewResult:
        """Evaluate the current revision with this run's evidence identity."""
        contract = self._state.contract
        if contract is None:
            return ReviewResult(())
        return self._reviewer.evaluate(
            contract,
            self._state.ledger if evidence is None else evidence,
            run_id=self._run_id,
            session_id=self._session_id,
            task_id=self._task_id,
            task_spec=self._task_spec,
        )

    def _latest_member_wait_state(self) -> str | None:
        """Return current wait states without OR-ing historical attempts."""
        from prismclaw.engine.execution.control.member_facts import (
            aggregate_wait_state,
            latest_member_facts,
        )

        scoped = [
            record
            for record in self._state.ledger
            if record.task_id == self._task_id
            and (not self._run_id or record.run_id == self._run_id)
            and (not self._session_id or record.session_id == self._session_id)
        ]
        return aggregate_wait_state(latest_member_facts(scoped))

    def decide(self, event: LoopEvent) -> Decision:
        """裁决入口：委托 ``_decide`` 产出裁决，随后统一留痕（SDD §10）。

        每次裁决一条结构化日志 + ``completion.verdict_total`` 计数；
        REPAIR 额外记 ``completion.repair_total``（gap_codes 维度）。
        """
        started = time.monotonic()
        decision = self._decide(event)
        elapsed_ms = (time.monotonic() - started) * 1000.0
        contract = self._state.contract
        gap_codes = tuple(gap.code for gap in decision.gaps)
        logger.info(
            "completion_decide: site=%s iteration=%d revision=%d criteria=%s "
            "gap_codes=%s repair_used=%s verdict=%s code=%s elapsed_ms=%.1f",
            event.site,
            event.iteration,
            self._state.revision,
            [criterion.kind for criterion in contract.criteria] if contract is not None else [],
            gap_codes,
            self._state.repair_used,
            decision.verdict,
            _code_value(decision.code),
            elapsed_ms,
        )
        emit(
            "completion.verdict_total",
            1.0,
            kind="counter",
            labels={"verdict": decision.verdict, "code": _code_value(decision.code)},
        )
        if decision.verdict == "REPAIR":
            emit(
                "completion.repair_total",
                1.0,
                kind="counter",
                labels={"gap_codes": ",".join(gap_codes)},
            )
        return decision

    def _decide(self, event: LoopEvent) -> Decision:
        # 每次裁决只暴露本次的评估结果——预算早退不留下上一次的
        # last_review，否则治理层会为未评估的裁决写下陈旧留痕。
        self.last_review = None

        # 1a. 工具面冻结后的收尾裁决：治理层确认工具已全数冻结且答复质量
        #     可收尾，此时再跑一轮仍是空转。复用既有 BUDGET_TOOL_CALLS
        #     终态码，不新增 wire 成员；finalization_hint 是 LoopEvent 的
        #     内部字段，不进 Decision/终态协议。
        if event.finalization_hint == "budget_exhausted":
            return Decision("TERMINATE", TerminalReason.BUDGET_TOOL_CALLS)

        # 1. 硬边界：预算 / 恢复链熔断。独立于契约评估——预算耗尽或
        #    恢复额度用尽时没有"继续跑"的可能。预算判定唯一来自策略，
        #    DECIDE 相位不抢工具收尾轮（由 prepare 安排）。
        from prismclaw.engine.execution.control.budget import clock_now_for_origin

        _budget_decision = self._budget.evaluate(
            BudgetState.of(self._loop_state),
            phase=BudgetPhase.DECIDE,
            now=clock_now_for_origin(float(self._loop_state.started_at or 0.0)),
        )
        if _budget_decision.stop_reason is not None:
            return Decision("TERMINATE", budget_terminal_reason(_budget_decision.stop_reason))

        if event.site == "all_blocked":
            recovery_code = self._recovery.consult("all_tools_denied")
            if recovery_code is None:
                # 全拒是不可自愈故障：额度用尽即终态，不再回到顶部重发。
                return Decision(
                    "TERMINATE",
                    TerminalReason.BLOCKED_TOOLS_DENIED,
                    (Gap("all_tools_denied", "工具调用被策略整体拒绝，重试无法改变结果。"),),
                )
            return Decision(
                "RESTART",
                recovery_code,
                (Gap("all_tools_denied_retry", "全拒后给予一次重规划机会。"),),
            )

        # 只有「工具真正执行过」的回合才算非恢复轮。若在每个事件上都
        # 清零，all_blocked 链会在下一轮 preflight 被清空，全拒熔断
        # 永远不触发（旧实现即此缺陷）。
        if not event.is_stop and event.site == "post":
            self._recovery.note_progress()

        # 3. 契约评估（每次裁决都跑——不再被 is_stop 守卫）。
        #    引擎是完成判定的唯一权威：交付物齐不齐不依赖模型自愿停手。
        member_wait_state = self._latest_member_wait_state() if event.is_stop else None
        if member_wait_state == "needs_user_input":
            return Decision(
                "TERMINATE",
                TerminalReason.NEEDS_USER_INPUT,
                (Gap("needs_user_input", "最近一次已接受的成员交接正在等待用户补充信息。"),),
            )
        if member_wait_state == "blocked":
            return Decision(
                "TERMINATE",
                TerminalReason.BLOCKED_MEMBER,
                (Gap("blocked_member", "最近一次已接受的成员交接报告无法继续。"),),
            )

        contract = self._state.contract
        if contract is None:
            # document-delivery-hardening AC-10：无显式契约的普通问答保持
            # complete_open。后台作业仍在状态/阶段答复中披露，但不能仅因
            # 存在 job 就给普通文本问答新增产物门禁。
            if event.is_stop:
                return Decision("COMPLETE", "complete_open")
            return Decision("PROCEED", "ok")

        # 有交付契约时，仅当前 run/session 的未确认写入阻断完成；其他
        # run 的遗留作业不能劫持本次任务。post 允许继续对账。
        unsettled = self._state.unsettled_write_jobs_for(
            run_id=self._run_id,
            session_id=self._session_id,
        )
        if event.is_stop and unsettled:
            gaps = tuple(
                Gap(
                    f"background_job_{fact.status}",
                    f"后台写入 {fact.job_id} 尚未确认终态，不能宣称完成。",
                )
                for fact in unsettled
            )
            return Decision(
                "TERMINATE",
                TerminalReason.BLOCKED_BACKGROUND_JOB,
                gaps,
            )

        review = self.review_current_contract()
        self.last_review = review
        self._state.last_review = review

        if review.accepted:
            if event.is_stop:
                # 模型停手 + 契约齐 = 真完成。
                return Decision("COMPLETE", "complete_verified")
            # 契约齐但模型还没停手——循环继续跑一轮，让模型输出最终答复。
            # after_tool_call 会读 last_review.accepted 注入收敛提示（"不要再调
            # 工具，给出最终答复"），下一轮 preflight + is_stop 时走正常
            # COMPLETE 路径落树。内核在此不直接终止循环，避免跳过最终答复。
            return Decision("PROCEED", "contract_satisfied_waiting_final")

        # 3. 契约未 satisfied 的续跑 / REPAIR 决策。
        if not event.is_stop:
            return Decision("PROCEED", "ok")

        # 4. is_stop=True 但契约未 satisfied：治理层收尾（REPAIR / TERMINATE）。
        #    完成优先于过时的阻塞申报：带缺口的答复才算未完成。
        if event.declares_blocked:
            if self._state.repair_used or self._state.ledger:
                return Decision(
                    "TERMINATE",
                    TerminalReason.BLOCKED_DECLARED,
                    (Gap("blocked_declared", "模型申报阻塞，且已有执行尝试。"),),
                )
            # 拒绝也算一次修复，防止反复申报把 repairs 卡在 0。
            self._state.repair_used = True
            return Decision(
                "REPAIR",
                "blocked_rejected",
                (Gap("blocked_without_attempt", "尚未执行任何尝试就申报阻塞。"),),
            )

        gaps = tuple(Gap(outcome.code, outcome.describe()) for outcome in review.gaps)

        if self._state.repair_used:
            return Decision("TERMINATE", TerminalReason.BLOCKED_NO_PROGRESS, gaps)

        self._state.repair_used = True
        return Decision("REPAIR", "repair", gaps)
