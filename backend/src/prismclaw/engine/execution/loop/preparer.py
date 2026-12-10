"""RunPreparer — run_agent_stream 启动路径判定。

将 run_agent_stream 中 ~1060 行启动逻辑（6 条路径交织）提取为独立的
RunPreparer.prepare()，返回判别类型 PrepareResult：

- EarlyExit：hook 阻断 / bootstrap 错误 / 确认拒绝等早期退出，携带事件流
- LoopRuntime：正常启动完成，run 级状态全部落在唯一容器上

调用方只需 isinstance 判别，不再需要 try/except NameError 守护。
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator
from dataclasses import asdict, dataclass, is_dataclass
from pathlib import Path
from typing import Any, Literal

from prismclaw.engine.compression.preservation import (
    project_active_skill_invocation,
    project_preservation_runtime,
)
from prismclaw.engine.execution.capabilities.catalog import SkillCatalogEntry
from prismclaw.engine.execution.checkpoint import (
    ResumeBoundary,
    RunSnapshot,
    RunStateMachine,
    evaluate_resume_decision,
    is_recovery_probe_resumable,
    load_run_snapshot_for_tree,
    recovery_probe_required,
)
from prismclaw.engine.execution.control.kernel import RecoveryPolicy, TerminalReason
from prismclaw.engine.execution.delivery.contracts import (
    UnknownDeliveryContractError,
    collect_contracts,
)
from prismclaw.engine.execution.dispatch.response_handling import (
    complete_no_tool_turn,
)
from prismclaw.engine.execution.loop._bootstrap_helpers import (
    _build_preflight_probe_evidence,
    _build_recovery_probe_evidence,
    _build_task_runtime_from_spec,
    _build_workspace_state_evidence,
)
from prismclaw.engine.execution.loop.deps import AgentRunnerDeps
from prismclaw.engine.execution.loop.entry_runtime import (
    EntryRuntimeBootstrapError,
    _bootstrap_entry_runtime,
)
from prismclaw.engine.execution.loop.ownership import (
    _claim_run_ownership,
    _release_run_ownership,
    _restore_task_spec_from_tree,
    _RunOwnershipLease,
    _takeover_run_ownership,
)
from prismclaw.engine.execution.loop.pending_queue import PendingMessageQueue
from prismclaw.engine.execution.loop.runtime import LoopRuntime
from prismclaw.engine.execution.loop.terminal import (
    mark_task_blocked,
    persist_snapshot_fn,
)
from prismclaw.engine.execution.loop.trajectory_scope import setup_trajectory_early
from prismclaw.engine.execution.loop.tree_writer import (
    _append,
    _append_without_ingest,
    _persist_task_runtime_snapshot,
    _persist_task_spec_snapshot,
    _replace_entry,
    ensure_session,
)
from prismclaw.engine.execution.request.attachments import (
    AttachmentRestoreError,
    _attachment_policy,
    build_attachment_manifest,
    restore_attachment_refs,
    route_attachments_for_turn,
)
from prismclaw.engine.execution.skills.audit import record_skill_activation
from prismclaw.engine.execution.skills.scope_activation import (
    SkillActivationError,
    contracts_for_auto_activation,
    entry_for_manifest,
    resolve_designated_in_scope,
)
from prismclaw.engine.execution.state.streaming import (
    _apply_fresh_governance_fields,
)
from prismclaw.engine.execution.state.task_persistence import (
    _append_decision_tail,
    _build_runtime_mutation_patch,
    _evaluate_and_apply_task_mutation,
    _new_task_mutation,
    _persist_decision_ledger_event,
    _persist_execution_evidence,
    _set_resume_boundary,
)
from prismclaw.engine.experts.recommendation import (
    GateInput,
    collect_recent_gate_context,
    decide_gate,
)
from prismclaw.engine.experts.selection import record_expert_gate_outcome
from prismclaw.engine.foundation.telemetry import HotPathTelemetry, TurnProfiler
from prismclaw.engine.hooks import (
    HookEvent,
    _log_hook_outcome,
)
from prismclaw.engine.hooks.schema import (
    HookDecision,
)
from prismclaw.engine.security.gate.governance import make_ledger_event
from prismclaw.engine.security.gate.probes import run_recovery_probe
from prismclaw.engine.security.gate.types import ParallelTaskExtras
from prismclaw.engine.subagent.team_registry import get_team_registry, load_team_manifest
from prismclaw.engine.subagent.team_tools import TeamCreateTool
from prismclaw.engine.toolkit.file.workspace import (
    WorkspaceBoundaryError,
    resolve_attachment_path,
)
from prismclaw.engine.toolkit.registry.governance import normalize_skill_allowed_tools
from prismclaw.engine.toolkit.registry.registry import ToolRegistry
from prismclaw.engine.toolkit.registry.tool_runtime import (
    ToolContext,
)
from prismclaw.infra.workspace_paths import ensure_session_layout, session_dir_in
from prismclaw.schema.agent.run_control_types import RunControl
from prismclaw.schema.agent.session import MessageEntry, SystemReminderProjection
from prismclaw.schema.agent.task_runtime import ConfirmationDecision
from prismclaw.schema.agent.types import RunRequest
from prismclaw.schema.content.streaming import (
    AgentEvent,
    Done,
    ErrorEvent,
    ExpertRecommendGateEvent,
)
from prismclaw.schema.content.workspace import SandboxTier
from prismclaw.schema.services.skills import (
    SkillIdentity,
    SkillInvocation,
    SkillInvocationState,
    SkillManifest,
)
from prismclaw.schema.session.projection import SessionProjectionEngine
from prismclaw.schema.session.types import SessionTree, generate_entry_id, now_iso

logger = logging.getLogger(__name__)

# wire 取值 → 门控结果记录的映射。显式列全而不是「非 opt_out 即 skipped」：
# 新增 timeout（到点自动放行）时，旧写法会把它静默记成 skipped，两次走神就把
# skip_count 推到 2、永久关闭推荐。
_GATE_OUTCOME: dict[str, Literal["skipped", "opt_out", "timeout"]] = {
    "skip": "skipped",
    "opt_out": "opt_out",
    "timeout": "timeout",
}


def _gate_attachments(attachments: list[Any]) -> list[dict[str, Any]]:
    """原始请求附件 → gate 事件的 JSON-safe wire dict。

    门控分支在附件路由之前 early-return，此处只透传首轮的原始附件，供前端重发时
    原样带回；不做来源解析、不落盘。真正的路由仍由重发后正常路径的
    ``route_attachments_for_turn`` 完成。
    """
    wire: list[dict[str, Any]] = []
    for attachment in attachments:
        if isinstance(attachment, dict):
            wire.append(attachment)
        elif hasattr(attachment, "model_dump"):
            wire.append(attachment.model_dump(mode="json"))
        elif is_dataclass(attachment) and not isinstance(attachment, type):
            wire.append(asdict(attachment))
        else:
            logger.warning(
                "gate attachment ignored: unsupported type %s",
                type(attachment).__name__,
            )
    return wire


def _resolve_request_sandbox_tier(request: RunRequest) -> SandboxTier:
    """解析本次 run 的沙箱档位：只认 ``workspace_tag.sandbox_tier``。

    缺失（CLI / 测试等未构造 tag 的调用方）一律 STANDARD。档位只能由
    :func:`resolve_workspace_tag` 从 ``workspaces.json`` 推导，不再接受
    ``RunRequest`` 上的平行副本——两份来源必然漂移，且 tag 优先时副本永远失效。
    """
    return _sandbox_tier_of(_resolve_workspace_tag(request))


def _sandbox_tier_of(workspace_tag: object | None) -> SandboxTier:
    tag_tier = getattr(workspace_tag, "sandbox_tier", None)
    return tag_tier if isinstance(tag_tier, SandboxTier) else SandboxTier.STANDARD


def _resolve_workspace_tag(request: RunRequest) -> object | None:
    """取本次 run 的工作区安全标签。

    delivery 层（web / openai_compat / takeover）都应写入
    ``request.workspace_tag``。缺失时返回 None——RuleGate 对 None 的处理是
    「只做通用规则、跳过工作区交叉校验」，与历史行为一致；但此时容器路由会
    退到 ``__default__``，所以正常路径不应走到这里。
    """
    tag: object | None = request.workspace_tag
    if tag is not None:
        return tag
    # 兜底：按 workspace_id 重新解析一次，避免调用方漏传导致 STRICT 静默失效。
    user_id = request.user_id
    workspace_id = request.workspace_id
    if not user_id or not workspace_id:
        return None
    try:
        from prismclaw.app.web.routers.workspace import resolve_workspace_tag

        return resolve_workspace_tag(str(user_id), str(workspace_id))
    except Exception:
        logger.warning(
            "workspace_tag 兜底解析失败 workspace=%s user=%s",
            workspace_id,
            user_id,
            exc_info=True,
        )
        return None


def _bind_source_user_entry(request: RunRequest, entry: MessageEntry | None) -> None:
    """绑定本次写入/复用的用户 entry；恢复归属优先，缺失时显式标记。"""
    if request.source_user_entry_id:
        return
    request.source_user_entry_id = entry.id if entry is not None else "source_user_entry_missing"


def _find_user_entry_by_client_id(
    tree: SessionTree,
    client_message_id: str | None,
) -> MessageEntry | None:
    """按 client_message_id 找最后一条用户消息（tree.order 顺序）。"""
    if client_message_id is None:
        return None
    found: MessageEntry | None = None
    for entry_id in tree.order:
        entry = tree.entries.get(entry_id)
        if (
            isinstance(entry, MessageEntry)
            and entry.role == "user"
            and entry.client_message_id == client_message_id
        ):
            found = entry
    return found


# ---------------------------------------------------------------------------
# PrepareResult: discriminated union
# ---------------------------------------------------------------------------


@dataclass
class EarlyExit:
    """早期退出路径：携带待 yield 的事件流 + 已初始化的 run 容器。"""

    events: AsyncIterator[Any]
    runtime: LoopRuntime
    terminal_reason: TerminalReason


# 联合类型：调用方 isinstance(EarlyExit | LoopRuntime) 判别
PrepareResult = EarlyExit | LoopRuntime


# ---------------------------------------------------------------------------
# RunPreparer
# ---------------------------------------------------------------------------


class RunPreparer:
    """封装 run_agent_stream 的全部启动路径判定。

    6 条启动路径：
    1. 新任务：_bootstrap_entry_runtime() 构建运行时
    2. 恢复模式：recovery_mode=True → 加载快照 → 校验 run_id → 原地补写 request 字段
    3. 确认继续：existing_task_runtime.state == "awaiting_confirmation" + confirmation_decision
    4. 确认拒绝：同上但 decision=deny
    5. Hook 阻断：HookDecision.BLOCK → mark_task_blocked() → complete_no_tool_turn() → EarlyExit
    6. 技能/专家包激活：active_skill_invocation 非空

    全部分支在 prepare() 内闭合，不泄漏到外部。
    """

    def __init__(
        self,
        request: RunRequest,
        deps: AgentRunnerDeps,
        *,
        tool_workspace_path: str | Path,
        control: RunControl | None = None,
    ) -> None:
        self._request = request
        self._deps = deps
        self._tool_workspace_path = Path(tool_workspace_path).resolve()
        self._control = control or RunControl()

    async def prepare(self) -> PrepareResult:
        """执行启动路径判定，返回 PrepareResult。

        - EarlyExit：hook 阻断等早期退出，调用方直接 yield events
        - LoopRuntime：正常启动完成，调用方进入主循环
        """
        self._rt = LoopRuntime(
            deps=self._deps,
            request=self._request,
            abort_event=self._control.abort_event,
            run_deadline_s=float(self._deps.config.budget.hard_s),
            run_started=time.time(),
            terminated_by=TerminalReason.DONE,
        )
        try:
            return await self._prepare()
        except BaseException:
            # ownership 可能在 _prepare 中途获取：异常时立即释放，
            # 不依赖调用方（runner 在 prepare 抛错时不会进入 teardown）。
            await _release_run_ownership(self._rt.ownership_lease, self._deps)
            raise

    async def _prepare(self) -> PrepareResult:
        request = self._request
        deps = self._deps
        resolved_ws_path = self._tool_workspace_path
        abort_event = self._control.abort_event
        rt = self._rt

        # 早期退出（hook 阻断等）可能发生在这些对象构造之前：统一预置为
        # None，EarlyExit 直接携带，不再用 `in dir()` 探测变量是否已绑定。
        initial_task_spec: Any = None
        run_state: Any = None
        tool_ctx: ToolContext | None = None
        ownership_lease: _RunOwnershipLease | None = None

        profiler = TurnProfiler(
            session_id=request.session_id,
            request_id=request.request_id,
        )
        rt.profiler = profiler
        rt.hotpath = HotPathTelemetry(profiler=profiler)

        tree = await ensure_session(
            deps,
            session_id=request.session_id,
            workspace_id=request.workspace_id,
            agent_id=request.agent_id,
        )
        # 会话目录及标准子目录在每次 run 启动时幂等建好：后续 ls inbox /
        # ls outbox 等读取永远看到空目录，而不是“目录不存在”。
        ensure_session_layout(resolved_ws_path, request.session_id)
        snapshot = load_run_snapshot_for_tree(tree)
        rt.tree = tree
        rt.snapshot = snapshot
        active_skill_invocation = snapshot.invoked_skill_state.active_invocation
        recovery_mode = bool(request.recovery_run_id)
        existing_task_runtime = snapshot.active_context.task_runtime
        expected_task_id = snapshot.active_context.task_id or (
            existing_task_runtime.task_id if existing_task_runtime is not None else None
        )
        context_task_id = snapshot.active_context.task_id
        runtime_task_id = existing_task_runtime.task_id if existing_task_runtime else None
        if context_task_id and runtime_task_id and context_task_id != runtime_task_id:
            return EarlyExit(
                events=_single_event_iter(
                    ErrorEvent(
                        error_code="task_spec_mismatch",
                        message="运行快照的 task 归属不一致，拒绝混合恢复。",
                    )
                ),
                runtime=rt,
                terminal_reason=TerminalReason.ERROR,
            )
        recovered_task_spec = (
            _restore_task_spec_from_tree(tree, expected_task_id)
            if recovery_mode and expected_task_id
            else None
        )
        pending_confirmation_state: str | None = None
        pending_confirmation_response: ConfirmationDecision | None = None
        existing_task_spec = (
            _restore_task_spec_from_tree(tree, existing_task_runtime.task_id)
            if existing_task_runtime is not None
            else None
        )
        # 证据台账提前加载：放弃确认时需要为旧任务写 task.block 记录。
        evidence_ledger = SessionProjectionEngine(tree).task.get_evidence_ledger()
        rt.evidence_ledger = evidence_ledger

        if recovery_mode:
            if recovered_task_spec is not None:
                request.designated_skills = list(recovered_task_spec.designated_skills)
            if snapshot.run_state.run_id != request.recovery_run_id:
                raise RuntimeError(
                    f"recovery snapshot mismatch for session_id={request.session_id}: "
                    f"expected run_id={request.recovery_run_id} actual={snapshot.run_state.run_id}"
                )
            decision = evaluate_resume_decision(snapshot)
            if not is_recovery_probe_resumable(decision):
                raise RuntimeError(
                    f"recovery snapshot is not eligible for takeover: {decision.reason_code}"
                )
            if recovered_task_spec is None:
                return EarlyExit(
                    events=_single_event_iter(
                        ErrorEvent(
                            error_code="task_spec_missing",
                            message="恢复任务缺少持久化输入清单，不能继续执行。",
                        )
                    ),
                    runtime=rt,
                    terminal_reason=TerminalReason.ERROR,
                )
            request.task_spec = recovered_task_spec
            request.task_id = recovered_task_spec.task_id
            request.user_message = recovered_task_spec.source_message
            request.source_user_entry_id = recovered_task_spec.source_user_entry_id
            request.request_id = request.recovery_run_id

        # ── 专家作用域：判定一次，run 内所有消费点复用 ──
        # 必须在用户消息落库（:312）之前：被拒的专家不能留下半截消息；
        # 也不能放到 :1020，那里已在 ownership/task_runtime 之后，异常会被
        # chat_runner 统一转成 internal，前端看不到真实原因。
        if deps.expert.environment_catalog is not None:
            is_new_user_run = not recovery_mode and request.confirmation_decision is None
            session_scope = deps.expert.build_session_scope(
                tree.header,
                selected_skill_ids=request.designated_skills if is_new_user_run else None,
            )
            rt.session_scope = session_scope
            if session_scope.kind == "rejected":
                assert session_scope.reject is not None
                return EarlyExit(
                    events=_single_event_iter(
                        ErrorEvent(
                            error_code=session_scope.reject.code.value,
                            message=session_scope.reject.reason or "selected expert is unavailable",
                        )
                    ),
                    runtime=rt,
                    terminal_reason=TerminalReason.EARLY_EXIT,
                )

        if request.expert_recommend_decision is not None:
            await record_expert_gate_outcome(
                request.session_id,
                session_store=deps.session_store,
                decision=_GATE_OUTCOME[request.expert_recommend_decision],
            )

        last_gated_text, shown_ids = collect_recent_gate_context(tree)
        gate_decision = decide_gate(
            GateInput(
                header=tree.header,
                request=request,
                deps=deps,
                recovery_mode=recovery_mode,
                recommend_decision=request.expert_recommend_decision,
                last_gated_text=last_gated_text,
                shown_ids=shown_ids,
            )
        )
        if gate_decision.kind == "gate":
            user_entry = MessageEntry(
                id=generate_entry_id(set(tree.entries.keys())),
                parent_id=tree.leaf_id,
                timestamp=now_iso(),
                role="user",
                content=request.display_user_message or request.user_message,
                enriched_content=None,
                client_message_id=request.client_message_id,
                pending_expert_gate=True,
                metadata={
                    "gated_text": request.user_message,
                    "candidate_ids": [
                        candidate.id for candidate in gate_decision.candidates
                    ],
                },
            )
            await _append_without_ingest(deps, tree, user_entry)
            await record_expert_gate_outcome(
                request.session_id,
                session_store=deps.session_store,
                decision="gated",
            )
            return EarlyExit(
                events=_gate_exit_events(
                    ExpertRecommendGateEvent(
                        session_id=request.session_id,
                        message_entry_id=user_entry.id,
                        text=request.display_user_message or request.user_message,
                        attachments=_gate_attachments(request.attachments),
                        candidates=[
                            candidate.to_wire() for candidate in gate_decision.candidates
                        ],
                        client_message_id=request.client_message_id,
                        timeout_s=gate_decision.timeout_s,
                    ),
                    Done(),
                ),
                runtime=rt,
                terminal_reason=TerminalReason.EXPERT_GATE,
            )

        # ── Hook 收集 ──
        hook_context_injections: list[str] = []

        await deps.hooks.notify_run_start(request.session_id, self._control)
        if deps.hook_dispatcher is not None:
            hook_result = await deps.hook_dispatcher.dispatch(
                HookEvent.SESSION_START,
                {
                    "session_id": request.session_id,
                    "workspace_id": request.workspace_id,
                    "agent_id": request.agent_id,
                    "user_message": request.user_message,
                },
            )
            _log_hook_outcome(HookEvent.SESSION_START, hook_result)
            if hook_result.additional_context:
                hook_context_injections.append(hook_result.additional_context)
            if hook_result.decision == HookDecision.BLOCK:
                logger.warning(
                    "SessionStart hook returned block decision: %s",
                    hook_result.decision_reason,
                )

        effective_model = request.model or tree.header.model_override or deps.llm.default_model
        confirmation_continuation = bool(
            not recovery_mode
            and request.confirmation_decision is not None
            and existing_task_spec is not None
            and existing_task_runtime is not None
            and existing_task_runtime.state == "awaiting_confirmation"
        )
        denying_confirmation = bool(
            confirmation_continuation and request.confirmation_decision == "deny"
        )
        restoring_task = recovery_mode or confirmation_continuation
        restore_task_spec = recovered_task_spec if recovery_mode else existing_task_spec
        unresolved_confirmation = bool(
            not recovery_mode
            and request.confirmation_decision is not None
            and existing_task_runtime is not None
            and existing_task_runtime.state == "awaiting_confirmation"
            and existing_task_spec is None
        )
        if unresolved_confirmation:
            return EarlyExit(
                events=_single_event_iter(
                    ErrorEvent(
                        error_code="task_spec_missing",
                        message="待确认任务缺少持久化 TaskSpec，不能确认继续或新建任务。",
                    )
                ),
                runtime=rt,
                terminal_reason=TerminalReason.ERROR,
            )
        if restoring_task and restore_task_spec is None:
            return EarlyExit(
                events=_single_event_iter(
                    ErrorEvent(
                        error_code="task_spec_missing",
                        message="任务缺少持久化输入清单，不能继续执行。",
                    )
                ),
                runtime=rt,
                terminal_reason=TerminalReason.ERROR,
            )
        if restoring_task and not denying_confirmation:
            try:
                request.delivery_contracts = collect_contracts(
                    restore_task_spec.delivery_contracts
                )
            except UnknownDeliveryContractError as exc:
                return EarlyExit(
                    events=_single_event_iter(
                        ErrorEvent(
                            error_code=f"unknown_delivery_contract:{exc}",
                            message=f"任务引用了未注册的交付合同：{exc}",
                        )
                    ),
                    runtime=rt,
                    terminal_reason=TerminalReason.ERROR,
                )
        if restoring_task and not denying_confirmation:
            try:
                restored_refs = await asyncio.to_thread(
                    restore_attachment_refs,
                    restore_task_spec.attachment_refs,
                    workspace_path=resolved_ws_path,
                    session_root=session_dir_in(resolved_ws_path, request.session_id),
                )
            except AttachmentRestoreError as exc:
                return EarlyExit(
                    events=_single_event_iter(
                        ErrorEvent(
                            error_code=exc.code,
                            message=f"任务附件不可继续使用：{exc.path}（{exc.code}）",
                        )
                    ),
                    runtime=rt,
                    terminal_reason=TerminalReason.ERROR,
                )
            attachment_guidance = _attachment_policy(
                has_image_attachments=False,
                has_file_attachments=bool(restored_refs),
                user_message=request.user_message,
                workspace_path=resolved_ws_path,
                references=restored_refs,
                session_root=session_dir_in(resolved_ws_path, request.session_id),
            )
            attachment_decision = None
        elif denying_confirmation:
            # 拒绝只关闭旧任务，不读取原件、不重建工具附件。
            restored_refs = ()
            attachment_guidance = None
            attachment_decision = None
        else:
            attachment_decision = await asyncio.to_thread(
                route_attachments_for_turn,
                user_message=request.user_message,
                display_user_message=request.display_user_message,
                raw_attachments=request.attachments,
                workspace_path=resolved_ws_path,
                context_budget=deps.config.context.budget,
                referenced_files=request.referenced_files,
                session_id=request.session_id,
            )
        attachment_manifest = (
            ()
            if restoring_task or denying_confirmation
            else await asyncio.to_thread(
                build_attachment_manifest,
                attachment_decision.references,
                resolved_ws_path,
            )
        )
        if attachment_decision is not None and attachment_decision.downgraded_image_count > 0:
            logger.info(
                "routing %d image attachment(s) to read_image tool notes for %s",
                attachment_decision.downgraded_image_count,
                effective_model,
            )
        user_entry_content = (
            attachment_decision.display_content
            if attachment_decision is not None
            else request.display_user_message or request.user_message
        )
        user_llm_content = (
            attachment_decision.llm_content
            if attachment_decision is not None
            else request.user_message
        )

        # ── Trajectory bus + auditor: early setup ──
        _traj_scope = setup_trajectory_early(tree, request, deps)

        if not recovery_mode:
            source_entry = _find_user_entry_by_client_id(
                tree, request.client_message_id
            )
            existing_user_entry = source_entry
            if existing_user_entry is not None:
                existing_user_entry.content = user_entry_content
                existing_user_entry.enriched_content = (
                    user_llm_content if user_llm_content != user_entry_content else None
                )
                existing_user_entry.pending_expert_gate = False
                await _replace_entry(deps, tree, existing_user_entry)
                tree.leaf_id = existing_user_entry.id
            else:
                user_entry = MessageEntry(
                    id=generate_entry_id(set(tree.entries.keys())),
                    parent_id=tree.leaf_id,
                    timestamp=now_iso(),
                    role="user",
                    content=user_entry_content,
                    enriched_content=user_llm_content
                    if user_llm_content != user_entry_content
                    else None,
                    client_message_id=request.client_message_id,
                )
                await _append(deps, tree, user_entry)
                source_entry = user_entry

            _bind_source_user_entry(request, source_entry)

            # ── UserPromptSubmit hook ──
            if deps.hook_dispatcher is not None:
                hook_result = await deps.hook_dispatcher.dispatch(
                    HookEvent.USER_PROMPT_SUBMIT,
                    {
                        "session_id": request.session_id,
                        "workspace_id": request.workspace_id,
                        "agent_id": request.agent_id,
                        "user_message": request.user_message,
                        "attachments": request.attachments,
                    },
                )
                _log_hook_outcome(HookEvent.USER_PROMPT_SUBMIT, hook_result)
                if hook_result.additional_context:
                    hook_context_injections.append(hook_result.additional_context)
                if hook_result.decision == HookDecision.BLOCK:
                    block_reason = (
                        hook_result.decision_reason
                        or hook_result.stop_reason
                        or "提示构建被专家包钩子阻断"
                    )
                    await mark_task_blocked(rt, block_reason)
                    task_runtime = rt.task_runtime
                    done_event = await complete_no_tool_turn(
                        deps=deps,
                        request=request,
                        tree=tree,
                        session_messages=[{"role": "user", "content": request.user_message}],
                        append_entry=_append,
                        response_text=f"[expert hook] {block_reason}",
                        usage_totals={},
                    )
                    rt.active_skill_invocation = active_skill_invocation
                    rt.initial_task_spec = initial_task_spec
                    # ── EarlyExit path #1: Hook block ──
                    return EarlyExit(
                        events=_single_event_iter(done_event),
                        runtime=rt,
                        terminal_reason=TerminalReason.EARLY_EXIT,
                    )

            request.request_id = request.request_id or f"req_{generate_entry_id(set())}"

            # ── Confirmation handling ──
            # 处于等待确认态但未带决策，说明用户直接发了新消息：先显式阻断旧任务，
            # 再按新消息建任务。此前该分支不可达，旧任务会被静默覆盖且无审计记录。
            awaiting_confirmation_state = (
                existing_task_runtime.state
                if (
                    existing_task_runtime is not None
                    and existing_task_spec is not None
                    and existing_task_runtime.state == "awaiting_confirmation"
                )
                else None
            )
            if (
                awaiting_confirmation_state is not None
                and request.confirmation_decision is not None
            ):
                pending_confirmation_state = awaiting_confirmation_state
                pending_confirmation_response = request.confirmation_decision
                initial_task_spec = existing_task_spec
                request.task_id = initial_task_spec.task_id
                request.task_spec = initial_task_spec
                request.source_user_entry_id = initial_task_spec.source_user_entry_id
                request.designated_skills = list(initial_task_spec.designated_skills)
            else:
                if request.confirmation_decision is not None:
                    logger.warning(
                        (
                            "discarding stale confirmation_decision=%s "
                            "session_id=%s task_id=%s state=%s"
                        ),
                        request.confirmation_decision,
                        request.session_id,
                        existing_task_runtime.task_id
                        if existing_task_runtime is not None
                        else None,
                        existing_task_runtime.state if existing_task_runtime is not None else None,
                    )
                    request.confirmation_decision = None
                if awaiting_confirmation_state is not None and existing_task_runtime is not None:
                    abandon_mutation = _new_task_mutation(
                        existing_task_runtime,
                        actor_kind="system",
                        mutation_type="task.block",
                        patch=_build_runtime_mutation_patch(
                            existing_task_runtime,
                            extras={"reason": "用户发送新消息，放弃确认"},
                        ),
                    )
                    await _evaluate_and_apply_task_mutation(
                        deps=deps,
                        tree=tree,
                        snapshot=snapshot,
                        task_runtime=existing_task_runtime,
                        mutation=abandon_mutation,
                        evidence_records=evidence_ledger,
                    )
                initial_task_spec = await _apply_fresh_governance_fields(
                    deps=deps,
                    request=request,
                    tree=tree,
                    tool_workspace_path=resolved_ws_path,
                    session_scope=rt.session_scope,
                )
                initial_task_spec = initial_task_spec.model_copy(
                    update={
                        "attachment_refs": list(attachment_manifest),
                        "designated_skills": list(request.designated_skills),
                    }
                )
                request.task_spec = initial_task_spec
        else:
            initial_task_spec = request.task_spec

        projection = SessionProjectionEngine(tree)
        latest_review_decision = projection.task.get_latest_review_decision()
        persisted_task_runtime = projection.task.get_latest_task_runtime()
        task_runtime = snapshot.active_context.task_runtime
        if (
            (task_runtime is None or task_runtime.task_id != initial_task_spec.task_id)
            and persisted_task_runtime is not None
            and persisted_task_runtime.task_id == initial_task_spec.task_id
        ):
            task_runtime = persisted_task_runtime

        try:
            if (
                not recovery_mode
                and pending_confirmation_state is None
                and (task_runtime is None or task_runtime.task_id != initial_task_spec.task_id)
            ):
                task_runtime = await _bootstrap_entry_runtime(
                    deps=deps,
                    tree=tree,
                    task_spec=initial_task_spec,
                    workspace_id=request.workspace_id,
                    persist_runtime=False,
                )
            if recovery_mode and pending_confirmation_state is None and task_runtime is None:
                task_runtime = await _bootstrap_entry_runtime(
                    deps=deps,
                    tree=tree,
                    task_spec=initial_task_spec,
                    workspace_id=request.workspace_id,
                )
        except EntryRuntimeBootstrapError as exc:
            logger.warning(
                "entry_startup_unavailable session_id=%s task_id=%s reason_code=%s",
                request.session_id,
                initial_task_spec.task_id,
                exc.reason_code,
            )
            if task_runtime is not None and task_runtime.task_id == initial_task_spec.task_id:
                failed_runtime = task_runtime.model_copy(
                    update={
                        "state": "blocked",
                        "entry_resolution_status": "failed",
                        "updated_at_epoch_ms": int(time.time() * 1000),
                    }
                )
                await _persist_task_runtime_snapshot(deps, tree, task_runtime=failed_runtime)
            # ── EarlyExit path #2: Bootstrap error ──
            rt.active_skill_invocation = active_skill_invocation
            rt.initial_task_spec = initial_task_spec
            return EarlyExit(
                events=_single_event_iter(
                    ErrorEvent(error_code=exc.error_code, message=exc.user_message)
                ),
                runtime=rt,
                terminal_reason=TerminalReason.ERROR,
            )

        if task_runtime is None or task_runtime.task_id != initial_task_spec.task_id:
            task_runtime = _build_task_runtime_from_spec(
                task_spec=initial_task_spec,
                workspace_id=request.workspace_id,
            )
        else:
            task_runtime = _build_task_runtime_from_spec(
                task_spec=initial_task_spec,
                workspace_id=request.workspace_id,
                prior_runtime=task_runtime,
            )

        run_state = snapshot.run_state
        if not recovery_mode:
            run_state.run_id = request.request_id

            _tls = snapshot.run_state.tool_loop_state
            if _tls:
                # 冻结集合属于「本轮预算收尾」状态，随本轮预算一起归零。
                # 否则上一轮收尾时冻结的搜索工具会在新用户轮次继续隐藏，
                # 新问题看起来像「搜索工具不可用」。
                _tls["frozen_tools"] = []

            # kernel 级一次性护栏：新 run 起点重置。
            # 否则上一个 run 设的 finalize_injected=True 会阻止新 run 的收敛提示。
            _kernel = getattr(rt, "completion_kernel", None)
            if _kernel is not None:
                _kernel.finalize_injected = False

            run_state.loop_state.steps_spent = 0
            run_state.loop_state.tool_calls_spent = 0
            run_state.loop_state.tool_wrapup_step = -1
            # 新 run（含确认继续）重新起算墙钟；recovery_mode 在上方分支排除，
            # 必须保留持久化 started_at，不能因进程重启恢复已消耗预算。
            run_state.loop_state.started_at = 0.0
            # 重试计数同属本轮预算状态：新用户轮次整体归零，避免上一轮的
            # 空答复/文本化工具调用额度影响本轮判定。
            run_state.reset_retry_state()
            # run 时钟由 build_runtime 在装配时初始化为当前 epoch 墙钟。
        snapshot.worker_id = getattr(deps, "worker_id", None)
        run_state.current_phase = "prepare"

        if not recovery_mode and pending_confirmation_state is None:
            try:
                await _persist_task_runtime_snapshot(deps, tree, task_runtime=task_runtime)
            except Exception as exc:
                logger.warning(
                    "entry_runtime_persist_failed session_id=%s task_id=%s reason=%s",
                    request.session_id,
                    initial_task_spec.task_id,
                    getattr(exc, "reason_code", "snapshot_persist_failed"),
                )
                # ── EarlyExit path #3: Persist failure ──
                rt.active_skill_invocation = active_skill_invocation
                rt.initial_task_spec = initial_task_spec
                return EarlyExit(
                    events=_single_event_iter(
                        ErrorEvent(
                        error_code="entry_runtime_bootstrap_failed",
                        message="入口运行时引导失败",
                    )
                ),
                runtime=rt,
                terminal_reason=TerminalReason.ERROR,
            )
            # ── Preflight probe ──
            preflight_probe_event = None
            if initial_task_spec.preflight_probe is not None:
                preflight_probe_evidence = _build_preflight_probe_evidence(
                    task_runtime=task_runtime,
                )
                workspace_state_evidence = _build_workspace_state_evidence(
                    task_runtime=task_runtime,
                )
                await _persist_execution_evidence(
                    deps,
                    tree,
                    evidence=preflight_probe_evidence,
                )
                await _persist_execution_evidence(
                    deps,
                    tree,
                    evidence=workspace_state_evidence,
                )
                evidence_ledger.append(preflight_probe_evidence)
                evidence_ledger.append(workspace_state_evidence)
                preflight_probe_event = make_ledger_event(
                    session_id=request.session_id,
                    task_id=initial_task_spec.task_id,
                    turn_index=initial_task_spec.turn_index,
                    event_type="preflight_probe_completed",
                    summary=initial_task_spec.preflight_probe.summary,
                    actor="preflight_probe",
                    payload={
                        "request_id": request.request_id,
                        "mentioned_paths": initial_task_spec.preflight_probe.mentioned_paths,
                        "existing_paths": initial_task_spec.preflight_probe.existing_paths,
                        "critical_workspace_paths": (
                            initial_task_spec.preflight_probe.critical_workspace_paths
                        ),
                        "signals": [
                            signal.model_dump(mode="json")
                            for signal in initial_task_spec.preflight_probe.signals
                        ],
                    },
                )
                await _persist_decision_ledger_event(
                    deps,
                    tree,
                    event=preflight_probe_event,
                )

            task_interpreted_event = make_ledger_event(
                session_id=request.session_id,
                task_id=initial_task_spec.task_id,
                turn_index=initial_task_spec.turn_index,
                event_type="task_interpreted",
                summary="Task spec resolved.",
                payload={
                    "request_id": request.request_id,
                    "constraints": initial_task_spec.constraints,
                },
            )
            await _persist_decision_ledger_event(deps, tree, event=task_interpreted_event)

            assessment_event = None
            snapshot.active_context = snapshot.active_context.model_copy(
                update={
                    "request_id": request.request_id,
                    "task_id": initial_task_spec.task_id,
                    "task_runtime": task_runtime,
                    "decision_ledger_tail": [],
                }
            )
            if preflight_probe_event is not None:
                _append_decision_tail(snapshot, preflight_probe_event.event_id)
            _append_decision_tail(snapshot, task_interpreted_event.event_id)
            if assessment_event is not None:
                _append_decision_tail(snapshot, assessment_event.event_id)

        else:
            # ── Recovery mode ──
            decision = evaluate_resume_decision(snapshot)
            recovery_probe_result = run_recovery_probe(
                task_spec=initial_task_spec,
                workspace_path=resolved_ws_path,
                preflight_probe=initial_task_spec.preflight_probe,
            )
            task_runtime = task_runtime.model_copy(update={"pending_confirmation_reason": None})
            recovery_probe_evidence = _build_recovery_probe_evidence(
                task_runtime=task_runtime,
            )
            await _persist_execution_evidence(deps, tree, evidence=recovery_probe_evidence)
            evidence_ledger.append(recovery_probe_evidence)

            recovery_probe_event = make_ledger_event(
                session_id=request.session_id,
                task_id=initial_task_spec.task_id,
                turn_index=initial_task_spec.turn_index,
                event_type="recovery_probe_completed",
                summary=recovery_probe_result.summary,
                actor="recovery_probe",
                payload={
                    "request_id": request.request_id,
                    "baseline_source": recovery_probe_result.baseline_source,
                    "status": recovery_probe_result.status,
                    "checked_paths": recovery_probe_result.checked_paths,
                    "missing_paths": recovery_probe_result.missing_paths,
                    "signals": [
                        signal.model_dump(mode="json") for signal in recovery_probe_result.signals
                    ],
                },
            )
            await _persist_decision_ledger_event(deps, tree, event=recovery_probe_event)

            takeover_event = make_ledger_event(
                session_id=request.session_id,
                task_id=initial_task_spec.task_id,
                turn_index=initial_task_spec.turn_index,
                event_type="run_takeover_started",
                summary=(
                    f"Worker {getattr(deps, 'worker_id', 'unknown')} is resuming run "
                    f"{request.recovery_run_id} after owner "
                    f"{request.recovery_owner_worker_id} became unavailable."
                ),
                payload={
                    "request_id": request.request_id,
                    "recovery_reason": request.recovery_reason or "admin_takeover",
                    "previous_owner_worker_id": request.recovery_owner_worker_id,
                    "resume_disposition": decision.disposition.value,
                    "resume_reason_code": decision.reason_code,
                    "recovery_probe_required": recovery_probe_required(decision),
                },
            )
            await _persist_decision_ledger_event(deps, tree, event=takeover_event)

            if recovery_probe_result.status == "blocked":
                recovery_mutation = _new_task_mutation(
                    task_runtime,
                    actor_kind="recovery",
                    mutation_type="task.block",
                    patch=_build_runtime_mutation_patch(
                        task_runtime,
                        extras={"reason": recovery_probe_result.summary},
                    ),
                    evidence_ids=[recovery_probe_evidence.evidence_id],
                    caused_by_event_id=recovery_probe_event.event_id,
                )
            else:
                recovery_mutation = _new_task_mutation(
                    task_runtime,
                    actor_kind="recovery",
                    mutation_type="task.resume_probe_completed",
                    patch=_build_runtime_mutation_patch(
                        task_runtime,
                        extras={
                            "resume_state": (
                                "awaiting_confirmation"
                                if recovery_probe_result.status == "degraded"
                                else "executing"
                            ),
                            "reason": (
                                recovery_probe_result.summary
                                if recovery_probe_result.status == "degraded"
                                else None
                            ),
                        },
                    ),
                    evidence_ids=[recovery_probe_evidence.evidence_id],
                    caused_by_event_id=recovery_probe_event.event_id,
                )

            task_runtime, accepted, reason_code = await _evaluate_and_apply_task_mutation(
                deps=deps,
                tree=tree,
                snapshot=snapshot,
                task_runtime=task_runtime,
                mutation=recovery_mutation,
                evidence_records=evidence_ledger,
            )
            if not accepted:
                raise RuntimeError(f"recovery probe mutation rejected: {reason_code}")

            snapshot.active_context = snapshot.active_context.model_copy(
                update={
                    "request_id": request.request_id,
                    "task_id": initial_task_spec.task_id,
                    "task_runtime": task_runtime,
                }
            )
            _append_decision_tail(snapshot, recovery_probe_event.event_id)
            _append_decision_tail(snapshot, takeover_event.event_id)

        # ── RecoveryPolicy + confirmation handling ──
        # 恢复链载体（初始值取自 run_state.recovery_state，内核与压缩重启
        # 共用同一份链）。
        recovery = RecoveryPolicy(
            limit=int(deps.config.run_loop.recovery_chain_limit),
            chain=run_state.recovery_state.chain,
        )
        rt.recovery = recovery

        confirmation_messages = [{"role": "user", "content": request.user_message}]

        if pending_confirmation_state is not None:
            if pending_confirmation_response == "deny":
                deny_reason = "用户拒绝人工确认，任务已停止。"
                block_mutation = _new_task_mutation(
                    task_runtime,
                    actor_kind="system",
                    mutation_type="task.block",
                    patch=_build_runtime_mutation_patch(
                        task_runtime,
                        extras={"reason": deny_reason},
                    ),
                )
                task_runtime, _accepted, _reason = await _evaluate_and_apply_task_mutation(
                    deps=deps,
                    tree=tree,
                    snapshot=snapshot,
                    task_runtime=task_runtime,
                    mutation=block_mutation,
                    evidence_records=evidence_ledger,
                )
                _set_resume_boundary(snapshot, boundary=ResumeBoundary.BEFORE_MODEL_CALL)
                await persist_snapshot_fn(rt)
                done_event = await complete_no_tool_turn(
                    deps=deps,
                    request=request,
                    tree=tree,
                    session_messages=confirmation_messages,
                    append_entry=_append,
                    response_text=deny_reason,
                    usage_totals={},
                )
                # ── EarlyExit path #4: Confirmation deny ──
                rt.tool_ctx = tool_ctx
                rt.ownership_lease = ownership_lease
                rt.active_skill_invocation = active_skill_invocation
                rt.initial_task_spec = initial_task_spec
                return EarlyExit(
                    events=_single_event_iter(done_event),
                    runtime=rt,
                    terminal_reason=TerminalReason.EARLY_EXIT,
                )

            # approve：确认可能跨越多轮，落库前重跑工作区校验。
            # 目标路径已消失的任务不允许带着旧证据继续执行。
            confirmation_probe = run_recovery_probe(
                task_spec=initial_task_spec,
                workspace_path=resolved_ws_path,
                preflight_probe=initial_task_spec.preflight_probe,
            )
            probe_evidence = _build_recovery_probe_evidence(task_runtime=task_runtime)
            await _persist_execution_evidence(deps, tree, evidence=probe_evidence)
            evidence_ledger.append(probe_evidence)
            probe_event = make_ledger_event(
                session_id=request.session_id,
                task_id=initial_task_spec.task_id,
                turn_index=initial_task_spec.turn_index,
                event_type="confirmation_probe_completed",
                summary=confirmation_probe.summary,
                actor="confirmation_probe",
                payload={
                    "request_id": request.request_id,
                    "confirmation_state": pending_confirmation_state,
                    "status": confirmation_probe.status,
                    "baseline_source": confirmation_probe.baseline_source,
                    "checked_paths": confirmation_probe.checked_paths,
                    "missing_paths": confirmation_probe.missing_paths,
                    "signals": [
                        signal.model_dump(mode="json") for signal in confirmation_probe.signals
                    ],
                },
            )
            await _persist_decision_ledger_event(deps, tree, event=probe_event)
            _append_decision_tail(snapshot, probe_event.event_id)

            if confirmation_probe.status == "blocked":
                blocked_reason = f"确认前工作区校验未通过，任务已停止：{confirmation_probe.summary}"
                block_mutation = _new_task_mutation(
                    task_runtime,
                    actor_kind="system",
                    mutation_type="task.block",
                    patch=_build_runtime_mutation_patch(
                        task_runtime,
                        extras={"reason": blocked_reason},
                    ),
                    evidence_ids=[probe_evidence.evidence_id],
                    caused_by_event_id=probe_event.event_id,
                )
                await _evaluate_and_apply_task_mutation(
                    deps=deps,
                    tree=tree,
                    snapshot=snapshot,
                    task_runtime=task_runtime,
                    mutation=block_mutation,
                    evidence_records=evidence_ledger,
                )
                _set_resume_boundary(snapshot, boundary=ResumeBoundary.BEFORE_MODEL_CALL)
                await persist_snapshot_fn(rt)
                done_event = await complete_no_tool_turn(
                    deps=deps,
                    request=request,
                    tree=tree,
                    session_messages=confirmation_messages,
                    append_entry=_append,
                    response_text=blocked_reason,
                    usage_totals={},
                )
                rt.tool_ctx = tool_ctx
                rt.ownership_lease = ownership_lease
                rt.active_skill_invocation = active_skill_invocation
                rt.initial_task_spec = initial_task_spec
                return EarlyExit(
                    events=_single_event_iter(done_event),
                    runtime=rt,
                    terminal_reason=TerminalReason.EARLY_EXIT,
                )

            # ready / degraded 均放行；degraded 的事实已记入 probe_event。
            resume_mutation = _new_task_mutation(
                task_runtime,
                actor_kind="system",
                mutation_type="task.confirmation_resolved",
                patch=_build_runtime_mutation_patch(task_runtime),
                evidence_ids=[probe_evidence.evidence_id],
                caused_by_event_id=probe_event.event_id,
            )
            task_runtime, _accepted, _reason = await _evaluate_and_apply_task_mutation(
                deps=deps,
                tree=tree,
                snapshot=snapshot,
                task_runtime=task_runtime,
                mutation=resume_mutation,
                evidence_records=evidence_ledger,
            )

        if request.sandbox_policy is None:
            raise RuntimeError(
                "run_agent_stream requires request.sandbox_policy "
                "to be resolved before ToolContext construction"
            )

        _sandbox_tier = _resolve_request_sandbox_tier(request)
        _workspace_tag = _resolve_workspace_tag(request)
        # 前面所有分支都已确保 request_id 有值（新请求生成 / 恢复用 recovery_run_id）。
        request_id = request.request_id or f"req_{generate_entry_id(set())}"
        request.request_id = request_id

        tool_ctx = ToolContext(
            workspace_id=request.workspace_id,
            workspace_path=resolved_ws_path,
            workspace_root=str(resolved_ws_path),
            session_id=request.session_id,
            turn_state=snapshot.turn_state,
            expert_id=tree.header.expert_id,
            sandbox_policy=request.sandbox_policy,
            abort=abort_event,
            user_id=request.user_id,
            user_profile=request.user_profile,
            request_id=request_id,
            task_id=initial_task_spec.task_id,
            run_deadline_at=None,
            completion_state=rt.completion_state,
            task_spec=initial_task_spec,
            attachment_refs=(
                restored_refs if restoring_task else attachment_decision.references
            ),
            task_runtime=ParallelTaskExtras(
                parallel_task_store=deps.parallel_task_store,
            ),
            hook_registry=deps.hooks if deps.hooks is not None else None,
            hook_dispatcher=getattr(deps, "hook_dispatcher", None),
            capability_catalog=deps.capability_catalog
            if deps.capability_catalog is not None
            else None,
            task_manager=deps.task_manager,
            session_store=deps.session_store,
            session_tree=tree,
            mcp_death_handler=deps.callbacks.on_mcp_death if deps.callbacks is not None else None,
            mcp_runtime_manager=deps.expert.runtime_mcp_manager,
            context_engine=deps.context_engine,
            channel=deps.channel,
            # 无人值守与「无会话队列」等价：两者都不存在能回答提问的人。
            # 前者是定时任务（有队列但没人），后者是 CLI/测试。
            # 置 headless 后 HeadlessModeReducer 摘除 requires_interactive_user
            # 工具，模型既看不到也无法调用一个注定无人应答的提问工具。
            headless=request.unattended or deps.session_queue is None,
            current_sandbox_tier=_sandbox_tier,
            runtime=deps.runtime_client,
            workspace_tag=_workspace_tag,
        )
        if deps.expert.environment_catalog is not None:
            tool_ctx.capability_policy = (
                deps.expert.environment_catalog.snapshot().capability_policy
            )
        get_team_registry(tool_ctx, create=True)

        session_scope = rt.session_scope
        if session_scope is not None:
            tool_ctx.session_scope = session_scope
            if session_scope.kind == "expert" and session_scope.expert_type == "team":
                # rt.session_scope 只在 catalog 存在时构建（见 _prepare 起始处）。
                assert deps.expert.environment_catalog is not None
                assert session_scope.expert is not None
                catalog = deps.expert.environment_catalog.snapshot()
                team_manifest = load_team_manifest(session_scope.expert)
                team_info = team_manifest.team_info
                if team_info is None:
                    raise RuntimeError("active team expert has no teamInfo")
                if deps.capability_catalog is None:
                    raise RuntimeError("active team capability catalog is not configured")
                registration = await TeamCreateTool(
                    expert_registry=catalog.expert_registry,
                    capability_catalog=deps.capability_catalog,
                ).register(
                    request_id,
                    tool_ctx,
                    team_name=team_manifest.name,
                    lead=team_info.lead_agent,
                    caller=team_info.lead_agent,
                )
                if registration.is_error:
                    detail = registration.metadata or {}
                    code = detail.get("code", "TEAM_PACKAGE_INVALID")
                    raise RuntimeError(f"active team registration failed ({code}): {detail}")

        getter = getattr(deps.context_engine, "get_session_state", None)
        if callable(getter):
            try:
                tool_ctx.session_state = getter(request.session_id)
            except Exception:
                logger.debug(
                    "runner.tool_ctx.session_state unavailable session=%s",
                    request.session_id,
                    exc_info=True,
                )

        _progress_sink = deps.callbacks.on_subagent_progress if deps.callbacks is not None else None
        if _progress_sink is not None:
            tool_ctx.subagent_progress_sink = _progress_sink
        _terminal_sink = deps.callbacks.on_subagent_terminal if deps.callbacks is not None else None
        if _terminal_sink is not None:
            tool_ctx.subagent_terminal_sink = _terminal_sink

        for key, value in request.tool_context_extras.items():
            if hasattr(tool_ctx, key):
                setattr(tool_ctx, key, value)

        # ── Skill/expert activation ──
        if active_skill_invocation is not None:
            project_active_skill_invocation(
                request=request,
                snapshot=snapshot,
                tool_ctx=tool_ctx,
                skill_invocation=active_skill_invocation,
            )

        # ── Command identity projection ──
        _pending_cmd = request.tool_context_extras.get("pending_command_identity")
        if _pending_cmd is not None and active_skill_invocation is None:
            _cmd_name = _pending_cmd["skill_name"]
            _cmd_owner = _pending_cmd.get("expert_name")
            _cmd_invocation = SkillInvocationState(
                skill_name=_cmd_name,
                identities=[SkillIdentity(name=_cmd_name, expert_name=_cmd_owner)],
                is_active=True,
                clear_after_terminal_result=True,
                invocation_context="command",
            )
            project_active_skill_invocation(
                request=request,
                snapshot=snapshot,
                tool_ctx=tool_ctx,
                skill_invocation=_cmd_invocation,
            )

        # ── Designated skills activation ──
        # 用户本轮显式选了卡片就激活，与既有 active invocation（如持久化专家包）
        # 合并在 _merge_invocations 里完成，避免「上轮专家包把本轮技能挡住」。
        if request.designated_skills and _pending_cmd is None:
            try:
                active_skill_invocation = await self._activate_designated_skills(
                    request,
                    deps,
                    resolved_ws_path,
                    snapshot,
                    tool_ctx,
                    active_skill_invocation,
                    hook_context_injections,
                    persisted_contracts=(
                        tuple(restore_task_spec.delivery_contracts)
                        if restoring_task
                        else None
                    ),
                )
            except SkillActivationError as exc:
                rt.active_skill_invocation = active_skill_invocation
                rt.initial_task_spec = initial_task_spec
                return EarlyExit(
                    events=_single_event_iter(
                        ErrorEvent(error_code=exc.error_code, message=str(exc))
                    ),
                    runtime=rt,
                    terminal_reason=TerminalReason.EARLY_EXIT,
                )

        # ── Auto-activated skill (gesture / single search match) ──
        # Resolve auto-activation directly here (run start, before the loop)
        # through the same build_skill_execution path as designated skills so
        # the invocation state, allowed-tools policy and skill prompt fragment
        # are all set. Must run in the preparer — the turn-preparation layer
        # executes later (per-iteration) and cannot feed state back here.
        request.auto_activation = None
        if (
            active_skill_invocation is None
            and _pending_cmd is None
            and not request.designated_skills
            and not restoring_task
        ):
            try:
                from prismclaw.engine.execution.query._turn_helpers import (
                    _try_auto_activate_skill,
                )

                _auto_skill_view = tool_ctx.skill_view()
                _auto_activation = _try_auto_activate_skill(
                    user_message=request.user_message,
                    capability_catalog=getattr(deps, "capability_catalog", None),
                    view=_auto_skill_view,
                    workspace_path=str(resolved_ws_path),
                )
            except SkillActivationError as exc:
                rt.active_skill_invocation = active_skill_invocation
                rt.initial_task_spec = initial_task_spec
                return EarlyExit(
                    events=_single_event_iter(
                        ErrorEvent(error_code=exc.error_code, message=str(exc))
                    ),
                    runtime=rt,
                    terminal_reason=TerminalReason.ERROR,
                )
            except Exception:
                _auto_activation = None  # best-effort; never block run start
            _auto_artifact = _auto_activation.artifact if _auto_activation is not None else None
            _auto_inv = _auto_artifact.skill_invocation if _auto_artifact is not None else None
            _auto_skill_name = _auto_inv.skill_name if _auto_inv is not None else None
            if isinstance(_auto_skill_name, str) and _auto_skill_name:
                assert _auto_activation is not None
                _auto_invocation = SkillInvocation(
                    skill_name=_auto_skill_name,
                    task_context=request.user_message,
                    source="user",
                )
                # 手势（source="user"）就是用户显式指定技能，交付契约与
                # designated_skills 同等对待——否则 `/review` 这类入口技能
                # 激活了却拿不到契约，终态门禁与 outbox 独占写整条失效。
                # 先算后挂：契约名拼错必须启动即失败（放在下面的 best-effort
                # 兜底之外），但**挂到 request 必须在激活成功之后**——解析失败
                # 时本轮没有技能在跑，挂上契约只会让终态门禁等一个没人产出的
                # 交付物。
                try:
                    _auto_contracts = contracts_for_auto_activation(
                        _auto_skill_view, _auto_activation
                    )
                except UnknownDeliveryContractError as exc:
                    rt.active_skill_invocation = active_skill_invocation
                    rt.initial_task_spec = initial_task_spec
                    return EarlyExit(
                        events=_single_event_iter(
                            ErrorEvent(
                            error_code=f"unknown_delivery_contract:{exc}",
                            message=str(exc),
                        )
                    ),
                    runtime=rt,
                    terminal_reason=TerminalReason.ERROR,
                )
                _auto_strategy = None
                try:
                    _skill_rt = getattr(deps, "skill_runtime", None)
                    if _skill_rt is not None:
                        _auto_strategy = _skill_rt.build_skill_execution(
                            _auto_invocation,
                            workspace_path=resolved_ws_path,
                            resolved_entry=_auto_activation.resolved_entry,
                            skill_view=_auto_skill_view,
                        )
                        if _auto_strategy.invocation_state is not None:
                            project_active_skill_invocation(
                                request=request,
                                snapshot=snapshot,
                                tool_ctx=tool_ctx,
                                skill_invocation=_auto_strategy.invocation_state,
                            )
                            active_skill_invocation = _auto_strategy.invocation_state
                            # 契约与激活状态同点挂载：两者要么一起成立，要么都没有。
                            request.delivery_contracts = _auto_contracts
                        if _auto_strategy.append_messages:
                            for _am in _auto_strategy.append_messages:
                                _am_content = _am.get("content", "")
                                if _am_content:
                                    hook_context_injections.append(_am_content)
                        request.auto_activation = _auto_artifact
                except LookupError:
                    logger.info(
                        "auto_activated_skill_not_found: skill=%s session=%s",
                        _auto_skill_name,
                        request.session_id,
                    )
                except Exception:
                    logger.warning(
                        "auto_activated_skill_activation_failed: skill=%s session=%s",
                        _auto_skill_name,
                        request.session_id,
                        exc_info=True,
                    )
                if (
                    _auto_strategy is not None
                    and _auto_strategy.invocation_state is not None
                ):
                    self._record_startup_activation(
                        request=request,
                        snapshot=snapshot,
                        entry=_auto_activation.resolved_entry,
                        state=_auto_strategy.invocation_state,
                        messages=_auto_strategy.append_messages,
                        tool_ctx=tool_ctx,
                        registry=deps.tools,
                    )

        if restoring_task:
            # 自动技能可能只留下 contracts、没有 designated_skills；所有激活
            # 分支结束后统一以持久 TaskSpec 为准，避免空列表覆盖原验收条件。
            request.delivery_contracts = tuple(initial_task_spec.delivery_contracts)
        initial_task_spec = initial_task_spec.model_copy(
            update={
                "designated_skills": list(request.designated_skills),
                "delivery_contracts": list(request.delivery_contracts),
            }
        )
        request.task_spec = initial_task_spec
        await _persist_task_spec_snapshot(deps, tree, task_spec=initial_task_spec)

        # ── Missing referenced files ──
        # 有效 @文件已并入 attachment refs 清单；这里只披露失效路径，避免重复
        # 注入同一份文件说明。失效引用不阻断用户请求。
        if not restoring_task and request.referenced_files:
            _missing_lines: list[str] = []
            for _rf in dict.fromkeys(p.strip() for p in request.referenced_files if p.strip()):
                try:
                    _missing = not resolve_attachment_path(
                        resolved_ws_path, _rf
                    ).is_file()
                except WorkspaceBoundaryError:
                    _missing = True
                if _missing:
                    _missing_lines.append(f"- {_rf}（文件不存在、已移动或不是可读文件）")
            if _missing_lines:
                hook_context_injections.append(
                    "以下显式引用未能解析为可用附件：\n" + "\n".join(_missing_lines)
                )

        # ── PrismDoc 上下文回流（§5.3 / §16，P3-05 / P3-06）──
        # 复用既有 hook_context_injections 通道（SystemReminderProjection → 既有
        # 预算设施），不另造 ContextBlock 构造链；全程只读派生，不回写真相源（I5）。
        from prismclaw.engine.document import (
            build_document_context,
            build_document_context_unavailable,
            build_quote_context,
        )

        if request.active_doc_id:
            # V2 §7.2：文档上下文直读 store，卸载到线程，避免阻塞 async 事件循环。
            _doc_ctx = await asyncio.to_thread(
                build_document_context,
                workspace_root=resolved_ws_path,
                session_id=request.session_id,
                doc_id=request.active_doc_id,
                user_id=request.user_id,
                client_revision=request.doc_head_revision,
                client_hash=request.doc_head_hash,
            )
            # 同一轮显式引用优先于自动摘要，避免同一片段重复计入预算（§5.3）。
            if _doc_ctx and not request.referenced_doc_quotes:
                hook_context_injections.append(_doc_ctx)
            elif _doc_ctx is None:
                hook_context_injections.append(
                    build_document_context_unavailable(request.active_doc_id)
                )
        if request.referenced_doc_quotes:
            _quote_ctx = await asyncio.to_thread(
                build_quote_context,
                workspace_root=resolved_ws_path,
                session_id=request.session_id,
                quote_ids=request.referenced_doc_quotes,
                user_id=request.user_id,
            )
            if _quote_ctx:
                hook_context_injections.append(_quote_ctx)

        project_preservation_runtime(
            request=request,
            snapshot=snapshot,
            tool_ctx=tool_ctx,
        )
        rt.tool_ctx = tool_ctx
        rt.tool_workspace_path = resolved_ws_path

        # 先持久化完整 TaskSpec，再发布 active run 快照并领取 ownership。
        # 否则两步之间崩溃会留下“可恢复但合同为空”的 active_context。
        rt.task_runtime = task_runtime
        rt.initial_task_spec = initial_task_spec
        _set_resume_boundary(snapshot, boundary=ResumeBoundary.BEFORE_MODEL_CALL)
        await persist_snapshot_fn(rt)
        if recovery_mode:
            ownership_lease = await _takeover_run_ownership(
                snapshot,
                deps,
                expected_owner_worker_id=request.recovery_owner_worker_id or "",
            )
        else:
            ownership_lease = await _claim_run_ownership(snapshot, deps)

        # ── State machine ──
        rt.state_machine = RunStateMachine(run_state)
        rt.run_state = run_state
        rt.iteration = run_state.loop_state.steps_spent

        _pending_queue = PendingMessageQueue()

        for _hook_ctx in hook_context_injections:
            _pending_queue.append(SystemReminderProjection.text_reminder(_hook_ctx))
        rt.pending_messages = _pending_queue.snapshot() or []

        # ── Trajectory setup_main ──
        _traj_scope.setup_main(request)
        rt.traj_scope = _traj_scope

        rt.task_runtime = task_runtime
        rt.initial_task_spec = initial_task_spec
        rt.tool_ctx = tool_ctx
        rt.active_skill_invocation = active_skill_invocation
        rt.ownership_lease = ownership_lease
        rt.recovery = recovery
        rt.effective_model = effective_model
        rt.latest_review_decision = latest_review_decision
        rt.attachment_guidance = (
            attachment_guidance
            if restoring_task
            else attachment_decision.attachment_guidance
        )
        return rt

    # ── Private helpers for skill/expert activation ──

    @staticmethod
    def _record_startup_activation(
        *,
        request: RunRequest,
        snapshot: RunSnapshot,
        entry: SkillCatalogEntry,
        state: SkillInvocationState,
        messages: list[dict[str, Any]],
        tool_ctx: ToolContext,
        registry: ToolRegistry,
    ) -> None:
        scope = tool_ctx.session_scope
        normalized_tools = normalize_skill_allowed_tools(
            registry,
            state.allowed_tools_override,
            allowed_tool_owners=scope.tool_owners if scope is not None else None,
        )
        state.allowed_tools_override = normalized_tools
        record_skill_activation(
            snapshot=snapshot,
            identity=state.identities[0],
            entry=entry,
            append_messages=messages,
            agent_id=request.agent_id,
            execution_mode=str(entry.manifest.execution_mode),
            allowed_tools=state.allowed_tools_override,
            session_id=request.session_id,
        )

    @staticmethod
    def _merge_invocations(
        base: SkillInvocationState | None,
        states: list[SkillInvocationState],
    ) -> SkillInvocationState | None:
        """把多个技能/专家状态合成引擎唯一读取的 active_invocation。

        各自激活时已把 prompt 片段写进注入队列、把记录写进
        ``invoked_skill_state.records``；这里只合并身份与工具策略：
        - 名称：多个技能用「, 」连接，供 <active_skill> 与 bash 缓存目录使用；
        - allowed_tools：取并集；任一技能未限制则整体不限制（否则会误锁另
          一个技能需要的工具）。
        """
        ordered: list[SkillInvocationState] = []
        seen: set[SkillIdentity] = set()
        for state in ([base] if base is not None else []) + states:
            if state is None:
                continue
            fresh = [identity for identity in state.identities if identity not in seen]
            if state.identities and not fresh:
                continue
            seen.update(fresh)
            if fresh != state.identities:
                state = state.model_copy(update={"identities": fresh})
            ordered.append(state)
        if not ordered:
            return None

        identities = list(
            dict.fromkeys(identity for state in ordered for identity in state.identities)
        )
        skill_names = list(dict.fromkeys(state.skill_name for state in ordered))
        overrides = [s.allowed_tools_override for s in ordered]
        if any(o is None for o in overrides):
            merged_tools = None
        else:
            merged_tools = list(dict.fromkeys(t for o in overrides for t in (o or [])))

        return ordered[0].model_copy(
            update={
                "skill_name": ", ".join(skill_names),
                "identities": identities,
                "allowed_tools_override": merged_tools,
                "is_active": True,
                # 任一技能按轮次清理 → 合成态也清理；专家记录本身是持久的，不受影响。
                "clear_after_terminal_result": any(s.clear_after_terminal_result for s in ordered),
                "invocation_context": (
                    "skill"
                    if any(s.invocation_context == "skill" for s in ordered)
                    else ordered[0].invocation_context
                ),
            }
        )

    async def _activate_designated_skills(
        self,
        request: RunRequest,
        deps: AgentRunnerDeps,
        resolved_ws_path: Path,
        snapshot: RunSnapshot,
        tool_ctx: ToolContext,
        active_skill_invocation: SkillInvocationState | None,
        hook_context_injections: list[str],
        *,
        persisted_contracts: tuple[str, ...] | None = None,
    ) -> SkillInvocationState | None:
        """逐个激活 designated_skills，返回合并后的 active_skill_invocation。"""
        view = tool_ctx.skill_view()
        states: list[SkillInvocationState] = []
        activated: list[
            tuple[SkillInvocationState, SkillCatalogEntry, list[dict[str, Any]]]
        ] = []
        resolved_by_name: dict[str, SkillManifest] = {}
        for skill_ref in dict.fromkeys(n for n in request.designated_skills if n):
            manifest, error_code = resolve_designated_in_scope(view, skill_ref)
            if manifest is None:
                logger.warning(
                    "designated_skill_not_in_scope: %s session=%s",
                    error_code,
                    request.session_id,
                )
                raise SkillActivationError(error_code)
            previous = resolved_by_name.get(manifest.name)
            if previous is not None:
                if previous is manifest:
                    continue
                error_code = f"skill_name_conflict:{manifest.name}"
                logger.warning(
                    "designated_skill_name_conflict: %s session=%s",
                    error_code,
                    request.session_id,
                )
                raise SkillActivationError(error_code)
            resolved_by_name[manifest.name] = manifest

        # 新任务从当前技能 manifest 建立契约；恢复只校验并沿用 TaskSpec，
        # 不能因技能包更新或当前解析结果不同而改写原任务的验收条件。
        try:
            request.delivery_contracts = (
                collect_contracts(
                    manifest.delivery_contract
                    for manifest in resolved_by_name.values()
                )
                if persisted_contracts is None
                else collect_contracts(persisted_contracts)
            )
        except UnknownDeliveryContractError as exc:
            raise SkillActivationError(
                f"unknown_delivery_contract:{exc}"
            ) from exc

        # 先完成整批解析，避免后续冲突时已注入前一个技能的提示或状态。
        for skill_name, manifest in resolved_by_name.items():
            resolved_entry = entry_for_manifest(tool_ctx.capability_catalog, manifest)
            _desig_invocation = SkillInvocation(
                skill_name=skill_name,
                task_context=request.user_message,
                source="user",
            )
            try:
                _skill_rt = getattr(deps, "skill_runtime", None)
                if _skill_rt is not None:
                    _desig_strategy = _skill_rt.build_skill_execution(
                        _desig_invocation,
                        workspace_path=resolved_ws_path,
                        resolved_entry=resolved_entry,
                        skill_view=view,
                    )
                    if _desig_strategy.invocation_state is not None:
                        states.append(_desig_strategy.invocation_state)
                        activated.append(
                            (
                                _desig_strategy.invocation_state,
                                resolved_entry,
                                _desig_strategy.append_messages,
                            )
                        )
                    if _desig_strategy.append_messages:
                        for _am in _desig_strategy.append_messages:
                            _am_content = _am.get("content", "")
                            if _am_content:
                                hook_context_injections.append(_am_content)
                else:
                    logger.warning(
                        "designated_skill_fallback: skill_runtime unavailable, "
                        "setting invocation state only for skill=%s",
                        skill_name,
                    )
                    fallback_state = SkillInvocationState(
                        skill_name=skill_name,
                        identities=[SkillIdentity.from_entry(resolved_entry)],
                        is_active=True,
                        clear_after_terminal_result=True,
                        invocation_context="skill",
                    )
                    states.append(fallback_state)
                    activated.append((fallback_state, resolved_entry, []))
            except LookupError:
                logger.warning(
                    "designated_skill_not_found: skill=%s session=%s",
                    skill_name,
                    request.session_id,
                )
            except Exception:
                logger.warning(
                    "designated_skill_activation_failed: skill=%s session=%s",
                    skill_name,
                    request.session_id,
                    exc_info=True,
                )

        # 审计属于已成功解析的激活事实，不与上面的 best-effort 正文加载共用
        # 异常兜底，避免记录失败被吞成“技能未激活”。
        for state, resolved_entry, messages in activated:
            self._record_startup_activation(
                request=request,
                snapshot=snapshot,
                entry=resolved_entry,
                state=state,
                messages=messages,
                tool_ctx=tool_ctx,
                registry=deps.tools,
            )

        merged = self._merge_invocations(active_skill_invocation, states)
        if merged is not None:
            project_active_skill_invocation(
                request=request,
                snapshot=snapshot,
                tool_ctx=tool_ctx,
                skill_invocation=merged,
            )
        return merged


# ---------------------------------------------------------------------------
# Helper: single-event async iterator
# ---------------------------------------------------------------------------


async def _single_event_iter(event: AgentEvent) -> AsyncIterator[AgentEvent]:
    """Yield a single event as an async iterator, for EarlyExit paths."""
    yield event


async def _gate_exit_events(*events: AgentEvent) -> AsyncIterator[AgentEvent]:
    """Yield gate notification then terminal Done, in that exact order."""
    for event in events:
        yield event
