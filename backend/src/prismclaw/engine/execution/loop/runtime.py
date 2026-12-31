"""LoopRuntime — 单次 run 的唯一状态容器。

prepare 阶段构造并填充「入参 / run 级状态」，``build_runtime`` 原地填充
「装配产物」。stage 函数以 ``rt: LoopRuntime`` 为第一参数显式读写，不依赖
隐式作用域，也不存在第二份 run 级上下文。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from prismclaw.engine.execution.checkpoint.persistence import RunSnapshot
from prismclaw.engine.execution.control.completion import CompletionContract
from prismclaw.engine.execution.control.kernel import CompletionState
from prismclaw.schema.agent.task_runtime import BackgroundJobState

if TYPE_CHECKING:
    from prismclaw.engine.execution.control.kernel import CompletionKernel
    from prismclaw.engine.execution.loop.deps import AgentRunnerDeps
    from prismclaw.engine.execution.loop.runner import RunRequest


@dataclass
class LoopRuntime:
    """单次 run 的唯一状态容器（纯数据，无运行期行为）。

    字段按生命周期分四组：
    - 入参：prepare 构造时确定
    - run 级状态：prepare 填充，stage 在 run 内读写
    - 装配产物：build_runtime 原地填充
    - 可变标志：run 级一次性
    """

    # ── 入参 ──
    # 这两个不能是 Any：一旦放开，``rt.deps.config.*`` 全线失明（字段改名/删除
    # 不会被发现）。类型只在 TYPE_CHECKING 下引入，运行时仍是纯 dataclass，
    # 不产生 deps.py → runtime.py 的环。
    deps: AgentRunnerDeps
    request: RunRequest

    # ── prepare 填充的 run 级状态 ──
    recovery: Any = None
    state_machine: Any = None
    tool_loop_state: Any = None
    run_state: Any = None
    initial_task_spec: Any = None
    response_policy: Any = None
    pipeline: Any = None
    tool_ctx: Any = None
    tool_workspace_path: Any = None
    effective_model: str | None = None
    abort_event: Any = None
    run_deadline_s: float = 0.0
    run_started: float = 0.0
    task_runtime: Any = None
    snapshot: Any = None
    tree: Any = None
    traj_scope: Any = None
    attachment_guidance: str | None = None
    # 专家作用域：prepare 判定一次，run 内（工具面 / 归属门控 / 人格 / 团队校验）全部复用。
    # 无 environment catalog 的 headless 路径不构建，保持 None。
    session_scope: Any = None

    # run 级状态（prepare 填充，stage 在 run 内读写）
    hotpath: Any = None
    terminated_by: Any = None  # TerminalReason
    iteration: int = 0
    evidence_ledger: list[Any] = field(default_factory=list)
    latest_review_decision: Any = None
    llm_start_monotonic: float = 0.0
    perf: Any = None
    pending_messages: list[Any] = field(default_factory=list)
    active_skill_invocation: Any = None
    ownership_lease: Any = None
    profiler: Any = None

    # ── 装配产物（build_runtime 原地填充）──
    completion_config: Any = None
    completion_state: Any = None
    budget_policy: Any = None
    completion_kernel: CompletionKernel | None = None
    terminal_messages: dict[str, str] = field(default_factory=dict)
    run_projector: Any = None

    # ── 状态位 ──
    # context_overflow 恢复只重试一次：True 表示已尝试过压缩恢复，
    # 再次 overflow 直接终态（避免无限压缩循环）。
    overflow_recovered: bool = False
    # 同一 run 内并发终态收敛的互斥锁；不持久化、不新增终态状态机。
    terminal_lock: Any = None


# ---------------------------------------------------------------------------
# 装配 — LoopRuntime 的原地填充点
# ---------------------------------------------------------------------------

# 终态码 → 用户可见文案（terminate 的唯一文案源）
TERMINAL_MESSAGES: dict[str, str] = {
    "budget_iterations": "任务已用尽本轮预算（步数上限）。",
    "budget_tool_calls": "任务已用尽本轮工具调用预算。",
    "budget_seconds": "任务已超出运行时上限（硬边界）。",
    "timeout": "模型调用超时，任务终止。",
    "blocked_no_progress": "完成要求未满足且修复额度已用尽，任务终止。",
    "blocked_tools_denied": "工具调用被策略整体拒绝且重规划机会已用尽，任务终止。",
    "error": "恢复链已耗尽，完成控制无法继续。",
    "aborted": "run aborted",
}


def _artifact_candidates(rt: LoopRuntime) -> Callable[[], tuple[str, ...]] | None:
    """本次 run 的产物增量（session outbox 相对 run 起点）。

    ``Criterion(target=None)`` 需要「本次运行产出的文件」作为候选。仅靠工具
    入参推导 ``wrote_paths`` 会漏掉 bash / 脚本内部写文件的场景；这里对
    session outbox 做一次基线快照，判定时取增量绝对路径。
    """
    from prismclaw.engine.execution.control.artifacts import ArtifactScanner, Scope
    from prismclaw.infra.workspace_paths import ensure_session_layout

    session_id = getattr(rt.request, "session_id", "") or ""
    if not rt.tool_workspace_path or not session_id:
        return None
    session_root = ensure_session_layout(rt.tool_workspace_path, session_id)
    scope = Scope(kind="session", root=str(session_root), prefixes=("outbox",))
    scanner = ArtifactScanner(session_root)
    baseline = scanner.scan(scope)
    prior_writes: set[str] = set()
    recovering = getattr(rt, "recovery", None) is not None or getattr(
        rt.request, "confirmation_decision", None
    )
    if recovering:
        task_id = rt.initial_task_spec.task_id
        for record in getattr(rt, "evidence_ledger", ()) or ():
            if record.task_id != task_id or record.status != "ok":
                continue
            for raw_path in record.wrote_paths:
                path = Path(raw_path)
                if not path.is_absolute():
                    path = Path(rt.tool_workspace_path) / path
                outbox_root = session_root / "outbox"
                if path.is_relative_to(outbox_root):
                    prior_writes.add(str(path))

    def _delta() -> tuple[str, ...]:
        root = Path(scope.root)
        current = scanner.scan(scope)
        changed = {
            str(root / path)
            for path, signature in current.items()
            if baseline.get(path) != signature
        }
        return tuple(dict.fromkeys([*sorted(prior_writes), *sorted(changed)]))

    return _delta


def _restore_jobs(saved: object) -> dict[str, BackgroundJobState]:
    jobs = getattr(saved, "jobs", ()) or ()
    return {
        job.job_id: job.model_copy(
            update={
                "status": "unknown" if job.status == "running" else job.status,
                "stderr_tail": "",
            }
        )
        for job in jobs
    }


def _restore_completion_state(
    snapshot: RunSnapshot, task_id: str, run_id: str = ""
) -> CompletionState:
    """只继承同一 task/run 的完成状态；新 task 必须重新构建合同。"""
    if snapshot.completion.task_id != task_id:
        return CompletionState(task_id=task_id)
    saved = snapshot.completion
    jobs = _restore_jobs(saved) if snapshot.run_state.run_id == run_id else {}
    if not saved.criteria:
        return CompletionState(
            task_id=task_id,
            repair_used=saved.repair_used,
            contract_resolved=saved.contract_resolved,
            revision=saved.revision,
            review_contract=saved.review_contract,
            jobs=jobs,
        )
    return CompletionState(
        task_id=task_id,
        contract=CompletionContract(tuple(saved.criteria)),
        repair_used=saved.repair_used,
        contract_resolved=saved.contract_resolved,
        revision=saved.revision,
        review_contract=saved.review_contract,
        jobs=jobs,
    )


def build_runtime(rt: LoopRuntime) -> LoopRuntime:
    """装配 LoopRuntime：预算、完成内核、终态文案、责任投影器一次生成。

    这是**唯一知道完成控制子系统存在的地方**；stage 模块只消费 ``rt``
    的字段，不知道 CompletionKernel 如何构造。

    原地填充同一 ``rt`` 并返回它——全程只有一个对象，teardown 持有的
    引用与 loop 内看到的是同一份状态。
    """
    from prismclaw.engine.execution.control.artifacts import ArtifactScanner
    from prismclaw.engine.execution.control.budget import BudgetConfig, BudgetPolicy
    from prismclaw.engine.execution.control.completion import CompletionReviewer
    from prismclaw.engine.execution.control.kernel import CompletionKernel
    from prismclaw.engine.execution.projection.project import RunProjector
    from prismclaw.engine.execution.query.pre_request_pipeline import PreRequestPipeline
    from prismclaw.infra.workspace_paths import session_dir_in

    if rt.pipeline is None:
        rt.pipeline = PreRequestPipeline()
    if rt.tool_loop_state is None:
        rt.tool_loop_state = rt.state_machine.load_tool_loop_state()

    rt.completion_config = rt.deps.config.control
    rt.completion_state = _restore_completion_state(
        rt.snapshot,
        rt.initial_task_spec.task_id,
        getattr(rt.request, "request_id", "") or "",
    )
    rt.completion_state.task_id = rt.initial_task_spec.task_id
    rt.request.completion_state = rt.completion_state
    rt.budget_policy = BudgetPolicy(BudgetConfig.from_run_config(rt.deps.config.budget))
    # run 墙钟：started_at 是唯一持久起点，使用 epoch 秒；hard_s 是唯一上限。
    # 同一 run 的恢复/确认继续保留旧起点，避免重启把已消耗的墙钟清零；
    # HITL 等待仍由 terminal._deduct_wait_time_from_budget 平移该字段。
    # 旧版本写入的 monotonic 小值跨进程不可比，按未初始化处理。
    from prismclaw.engine.execution.control.budget import (
        absolute_deadline,
        is_epoch_origin,
    )

    _loop_state = rt.run_state.loop_state
    if not is_epoch_origin(float(_loop_state.started_at or 0.0)):
        _loop_state.started_at = float(rt.run_started)
        if not is_epoch_origin(_loop_state.started_at):
            import time as _time

            _loop_state.started_at = _time.time()
    rt.run_started = _loop_state.started_at
    if rt.tool_ctx is not None:
        rt.tool_ctx.run_deadline_at = absolute_deadline(
            _loop_state.started_at,
            rt.budget_policy.config.max_seconds,
        )
    session_root = (
        session_dir_in(rt.tool_workspace_path, rt.request.session_id)
        if rt.request.session_id
        else None
    )
    rt.completion_kernel = CompletionKernel(
        state=rt.completion_state,
        reviewer=CompletionReviewer(
            ArtifactScanner(rt.tool_workspace_path),
            artifact_candidates=_artifact_candidates(rt),
            session_root=session_root,
            allow_prior_task_writes=(
                rt.recovery is not None or rt.request.confirmation_decision == "approve"
            ),
        ),
        budget=rt.budget_policy,
        loop_state=_loop_state,
        recovery=rt.recovery,
        run_id=getattr(rt.request, "request_id", "") or "",
        session_id=rt.request.session_id,
        task_id=getattr(rt.task_runtime, "task_id", "") or "",
    )
    if rt.tool_ctx is not None:
        # ToolContext 先于完成内核构造；内核重建的状态与评审器必须回写，
        # 工具追加完成义务时从同一对象读取。
        rt.tool_ctx.completion_state = rt.completion_state
        rt.tool_ctx.completion_reviewer = rt.completion_kernel.reviewer
    rt.terminal_messages = TERMINAL_MESSAGES
    rt.run_projector = RunProjector(label=getattr(rt.request, "task_id", "") or "run")
    return rt
