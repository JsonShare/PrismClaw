"""tools — 工具执行前回调与 execute_tools 主体。

由 ``build_loop_config`` 绑定到 ExecutePort：
- ``gate_tool_call``：冻结签名 + 安全门
- ``execute_tools``：工具执行主流程（执行 → 证据 → 投影 → 落树）

所有运行期依赖通过 ``rt: LoopRuntime`` 显式访问。完成裁决全权由
``CompletionKernel`` 负责——契约 satisfied 后等待模型给出最终答复；
收敛提示只提示收尾，不替代内核裁决。
"""

from __future__ import annotations

import contextlib
import logging
import posixpath
from collections.abc import AsyncIterator
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from prismclaw.engine.execution.dispatch.call_handling import ParsedToolCall

from prismclaw.engine.execution.loop._loop_helpers import (
    _close_orphaned_tool_calls,
    _persist_blocked_tool_results,
    compute_tool_signature,
)
from prismclaw.engine.execution.loop.runtime import LoopRuntime
from prismclaw.engine.execution.loop.types import (
    AfterToolCallContext,
    AfterToolCallResult,
    BeforeToolCallContext,
    BeforeToolCallResult,
    RunLoopState,
)
from prismclaw.schema.content.streaming import ErrorEvent
from prismclaw.schema.llm.types import LLMResponse

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# gate_tool_call：写路径门
# ---------------------------------------------------------------------------


# 会写文件的工具：两个写路径门（.pdoc 只走 document.patch / 交付型 outbox 独占）
# 共用同一集合，避免两处各自维护 "write"/"edit" 字面量而漏改。
_FILE_WRITE_TOOLS = frozenset({"write", "edit"})


def _document_patch_in_tool_surface(rt: LoopRuntime) -> bool:
    """document.patch 是否在本会话当前可执行工具面。

    与 ``gate_tool_call`` 步骤 0 的执行授权检查同源：``ToolContext.callable_tools``
    是 ``prepare_next_turn`` 每轮 LLM 调用前经 ``resolve_registry_tool_governance``
    （含专家 ``ToolSurface`` 收窄）解析后回填的当前轮可执行工具集，
    ``denied_execution_reason`` 是其唯一裁决入口。治理快照未装配
    （callable_tools 为 None 的 headless/单测）时退回注册表存在性；
    rt 未带 deps（纯夹具）时保守判否——门禁消息绝不指向不存在的通道。
    """
    deps = getattr(rt, "deps", None)
    registry = getattr(deps, "tools", None)
    get_tool = getattr(registry, "get", None)
    if not callable(get_tool) or get_tool("document.patch") is None:
        return False
    from prismclaw.engine.execution.dispatch.tool_authorization import (
        denied_execution_reason,
    )

    tool_ctx = getattr(rt, "tool_ctx", None)
    return denied_execution_reason(registry, "document.patch", tool_ctx) is None


def _registered_pdoc_write_reason(
    rt: LoopRuntime, tool_name: str, args: dict[str, Any]
) -> str | None:
    """结构化 write/edit 命中已登记 .pdoc 时给出可执行的纠正理由。

    路径语义完全交回文件工具（``_resolved_write_target`` → 同一
    ``WorkspaceResolver``）：先粗筛 `.pdoc` 后缀，再按解析后的目标相对 outbox
    的路径与 ``sourcePath`` 精确匹配。自由 shell 不做不可靠的硬拦，由提示词纠正。
    """
    if tool_name not in _FILE_WRITE_TOOLS:
        return None
    from prismclaw.infra.workspace_paths import clean_rel_path

    cleaned = clean_rel_path(args.get("file_path"))
    if not cleaned or not cleaned.lower().endswith(".pdoc"):
        return None
    request = rt.request
    session_id = getattr(request, "session_id", None)
    workspace_path = rt.tool_workspace_path
    if not session_id or not workspace_path:
        return None

    from prismclaw.infra.workspace_paths import DOCUMENTS_DIR_NAME, ensure_session_layout
    from prismclaw.schema.document import PrismDoc

    session_root = ensure_session_layout(workspace_path, session_id)
    docs_root = session_root / DOCUMENTS_DIR_NAME
    if not docs_root.is_dir():
        return None

    # 路径语义交回文件工具的解析器（见 _resolved_write_target）：语义
    # session_id 与 ``session_dir_name`` 派生的磁盘目录名不一致时才不会漏判。
    resolved = _resolved_write_target(workspace_path, session_id, args.get("file_path"))
    if resolved is None:
        return None
    target_path, root = resolved
    try:
        target = target_path.relative_to(root / "outbox").as_posix()
    except ValueError:
        return None
    if not target.lower().endswith(".pdoc"):
        return None

    user_id = getattr(request, "user_id", None)
    for meta_path in docs_root.glob("*/meta.json"):
        try:
            meta = PrismDoc.model_validate_json(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            continue
        if meta.state != "active" or not meta.sourcePath:
            continue
        if user_id and meta.ownerUserId != str(user_id):
            continue
        if posixpath.normpath(PurePosixPath(meta.sourcePath).as_posix()) == target:
            # 纠正消息按工具面分支（docId/baseRevision 前缀两态不变）：
            # document.patch 不在面时（如专家受限工具面）不得把模型指向
            # 一个不存在的工具——那是死路。
            if _document_patch_in_tool_surface(rt):
                remedy = (
                    "请改用 document.patch，baseRevision 取自 <document-context>；"
                    "不要 write/edit 重写 .pdoc 留档文件。"
                )
            else:
                remedy = (
                    "本模式未提供 `document.patch`，不修改已登记文稿；"
                    "需要另一份文稿时用新标题新建。不要 write/edit 重写 .pdoc 留档文件。"
                )
            return (
                f"此文稿已登记为 PrismDoc（docId={meta.id}，baseRevision={meta.headRevision}）。"
                + remedy
            )
    return None


def _resolved_write_target(
    workspace_path: Path, session_id: str, raw: object
) -> tuple[Path, Path] | None:
    """按文件工具的同一解析器算出写入目标与本会话根；解析不了返回 None。

    门与文件工具共用 ``WorkspaceResolver.resolve_within``，**不复制**路径语义。
    复制必然漂移——初版手写归一漏掉了三类真实绕过（均由单测坐实）：
    ``tool_results/../outbox/x``（前缀 + `..` 回环）、``outbox/../outbox/x``
    （越界判定放行了回环）、``sessions/<物理目录名>/outbox/x``（门比的是语义
    session_id，磁盘上是由 ``session_dir_name`` 派生的目录名）。
    """
    from prismclaw.engine.toolkit.file.workspace import (
        WorkspaceResolver,
    )
    from prismclaw.infra.workspace_paths import session_dir_in
    from prismclaw.schema.config.config import WorkspaceConfig
    from prismclaw.schema.shared.exceptions import WorkspaceBoundaryError

    if not isinstance(raw, str) or not raw.strip():
        return None
    # config 只供 WorkspaceResolver.resolve() 使用，resolve_within 不读它。
    resolver = WorkspaceResolver(WorkspaceConfig(workspaces={"default": str(workspace_path)}))
    try:
        session_root = session_dir_in(workspace_path, session_id)
        target = resolver.resolve_within(
            workspace_path, raw, session_root=session_root, for_write=True
        )
    except (WorkspaceBoundaryError, ValueError, OSError, RuntimeError):
        # 越界 / 缺虚拟前缀 / 跨会话写 / 非法 session_id：文件工具自己会拒，
        # 本门不重复裁决，也绝不因路径怪而把异常抛进 gate_tool_call。
        return None
    return target, session_root.resolve()


def _outbox_write_reason(rt: LoopRuntime, tool_name: str, args: dict[str, Any]) -> str | None:
    """交付型运行中，结构化 write/edit 写 outbox 时给出可执行的纠正理由。

    审阅任务的 outbox 只允许结构化提交工具写入；本函数不认识专家业务字段。
    自由 shell 不做不可靠的硬拦，由工作区提示词纠正。
    """
    if tool_name not in _FILE_WRITE_TOOLS:
        return None

    state = getattr(rt, "completion_state", None)
    if getattr(state, "review_contract", None) is None:
        return None
    workspace_path = rt.tool_workspace_path
    session_id = getattr(rt.request, "session_id", None)
    if not workspace_path or not session_id:
        return None

    resolved = _resolved_write_target(workspace_path, session_id, args.get("file_path"))
    if resolved is None:
        return None
    target, session_root = resolved
    outbox_root = session_root / "outbox"
    if target != outbox_root and outbox_root not in target.parents:
        return None

    submit_hint = "结论请调用 submit_document_review 提交"
    return (
        f"交付型运行中 outbox/ 由提交工具独占写入：{submit_hint}；"
        "工作稿、中间 JSON、校对稿一律写 tool_results/<rel>（不会进入交付面板）。"
        "bash 直写同一目录不受本门拦截，但同样会被交付面板当作交付物展示。"
    )


async def gate_tool_call(
    rt: LoopRuntime,
    before_ctx: BeforeToolCallContext,
) -> BeforeToolCallResult | None:
    """工具执行前检查。

    1. doom-loop 冻结签名命中 → block；反复重试被冻结的调用达升级阈值
       → 置 frozen_call_defied 嫌疑标志（只作观测，不产生终态）。
    2. pre-tool hooks deny → block
    3. 结构化写路径治理 → block：已登记 .pdoc 只走 document.patch；
       交付型运行中 outbox 由提交工具独占，write/edit 写入即拒。
    都不 deny → None（执行）
    """
    run_state = rt.run_state
    tool_loop_state = rt.tool_loop_state
    deps = rt.deps
    state_machine = rt.state_machine
    request = rt.request
    _traj_scope = rt.traj_scope

    # tool_calls_spent 按尝试计，含被拒；并行 N 个调用计 N。
    run_state.loop_state.tool_calls_spent += 1
    from prismclaw.engine.execution.dispatch.call_handling import check_frozen_call
    from prismclaw.engine.execution.dispatch.tools import run_pre_tool_checks

    _bstate = before_ctx.state
    call = before_ctx.tool_call
    if call is None:
        return None

    # ── 0. 工具归属（最便宜、最确定，故最先）──
    # session_scope 为 None 表示无作用域上下文（headless/测试/装配未就绪），不限作用域。
    from prismclaw.engine.toolkit.registry.tool_classification import (
        denied_owner_reason,
    )

    _tool_ctx = rt.tool_ctx
    _scope = _tool_ctx.session_scope if _tool_ctx is not None else None
    _denied = denied_owner_reason(
        deps.tools.get(call.name),
        _scope.tool_owners if _scope is not None else None,
    )
    if _denied is not None:
        return BeforeToolCallResult(block=True, reason=_denied)

    from prismclaw.engine.execution.dispatch.tool_authorization import (
        denied_execution_reason,
    )

    callable_denied = denied_execution_reason(deps.tools, call.name or "", _tool_ctx)
    if callable_denied is not None:
        return BeforeToolCallResult(block=True, reason=callable_denied)

    # ── 1. doom-loop 冻结检查（在安全门之前——冻结是确定性决策）──
    _args = before_ctx.args if isinstance(before_ctx.args, dict) else {}
    _sig = compute_tool_signature(call.name or "", _args)
    frozen_outcome = check_frozen_call(
        state=tool_loop_state,
        tool_signature=_sig,
        config=getattr(deps.config, "run_loop", None) if hasattr(deps, "config") else None,
        counted_this_turn=_bstate.frozen_counted_this_turn if _bstate is not None else set(),
    )
    if frozen_outcome.action == "freeze":
        state_machine.update_tool_loop_state(tool_loop_state)
        return BeforeToolCallResult(
            block=True,
            reason=frozen_outcome.guidance or "该工具调用已被死循环防护冻结",
        )

    # ── 2. pre-tool hooks ──
    _pre_tool_denied, _allowed = await run_pre_tool_checks(
        rt,
        [call],
        workspace_tag=getattr(request, "workspace_tag", None),
        traj_turn_counter=_traj_scope.turn_counter if _traj_scope is not None else 0,
        iteration=_bstate.perf.llm_calls if _bstate is not None else 0,
    )
    call_id = getattr(call, "call_id", None) or (
        call.call.get("id", "") if isinstance(getattr(call, "call", None), dict) else ""
    )
    if call_id in _pre_tool_denied:
        reason = _pre_tool_denied.get(call_id, "blocked")
        return BeforeToolCallResult(block=True, reason=reason)

    pdoc_write_reason = _registered_pdoc_write_reason(rt, call.name or "", _args)
    if pdoc_write_reason is not None:
        return BeforeToolCallResult(block=True, reason=pdoc_write_reason)
    outbox_write_reason = _outbox_write_reason(rt, call.name or "", _args)
    if outbox_write_reason is not None:
        return BeforeToolCallResult(block=True, reason=outbox_write_reason)
    return None


# ---------------------------------------------------------------------------
# after_tool_call
# ---------------------------------------------------------------------------
#
# 完成裁决由 CompletionKernel 在每次 should_continue 时统一评估，收敛提示
# 是对内核结果的薄封装：内核共享的 reviewer 评估 contract satisfied →
# 注入一次性"请给出最终答复"提示引导模型结束本轮。内核是 contract
# review 的唯一权威，此处独立评估只是时机需要（after_tool_call 发生在
# kernel post._decide 之前，但 ledger 已被 execute_tools 更新）。


async def after_tool_call(
    rt: LoopRuntime,
    after_ctx: AfterToolCallContext,
) -> AfterToolCallResult | None:
    """工具执行后钩子（当前唯一职责：收敛提示注入）。

    after_tool_call 发生在 kernel post._decide 之前（agent_loop Step 3d
    在 Step 4 之前），而 execute_tools 刚跑完 → ledger 已更新但 kernel
    还没跑 post 裁决。所以收敛提示需要在此自行跑一次 contract review
    （reviewer 和内核共用同一个实例，口径一致）。

    收敛护栏用 kernel.finalize_injected —— 一次性状态归内核管理。
    """
    kernel = rt.completion_kernel
    completion_state = rt.completion_state
    contract = completion_state.contract if completion_state is not None else None
    if (
        kernel is not None
        and contract is not None
        and not kernel.finalize_injected
        and after_ctx.tool_calls  # 只在本轮确实执行了工具时注入
    ):
        # after_tool_call 早于 should_continue 的台账绑定；直接读取工具
        # 执行正在追加的 rt 台账，避免首轮证据尚未进入 completion_state。
        _review = kernel.review_current_contract(rt.evidence_ledger)
        unsettled = completion_state.unsettled_write_jobs_for(
            run_id=rt.request.request_id or "",
            session_id=rt.request.session_id,
        )
        if _review.accepted and not unsettled:
            kernel.finalize_injected = True
            logger.info(
                "convergence: strict contract satisfied — injecting final-answer advisory",
            )
            return AfterToolCallResult(
                inject_messages=[
                    {
                        "role": "user",
                        "content": (
                            "[系统提示：所有必需的交付物均已产出并通过校验。"
                            "不要再调用任何工具，也不要再重复输出任务正文。"
                            "直接结束本轮——自然收尾点明交付物即可。]"
                        ),
                    }
                ]
            )
    return None


# ---------------------------------------------------------------------------
# Dynamic delivery declarations
# ---------------------------------------------------------------------------


async def _append_declared_delivery_criteria(rt: LoopRuntime, results: list[Any]) -> None:
    """把工具结果中的技能/文件声明追加到唯一完成契约。

    只接受运行时控制对象中的显式字段；模型正文、关键词和工具成功状态
    都不会自动形成交付义务。present_files 只追加存在/非空准则，格式可解析
    仍由任务 declared targets 或显式契约要求。重复声明按 Criterion 去重。
    """
    from prismclaw.engine.execution.control.completion import Criterion
    from prismclaw.engine.execution.delivery.contracts import completion_criteria
    from prismclaw.engine.execution.loop.tree_writer import _persist_task_spec_snapshot

    state = rt.completion_state
    if state is None:
        return
    tool_ctx = getattr(rt, "tool_ctx", None)
    persisted_spec = tool_ctx.task_spec if tool_ctx is not None else None
    if state.review_contract is None and persisted_spec is not None:
        state.review_contract = persisted_spec.review_contract
    if (
        state.review_contract is not None
        and persisted_spec is not None
        and persisted_spec.review_contract is not None
        and persisted_spec.review_contract != state.review_contract
    ):
        raise RuntimeError("review_engine_binding_immutable")
    kernel = rt.completion_kernel
    if kernel is None:
        raise RuntimeError("completion_kernel 未装配，无法规范化动态交付义务")
    reviewer = kernel.reviewer
    extra: list[Criterion] = []
    sources: list[str] = []
    for result in results:
        control = getattr(result, "runtime_control", None)
        if control is None:
            continue
        contract = getattr(control, "review_contract", None)
        if contract is not None:
            if state.review_contract is not None and state.review_contract != contract:
                raise RuntimeError("review_engine_binding_immutable")
            if state.review_contract is None:
                state.review_contract = contract
            extra.extend(completion_criteria(state.review_contract))
            sources.append(f"skill:{state.review_contract.name}")
        receipt = getattr(result, "metadata", None)
        verification = receipt.get("delivery_verification") if isinstance(receipt, dict) else None
        if isinstance(verification, dict) and verification.get("status") == "passed":
            report_path = verification.get("report_path")
            verifier = verification.get("verifier")
            if isinstance(report_path, str) and report_path and isinstance(verifier, str):
                extra.extend(
                    (
                        Criterion("file_exists", report_path),
                        Criterion("file_nonempty", report_path),
                        Criterion("template_verified", report_path, verifier=verifier),
                    )
                )
                sources.append(f"receipt:{verifier}")
        for path in getattr(control, "declared_files", ()) or ():
            # present_files 只追加存在/非空；格式可解析由任务 declared targets
            # 或显式契约要求，避免 SVG/TIFF/ZIP 等辅助产物被额外格式门禁阻塞。
            extra.extend(
                (
                    Criterion("file_exists", path),
                    Criterion("file_nonempty", path),
                )
            )
            sources.append(f"present_files:{path}")
    # tool_ctx 为 None 时 persisted_spec 必为 None；并列判定不改变可达分支，仅收窄类型
    if (
        state.review_contract is not None
        and tool_ctx is not None
        and persisted_spec is not None
        and persisted_spec.review_contract != state.review_contract
    ):
        updated_spec = persisted_spec.model_copy(update={"review_contract": state.review_contract})
        await _persist_task_spec_snapshot(rt.deps, rt.tree, task_spec=updated_spec)
        tool_ctx.task_spec = updated_spec
        rt.request.task_spec = updated_spec
        rt.initial_task_spec = updated_spec
        kernel.ensure_base_contract(updated_spec)

    extra = list(reviewer.unique_criteria(extra))
    if not extra:
        return
    state.contract, added = reviewer.merge_criteria(state.contract, extra)
    if added:
        state.revision += 1
        logger.info(
            "delivery_obligations_appended revision=%d added=%d sources=%s",
            state.revision,
            added,
            sources,
        )


# ---------------------------------------------------------------------------
# execute_tools
# ---------------------------------------------------------------------------


async def execute_tools(
    rt: LoopRuntime,
    state: RunLoopState,
    response: LLMResponse,
    allowed_calls: list[ParsedToolCall],
) -> AsyncIterator[Any]:
    """工具执行。B/S 架构有 subagent，因此提取为独立 callback。"""
    deps = rt.deps
    tree = rt.tree
    request = rt.request
    tool_ctx = rt.tool_ctx
    tool_workspace_path = rt.tool_workspace_path
    run_started = rt.run_started
    snapshot = rt.snapshot
    task_runtime = rt.task_runtime

    from prismclaw.engine.execution.control.artifacts import ArtifactScanner
    from prismclaw.engine.execution.control.evidence import declared_paths, record_tool_evidence
    from prismclaw.engine.execution.dispatch.call_handling import parse_tool_calls
    from prismclaw.engine.execution.dispatch.execution import (
        execute_tool_calls_for_turn,
        persist_projected_tool_result_entries,
        postprocess_tool_results,
        project_tool_result_entries,
    )
    from prismclaw.engine.execution.loop.terminal import persist_snapshot_fn
    from prismclaw.engine.execution.loop.tree_writer import (
        _append,
        _persist_turn_runtime_metrics,
        publish_context_node,
    )
    from prismclaw.engine.execution.skills.skill_dispatch import (
        _apply_context_modifiers_from_results,
        _execute_skill_execution_strategys_from_results,
    )
    from prismclaw.engine.execution.state.task_persistence import (
        _persist_execution_evidence,
        _record_latest_tool_effect,
        _record_result_compaction_state,
    )
    from prismclaw.engine.toolkit.builtin.tool_helpers import _extract_file_paths_from_tool_calls
    from prismclaw.engine.toolkit.file.workspace import WorkspaceResolver
    from prismclaw.infra.workspace_paths import session_dir_in
    from prismclaw.schema.agent import HeartbeatEvent
    from prismclaw.schema.config.config import WorkspaceConfig
    from prismclaw.schema.shared.exceptions import WorkspaceBoundaryError

    try:
        # ── 0. Persist assistant message (tool_calls only) ──
        # 中间轮次：response.text 是执行过语，属于 timeline projector 的职责
        # （TextChunk → _emit_text → projector.on_iteration_text → timeline 灰框），
        # 不应同时落进 session tree MessageEntry.content 导致正文蓝框重复。
        # 终态轮次（无 tool_calls, complete_no_tool_turn）才落完整答复正文。
        from prismclaw.engine.execution.dispatch.response_handling import (
            append_assistant_response,
        )

        await append_assistant_response(
            deps=deps,
            tree=tree,
            append_entry=_append,
            text="",
            tool_calls=response.tool_calls,
        )
        # 被拒调用（before_tool_call block）的 tool 结果随之落树。
        if state.blocked_tool_results:
            await _persist_blocked_tool_results(
                deps=deps,
                tree=tree,
                blocked_events=state.blocked_tool_results,
            )
            state.blocked_tool_results = []

        # ── 1. Artifact baseline ──
        _allowed_raw_calls = [c.call for c in allowed_calls]
        _artifact_scanner = ArtifactScanner(tool_workspace_path)
        _parsed_calls = parse_tool_calls(_allowed_raw_calls)
        _declared = tuple(path for _call in _parsed_calls for path in declared_paths(_call))
        _session_root = session_dir_in(tool_workspace_path, request.session_id)
        _resolver = WorkspaceResolver(WorkspaceConfig())
        _resolved_paths: dict[str, str] = {}
        for path in dict.fromkeys(_declared):
            try:
                _resolved_paths[path] = str(
                    _resolver.resolve_within(tool_workspace_path, path, session_root=_session_root)
                )
            except (WorkspaceBoundaryError, OSError, RuntimeError, ValueError):
                # 工具执行本身会把解析失败转成单次调用错误；证据层不得在
                # 分发前因同一路径异常中止整批工具。
                continue
        _artifacts_before = _artifact_scanner.stat_paths(_resolved_paths.values())

        # ── 2. Execute tools ──
        from prismclaw.engine.execution.control.budget import elapsed_seconds

        _exec_elapsed = elapsed_seconds(run_started)
        yield HeartbeatEvent(phase="executing", elapsed_s=_exec_elapsed)

        execution_artifacts = await execute_tool_calls_for_turn(
            deps=deps,
            request=request,
            tool_calls=_allowed_raw_calls,
            tool_ctx=tool_ctx,
            finish_reason=(state.llm_response.finish_reason if state.llm_response else None),
        )
        assert state.prepared_turn is not None  # 本轮 prepare 必已写入
        execution_artifacts = await postprocess_tool_results(
            deps=deps,
            tool_ctx=tool_ctx,
            # 本轮预算对象就是窗口的唯一真值（本轮 prepare 已写入）；
            # 骨架阈值由它派生，工具结果压缩不回查 registry 二次求窗口。
            resolved_budget=state.prepared_turn.resolved_budget,
            execution_artifacts=execution_artifacts,
        )

        # ── 3. Skill dispatch strategies from results ──
        execution_artifacts.results = await _execute_skill_execution_strategys_from_results(
            deps=deps,
            tool_ctx=tool_ctx,
            results=execution_artifacts.results,
        )

        # ── 5. Dynamic skill refresh ──
        _file_paths = _extract_file_paths_from_tool_calls(execution_artifacts.tool_calls)
        if _file_paths and hasattr(deps, "skill_provider") and deps.skill_provider is not None:
            deps.skill_provider.refresh_heavyweight(
                workspace_path=tool_workspace_path,
                file_paths=_file_paths,
            )

        # ── 8. Skill context modifiers ──
        (
            _updated_skill_invocation,
            _updated_messages_override,
            _context_injections,
        ) = _apply_context_modifiers_from_results(
            deps=deps,
            request=request,
            snapshot=snapshot,
            tool_ctx=tool_ctx,
            results=execution_artifacts.results,
            skill_invocation=state.active_skill_invocation,
            messages_override=state.pending_meta_messages,
        )
        if _updated_skill_invocation is not state.active_skill_invocation:
            state.active_skill_invocation = _updated_skill_invocation
        if _updated_messages_override is not None:
            state.pending_meta_messages = _updated_messages_override
        for _inj in _context_injections:
            with contextlib.suppress(Exception):
                publish_context_node(
                    tree,
                    entry_id=_inj.entry_id,
                    label=_inj.skill_name,
                    content=_inj.content,
                )

        # ── 8b. 显式交付声明：与技能契约共用同一 CompletionState ──
        await _append_declared_delivery_criteria(rt, execution_artifacts.results)

        # ── 9. Evidence ledger: one record per tool result ──
        _artifacts_after = _artifact_scanner.stat_paths(_resolved_paths.values())
        _calls_by_id = {_call.call_id: _call for _call in _parsed_calls}
        for _result in execution_artifacts.results:
            _record = record_tool_evidence(
                task_id=task_runtime.task_id,
                run_id=request.request_id or "",
                session_id=request.session_id,
                call=_calls_by_id.get(getattr(_result, "tool_call_id", "")),
                result=_result,
                before=_artifacts_before,
                after=_artifacts_after,
                workspace_root=str(tool_workspace_path),
                resolved_paths=_resolved_paths,
                preserved_source_evidence=execution_artifacts.source_evidence.get(
                    str(getattr(_result, "tool_call_id", "") or "")
                ),
            )
            await _persist_execution_evidence(deps, tree, evidence=_record)
            state.ledger.evidence_ledger.append(_record)

        # ── 10. Tool result projection and persistence ──
        _projection = project_tool_result_entries(
            tree=tree,
            tool_calls=execution_artifacts.tool_calls,
            results=execution_artifacts.results,
            compaction_turn=execution_artifacts.compaction_turn,
            current_step_id=None,
        )
        _projected_events = await persist_projected_tool_result_entries(
            append_entry=lambda entry: _append(deps, tree, entry),
            projection=_projection,
        )
        for _evt in _projected_events:
            yield _evt

        # ── 11. Store results for after_tool_call ──
        state.frame.last_tool_results = list(execution_artifacts.results)
        state.frame.original_result_fingerprints = dict(execution_artifacts.original_fingerprints)

        # ── 12. Snapshot recording ──
        _record_latest_tool_effect(
            snapshot,
            deps=deps,
            tool_calls=execution_artifacts.tool_calls,
            results=execution_artifacts.results,
        )
        _record_result_compaction_state(
            snapshot,
            compaction_turn=execution_artifacts.compaction_turn,
        )

        # ── 13. Persist snapshot ──
        await persist_snapshot_fn(rt)

        # ── 14. Turn runtime metrics persistence ──
        _dynamic_payload = 0
        for _r in execution_artifacts.results:
            _c = getattr(_r, "content", None)
            if isinstance(_c, str):
                _dynamic_payload += len(_c)
            elif isinstance(_c, list):
                for _blk in _c:
                    _t = getattr(_blk, "text", None)
                    if _t:
                        _dynamic_payload += len(_t)
        _result_payload_reduction = 0
        if execution_artifacts.compaction_turn is not None:
            _result_payload_reduction = (
                getattr(
                    execution_artifacts.compaction_turn,
                    "bytes_saved",
                    0,
                )
                or 0
            )
        await _persist_turn_runtime_metrics(
            deps,
            tree,
            dynamic_payload=_dynamic_payload,
            input_tokens=state.ledger.total_input_tokens,
            cache_read_tokens=state.ledger.total_cache_read_tokens,
            result_payload_reduction=_result_payload_reduction,
        )

    except Exception as _exec_exc:
        logger.warning(
            "execute_tools error: %s",
            _exec_exc,
            exc_info=True,
        )
        # Step 0 已把 assistant（含 tool_calls）落树——中途异常时
        # 尚未执行的调用必须在树层闭合配对（合成 error 结果）。
        await _close_orphaned_tool_calls(
            deps=deps,
            tree=tree,
            tool_calls=response.tool_calls or [],
        )
        yield ErrorEvent(
            error_code="tool_execution_error",
            message=f"工具执行失败：{_exec_exc}",
        )
