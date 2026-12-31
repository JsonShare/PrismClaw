from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from prismclaw.app.web.chat.chat_protocol import SessionQueue
    from prismclaw.schema.agent.types import ParallelTaskRuntimeRecord

from prismclaw.app.auth import resolve_profile
from prismclaw.app.web.chat._chat_helpers import (
    _REASONING_PUSH_INTERVAL_S,
    _SOFT_LANDING_CODES,
    _extract_recommendation_payload,
    _extract_tool_result_text,
    _get_runner_deps,
    _get_workspace_runner_deps,
    _load_tree_for_write,
    _persist_execution_timeline,
    _persist_run_projection,
    _push_run_snapshot,
    _push_task_runtime_event,
    _push_timeline_event,
    _resolve_tool_workspace_path,
    _sanitize_workspace_id,
    _spawn_background,
    invalidate_tree_cache,
)
from prismclaw.app.web.chat.chat_adapters import (
    _await_questions_and_push,
    _generate_followup_questions_for_request,
    _generate_reference_sources,
    _push_reference_event,
)
from prismclaw.app.web.chat.chat_mentions import extract_mentions
from prismclaw.app.web.chat.chat_office import (
    _dedupe_simple,
    _extract_presented_paths,
    _filter_existing_output_files,
    _output_delivery_root_valid,
    _persist_file_changes_metadata,
    _persist_reference_sources_metadata,
)
from prismclaw.app.web.chat.chat_protocol import (
    _get_session_queue,
    _set_loading_active,
)
from prismclaw.app.web.connection import (
    INTERACTIVE_BACKOFF,
    ConnectionState,
    send_event,
    send_event_reliable,
)
from prismclaw.app.web.deps import WebDeps
from prismclaw.app.web.protocol.messages import (
    SERVER_CHAT_DELTA,
    SERVER_CHAT_DONE,
    SERVER_CHAT_START,
    SERVER_DOCUMENT_COMMITTED,
    SERVER_DOCUMENT_CREATED,
    SERVER_ERROR,
    SERVER_EXPERT_RECOMMEND,
    SERVER_FILE_CHANGES,
    SERVER_OUTBOX,
    SERVER_RUN_KEEPALIVE,
    SERVER_TOOL_CLARIFY_REQUEST,
    ChatSendMessage,
)
from prismclaw.engine.services.expert_suggest import suggest_expert_cards
from prismclaw.infra.settings import load_settings
from prismclaw.runtime.facade.document import (
    EXPORT_REQUEST_SUFFIX,
    ArtifactScanner,
    Scope,
    export_prismdoc,
    materialize_prismdoc,
    normalize_agent_docx,
    read_export_request,
    should_style_new_outbox_docx,
    split_prismdoc_keys,
)
from prismclaw.runtime.facade.experts import get_session_expert_state
from prismclaw.runtime.facade.security import resolve_workspace_tag
from prismclaw.runtime.facade.trajectory import (
    HeartbeatPayload,
    SetPhasePatch,
    TaskExecutionProjector,
)
from prismclaw.schema.agent import (
    Done,
    ErrorEvent,
    HeartbeatEvent,
    IterationBoundary,
    ReasoningChunk,
    SubagentProgressBatch,
    TextChunk,
    ToolCallEnd,
    ToolCallStart,
    ToolClarifyRequest,
)
from prismclaw.schema.agent.session import MessageEntry
from prismclaw.schema.agent.types import AgentDeps, RunRequest
from prismclaw.schema.content.streaming import (
    ExpertRecommendEvent,
    SubagentPartialStatus,
    SubagentProgressItem,
)
from prismclaw.schema.protocol.protocol_types import ProtocolErrorCode
from prismclaw.schema.session.document_ref_metadata import persist_document_ref_metadata
from prismclaw.schema.session.ids import build_web_session_key
from prismclaw.schema.session.output_files_metadata import persist_output_files_metadata
from prismclaw.schema.shared.path_sanitizer import StreamingPathRedactor
from prismclaw.schema.shared.reference_block import (
    ReferenceBlockStreamFilter,
    ReferenceSource,
)
from prismclaw.schema.shared.tool_markup import MarkupStreamFilter

logger = logging.getLogger(__name__)
_OUTPUT_METADATA_RETRY_DELAYS = (0.2, 1.0, 2.0)


async def _last_assistant_message_id(deps: AgentDeps, session_id: str) -> str | None:
    """取 order 中最后一条 assistant 消息 id（直接读库，绕过 200ms 树缓存）。"""
    store = deps.session_store
    if store is None:
        return None
    try:
        tree = await store.load(session_id)
    except Exception:
        logger.warning("web.assistant_anchor.load_failed", exc_info=True)
        return None
    if tree is None:
        return None
    for entry_id in reversed(tree.order):
        entry = tree.entries.get(entry_id)
        if isinstance(entry, MessageEntry) and entry.role == "assistant":
            return entry.id
    return None


async def _lifecycle_broadcaster(
    state: ConnectionState,
    deps: AgentDeps,
    session_queue: SessionQueue,
    conversation_id: str,
    session_id: str,
) -> None:
    """独立生命周期心跳 + 周期 run.snapshot——与 start_conversation 事件流解耦。

    事件流在 HITL 长阻塞（wait_for_clarification 是无限等待，直到用户回答或
    本轮被取消）期间不 yield 任何事件，
    前端若仅依赖事件流判断后端死活，会在等待期误判「已断」而空白。此 task 每
    15s 读取共享 phase 状态（由 agent_loop 进入/退出澄清等待时更新）并广播
    phase + elapsed_s，前端据此持续显示「等待你的回答…」。同时在该相位窗口
    内下发一帧全量 run.snapshot，让前端在事件流静默期也能整体替换 streaming
    运行态自愈（P3，取代脆弱的序号增量同步）。

    executing 期（phase 为 None）推 run.keepalive 极轻帧（2026-10-26，P0 修复
    「看门狗误杀长任务」）：单个长工具执行期间事件流零帧（仅 Start/End 两帧），
    若后端也静默，前端看门狗的 5min 静默判定会把仍在跑的任务 finalize——
    「任务突然没了」的第二触发路径。keepalive 不携带数据、不占 eventSeq，
    仅刷新前端静默计时（其 dispatch 对任何带 conversation_id 的帧先于类型
    分发刷新计时）；数据同步仍归 task.runtime / task.timeline，全量快照仍
    仅 phase 窗口下发，避免无谓带宽。
    """
    try:
        prev_phase: str | None = None
        while True:
            await asyncio.sleep(15.0)
            phase, phase_started = session_queue.get_phase()
            if phase is None:
                # 关键修复：phase 从非 None → None 的过渡点（如 awaiting_clarification
                # 解除后），不能只发 keepalive——keepalive 不带 run.snapshot，
                # 前端 hydrateRun 拿不到 phase=None，会卡在旧状态（"等待你的回答…"）。
                # 必须推一条 run.snapshot，让前端同时清 phase 和 clarifyRequest。
                if prev_phase is not None:
                    await _push_run_snapshot(
                        state,
                        deps,
                        session_id=session_id,
                        conversation_id=conversation_id,
                        session_queue=session_queue,
                    )
                prev_phase = None
                await send_event(
                    state,
                    SERVER_RUN_KEEPALIVE,
                    conversation_id,
                    {"state": "executing"},
                )
                continue
            elapsed = time.monotonic() - phase_started
            await _push_timeline_event(
                state,
                conversation_id=conversation_id,
                session_id=session_id,
                # 构造参数一律用字段名：pydantic 的 populate_by_name 让字段名与
                # alias 运行时都能传，但 mypy(strict) 只按字段名校验必填项
                # （实测：传 elapsedS 会报 Missing named argument "elapsed_s"）。
                # 序列化仍由 alias 决定，wire 格式不受影响。
                patch=SetPhasePatch(phase=HeartbeatPayload(state=phase, elapsed_s=elapsed)),
            )
            await _push_run_snapshot(
                state,
                deps,
                session_id=session_id,
                conversation_id=conversation_id,
                session_queue=session_queue,
            )
            prev_phase = phase
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.warning("web.chat.lifecycle_broadcaster.failed", exc_info=True)


async def _run_projection_flusher(
    deps: AgentDeps,
    *,
    session_id: str,
    conversation_id: str,
    session_queue: SessionQueue,
) -> None:
    """周期把后端运行态投影落盘为 run_projection custom entry（审计留档）。

    与 _lifecycle_broadcaster 各自独立：它只负责 phase 心跳广播，本协程
    只负责 ~5s 周期 flush，互不耦合。投影被回收（get 返回 None）即退出。
    周期从 2s 放宽到 5s：run_projection 落盘是「尽力而为」的后台持久化，
    不必高频；且 commit_events 抢的是 session 写锁，与主循环工具写树竞争，
    降频可显著缩小撞锁窗口（配合 commit_events 的短退避重试根治竞争）。
    """
    try:
        while True:
            await asyncio.sleep(5.0)
            projection = session_queue.get_web_runtime_projection(conversation_id)
            if projection is None:
                return
            try:
                await _persist_run_projection(
                    deps,
                    session_id=session_id,
                    conversation_id=conversation_id,
                    session_queue=session_queue,
                )
            except Exception:
                logger.warning("web.chat.run_projection.flusher_failed", exc_info=True)
    except asyncio.CancelledError:
        raise


def _terminal_error_payload(
    *,
    error_code: str,
    message: str,
    review_decision_id: str | None,
) -> dict[str, str]:
    """内核终态码到公开 Web 错误协议的唯一映射。"""
    is_delivery_failure = error_code == "blocked_no_progress"
    payload = {
        "message": message,
        "code": "delivery_missing" if is_delivery_failure else error_code,
    }
    if is_delivery_failure and review_decision_id:
        payload["review_decision_id"] = review_decision_id
    return payload


def auto_export_failure_warning(fmt: object) -> dict[str, str] | None:
    """只暴露可执行的格式信息，不向聊天元数据泄漏异常或服务器路径。"""
    if not isinstance(fmt, str) or fmt not in {"docx", "pdf"}:
        return None
    return {"code": "auto_export_failed", "format": fmt}


def _verified_business_docx_keys(tool_name: str, result: Any) -> set[str]:
    """Return accepted business-tool DOCX evidence that must not be restyled."""
    if tool_name != "submit_discussion_sheet":
        return set()
    runtime_control = getattr(result, "runtime_control", None)
    keys: set[str] = set()
    for evidence in getattr(runtime_control, "evidence_files", ()) or ():
        normalized = str(evidence).replace("\\", "/")
        if normalized.lower().endswith(".docx") and "/outbox/" in normalized:
            rel = normalized.rsplit("/outbox/", 1)[-1]
            keys.add(f"outbox/{rel}")
    return keys


def _is_outbox_change_path(raw_path: object, session_name: str) -> bool:
    normalized = str(raw_path or "").replace("\\", "/").lstrip("/")
    return (
        normalized.startswith("outbox/")
        or normalized.startswith(f"sessions/{session_name}/outbox/")
        or f"/sessions/{session_name}/outbox/" in normalized
    )


def _trusted_root_identity(path: Path) -> tuple[int, int] | None:
    """Pin the workspace root; callers must fail closed when this is None."""
    try:
        info = path.stat()
    except OSError:
        return None
    return info.st_dev, info.st_ino


async def _schedule_first_turn_expert_suggest(
    state: ConnectionState,
    session_queue: object,
    conversation_id: str,
    session_id: str,
    content: str,
) -> None:
    """首轮系统级专家推荐（P2 收权，fire-and-forget，不挂起、不改写回答）。

    每会话仅首轮尝试一次（projection 标记去重）：会话未选定专家且快判命中时，
    推一张推荐卡片（WS expert.recommend），回答链路完全不受影响。未命中静默
    放行——v4 门控的死因是挂起等待用户表态（EarlyExit teardown + 定时重入队），
    本实现与其根本不同：卡片是旁路表现层，任何失败都静默降级。
    """
    projection = session_queue.get_or_create_web_runtime_projection(conversation_id)
    if projection.expert_suggest_card_attempted:
        return
    projection.expert_suggest_card_attempted = True
    if not content.strip():
        return

    try:
        web_deps: WebDeps = state.ws.app.state.web_deps
        runner_deps = web_deps.runner_deps
        llm_client = getattr(web_deps, "llm_client", None)
        registry = getattr(runner_deps.expert, "expert_registry", None)
    except AttributeError:
        return  # 依赖面不完整（测试桩/降级装配）：旁路静默退出
    if llm_client is None or registry is None:
        return

    async def _run() -> None:
        try:
            expert_state = await get_session_expert_state(
                session_id,
                session_store=runner_deps.session_store,
                expert_registry=registry,
            )
            if getattr(expert_state, "expert_id", None):
                return  # 已选定专家：推荐按设计关闭（mode≠NONE）
            cards = await suggest_expert_cards(llm_client, registry, content)
        except Exception:
            logger.warning("web.expert_suggest_card.failed", exc_info=True)
            return
        if not cards:
            return
        payload = ExpertRecommendEvent(
            tool_call_id=f"expert-suggest-{int(time.time() * 1000)}",
            candidates=cards,
        ).model_dump(mode="json", exclude={"type"})
        try:
            await send_event(state, SERVER_EXPERT_RECOMMEND, conversation_id, payload)
        except Exception:
            logger.warning("web.expert_suggest_card.push_failed", exc_info=True)
            return
        logger.info(
            "web.expert_suggest_card.pushed conversation_id=%s candidates=%d",
            conversation_id,
            len(cards),
        )

    task = asyncio.create_task(_run(), name="expert-suggest-card")
    _SUGGEST_CARD_TASKS.add(task)
    task.add_done_callback(_SUGGEST_CARD_TASKS.discard)


# 首轮快判任务的强引用（create_task 结果仅弱持有，无引用会被 GC 中途取消）。
_SUGGEST_CARD_TASKS: set[asyncio.Task[None]] = set()


async def _run_chat(
    state: ConnectionState,
    msg: ChatSendMessage,
    *,
    unattended: bool = False,
) -> None:
    user_id = state.user_id
    if not user_id:
        await send_event(
            state,
            SERVER_ERROR,
            msg.conversation_id,
            {
                "message": "未认证的连接不能发起对话",
                "code": ProtocolErrorCode.AUTH_FAILED.value,
            },
        )
        return
    session_queue = _get_session_queue(state)
    rc = session_queue.get_run_control(msg.conversation_id)

    from prismclaw.infra.workspace_ids import InvalidWorkspaceIdError

    try:
        requested_workspace_id = _sanitize_workspace_id(getattr(msg, "workspace_id", None))
    except InvalidWorkspaceIdError:
        await send_event(
            state,
            SERVER_ERROR,
            msg.conversation_id,
            {
                "message": "工作区 ID 非法，请重新选择或新建工作区后重试。",
                "code": ProtocolErrorCode.INVALID_REQUEST.value,
            },
        )
        return

    if msg.conversation_id.startswith("web:"):
        expected_prefix = f"web:{state.user_id}:"
        if not msg.conversation_id.startswith(expected_prefix):
            await send_event(
                state,
                SERVER_ERROR,
                msg.conversation_id,
                {
                    "message": "Access denied: invalid conversation_id",
                    "code": ProtocolErrorCode.INVALID_REQUEST.value,
                },
            )
            return
        session_id = msg.conversation_id
    else:
        session_key = build_web_session_key(user_id, requested_workspace_id)
        session_id = f"{session_key}:{msg.conversation_id}"

    if not unattended:
        # 首轮系统级专家推荐（P2）：旁路快判推卡，fire-and-forget，不阻塞发送。
        await _schedule_first_turn_expert_suggest(
            state,
            session_queue,
            msg.conversation_id,
            session_id,
            msg.content,
        )

    web_deps = state.ws.app.state.web_deps
    redis_client = web_deps.redis_client
    user_profile = await resolve_profile(
        channel="web",
        user_id=user_id,
        redis_client=redis_client,
    )

    try:
        base_deps = _get_runner_deps(state)
    except AttributeError:
        base_deps = None

    if base_deps is None:
        await send_event(
            state,
            SERVER_ERROR,
            msg.conversation_id,
            {
                "message": "Agent runner not configured",
                "code": ProtocolErrorCode.INTERNAL_ERROR.value,
            },
        )
        return

    effective_workspace_id = requested_workspace_id
    try:
        tree = await _load_tree_for_write(base_deps, session_id)
        if tree is not None and getattr(tree, "header", None) is not None:
            try:
                session_workspace_id = _sanitize_workspace_id(
                    getattr(tree.header, "workspace_id", None)
                )
            except InvalidWorkspaceIdError:
                await send_event(
                    state,
                    SERVER_ERROR,
                    msg.conversation_id,
                    {
                        "message": "当前会话绑定的工作区 ID 非法，请新建会话后重试。",
                        "code": ProtocolErrorCode.INVALID_REQUEST.value,
                    },
                )
                return
            if requested_workspace_id != session_workspace_id:
                await send_event(
                    state,
                    SERVER_ERROR,
                    msg.conversation_id,
                    {
                        "message": (
                            "当前会话绑定的工作区与已选工作区不一致，请切换到对应工作区后继续，"
                            "或新建会话再执行。"
                        ),
                        "code": ProtocolErrorCode.INVALID_REQUEST.value,
                    },
                )
                return
            effective_workspace_id = session_workspace_id
    except Exception:
        logger.warning("web.chat.session_load_failed: session_id=%s", session_id, exc_info=True)
        await send_event(
            state,
            SERVER_ERROR,
            msg.conversation_id,
            {
                "message": "加载当前会话失败，请稍后重试或新建会话。",
                "code": ProtocolErrorCode.INTERNAL_ERROR.value,
            },
        )
        return
    # 显式标注为 AgentDeps：后续闭包（进度/终态 sink）会捕获它，
    # 若沿用 Optional 推断会在嵌套函数里丢失收窄。
    deps: AgentDeps = await _get_workspace_runner_deps(
        state,
        workspace_id=effective_workspace_id,
    )

    sandbox_policy = web_deps.sandbox_policy if web_deps is not None else None
    if sandbox_policy is None:
        raise RuntimeError(
            "web chat runtime requires sandbox_policy before constructing RunRequest"
        )
    # 输入框的内联卡片随正文以标记串发来，这里还原成模型可读文本并拆出结构化字段。
    # 正文是唯一真相源：协议不再接受客户端单独下发技能/文件数组。
    mentions = extract_mentions(msg.content)
    user_text = mentions.readable
    request = RunRequest(
        session_id=session_id,
        workspace_id=effective_workspace_id,
        agent_id="default",
        user_message=user_text,
        # 正文原样落树（含内联卡片标记），刷新后的历史气泡仍按卡片渲染；
        # 模型上下文只拿 user_message（标记已还原成 @标题）。
        display_user_message=msg.content,
        client_message_id=msg.client_message_id,
        confirmation_decision=msg.confirmation_decision,
        attachments=msg.attachments,
        user_id=user_id,
        user_profile=user_profile,
        sandbox_policy=sandbox_policy,
        # 工作区安全标签：容器路由（template_id）、沙箱档位、外部写权限的唯一来源。
        workspace_tag=resolve_workspace_tag(user_id, effective_workspace_id),
        trajectory_audit_header=msg.trajectory,
        designated_skills=mentions.skills,
        referenced_files=mentions.files,
        active_doc_id=msg.activeDocId,
        doc_head_revision=msg.docHeadRevision,
        doc_head_hash=msg.docHeadHash,
        referenced_doc_quotes=mentions.doc_quotes,
        conversation_id=msg.conversation_id,
        # 透传到引擎：摘除交互工具 + 高风险确认门降级 + 注入无人值守行为契约。
        unattended=unattended,
    )

    if web_deps is not None and web_deps.scheduler_context is not None:
        request.tool_context_extras.update(
            scheduler_store=web_deps.scheduler_context.get("scheduler_store"),
            scheduler_engine=web_deps.scheduler_context.get("scheduler_engine"),
            scheduler_dispatch=web_deps.scheduler_context.get("scheduler_dispatch"),
            scheduler_broadcast=web_deps.scheduler_context.get("scheduler_broadcast"),
            scheduler_redis_client=web_deps.scheduler_context.get("redis_client"),
            scheduler_max_tasks_per_user=load_settings().scheduler.max_tasks_per_user,
        )

    # 命令身份传递: command_adapter 注入的 _command_identity → RunRequest
    _cmd_identity = getattr(msg, "_command_identity", None)
    if _cmd_identity is not None:
        request.tool_context_extras["pending_command_identity"] = _cmd_identity

    async def _subagent_progress_sink(batch: SubagentProgressBatch) -> None:
        session_queue.record_subagent_progress(msg.conversation_id, batch)
        try:
            await _push_task_runtime_event(
                state,
                deps=deps,
                conversation_id=msg.conversation_id,
                session_id=session_id,
            )
        except Exception:
            logger.warning("web.subagent_progress.send_failed", exc_info=True)

    async def _subagent_terminal_sink(record: ParallelTaskRuntimeRecord) -> None:
        # 后台任务在父 run 之外结束：终态已落库，用前端已有的 subagent_trace
        # 契约推一条终态条目，避免任务面板永久停在「进行中」。
        _partial_by_status: dict[str, SubagentPartialStatus] = {
            "completed": "completed",
            "failed": "failed",
            "cancelled": "aborted",
        }
        partial_status = _partial_by_status.get(getattr(record, "status", ""), "failed")
        started = (
            getattr(record, "started_at_epoch_ms", None)
            or getattr(record, "created_at_epoch_ms", 0)
            or 0
        )
        finished = getattr(record, "completed_at_epoch_ms", None) or started
        batch = SubagentProgressBatch(
            progress_batch_id=getattr(record, "run_id", None) or record.task_id,
            batch_seq=1,
            items=[
                SubagentProgressItem(
                    sub_session_id=f"background:{record.task_id}",
                    subagent_name=record.agent_name or "subagent",
                    turn=1,
                    max_turns=1,
                    partial_status=partial_status,
                    duration_so_far=max(0.0, (finished - started) / 1000.0),
                )
            ],
        )
        session_queue.record_subagent_progress(msg.conversation_id, batch)
        invalidate_tree_cache(session_id)
        try:
            await _push_task_runtime_event(
                state,
                deps=deps,
                conversation_id=msg.conversation_id,
                session_id=session_id,
            )
        except Exception:
            logger.warning("web.subagent_terminal.send_failed", exc_info=True)

    if web_deps is not None:
        deps = deps.with_request_context(
            progress_sink=_subagent_progress_sink,
            terminal_sink=_subagent_terminal_sink,
            channel="web",
        )
    else:
        deps = deps.with_request_context(
            progress_sink=_subagent_progress_sink,
            terminal_sink=_subagent_terminal_sink,
        )

    tool_workspace_path = _resolve_tool_workspace_path(
        user_id=str(state.user_id),
        workspace_id=effective_workspace_id,
    )

    base_questions_task: asyncio.Task[list[str]] | None = None
    refined_questions_task: asyncio.Task[list[str]] | None = None
    streamed_assistant_preview = ""
    tool_call_meta: dict[str, tuple[str, dict[str, Any]]] = {}
    active_tool_call_ids: set[str] = set()
    output_files: list[str] = []
    verified_business_docx: set[str] = set()
    # session 级 outbox 扫描（只看本 session 的产出）
    from prismclaw.infra.workspace_paths import ensure_session_layout

    session_root = ensure_session_layout(tool_workspace_path, session_id)
    trusted_root_identity = _trusted_root_identity(tool_workspace_path)
    session_root_identity = _trusted_root_identity(session_root)
    outbox_root_identity = _trusted_root_identity(session_root / "outbox")
    documents_root_identity = _trusted_root_identity(session_root / "documents")
    _outbox_scope = Scope(kind="session", root=str(session_root), prefixes=("outbox",))
    outbox_baseline = ArtifactScanner(session_root).scan(_outbox_scope)
    file_changes: list[dict[str, Any]] = []
    projector = TaskExecutionProjector(workspace_root=str(tool_workspace_path))
    last_reasoning_push = 0.0
    session_queue.get_or_create_web_runtime_projection(msg.conversation_id).timeline_snapshot = None
    assistant_message_id: str | None = None
    terminal_done_sent = False
    artifacts_finalized = False
    artifact_warnings: list[dict[str, str]] = []
    docx_style_scan_done = False
    prismdoc_finalized = False
    prismdoc_exported_files: list[str] = []
    created_doc: tuple[Any, dict[str, Any], Any] | None = None
    output_metadata_persisted = False
    metadata_retry_spawned = False
    outbox_sent = False
    document_created_sent = False
    file_changes_sent = False
    file_changes_metadata_persisted = False
    reference_metadata_persisted = False
    artifact_reference_sources: list[ReferenceSource] | None = None

    # —— chat.start：新任务的第一个事件，早于任何 task.timeline / task.runtime / chat.delta。
    # 前端收到后无条件清掉上一轮残留的 timeline / activeTaskRuntime / phase，
    # 避免"新任务开始时先渲染旧任务的执行过程，等第一帧 task.timeline 到达才被覆盖"。
    try:
        await send_event(
            state,
            SERVER_CHAT_START,
            msg.conversation_id,
            {"conversation_id": msg.conversation_id},
        )
    except Exception:
        logger.warning("chat.start send failed (non-fatal)", exc_info=True)

    run_presence = getattr(web_deps, "run_presence", None)
    presence_task: asyncio.Task[Any] | None = None

    async def _emit_terminal_done(
        *,
        usage: dict[str, Any] | None,
        aborted: bool,
        message_id: str | None = None,
    ) -> None:
        nonlocal assistant_message_id, terminal_done_sent
        if terminal_done_sent:
            return
        # done 发出即代表 run 结束。生命周期必须先于帧翻转：否则前端收到 done
        # 立即 sync 时仍被判为 active，刚完成的正文被标 in_progress，要等
        # 30s 看门狗才收尾（表现为"回答完成但一直转圈"）。
        rc.active = False
        _set_loading_active(
            session_queue,
            conversation_id=msg.conversation_id,
            active=False,
        )
        assistant_message_id = message_id or assistant_message_id
        # 在场证明与 run 同生命周期：先停心跳再删键，然后才发 done。
        # 否则 done 后的对账会读到残留 active，把已结束的一轮判成运行中。
        if presence_task is not None:
            presence_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await presence_task
        if run_presence is not None:
            await run_presence.clear(msg.conversation_id)
        # 终态事件走统一的可靠投递（connection.send_event_reliable），
        # 退避重试策略与 event:outbox 等其它不可丢弃事件共用单一真源。
        _, terminal_done_sent = await send_event_reliable(
            state,
            SERVER_CHAT_DONE,
            msg.conversation_id,
            {
                "message_id": assistant_message_id,
                "usage": usage,
                "aborted": aborted,
            },
        )

    async def _finalize_artifacts(
        anchor_id: str | None,
        *,
        reference_sources: list[ReferenceSource] | None,
    ) -> None:
        """交付物 / 文件变更 / 来源块：落库 + 推送，必须在 done 之前完成。

        正常与异常终态共用同一策略：优先 LLM 声明的文件（与本次 outbox 增量
        取交集，交集为空退回声明），未声明时用增量兜底。
        """
        nonlocal artifacts_finalized, artifact_warnings, prismdoc_finalized, created_doc
        nonlocal docx_style_scan_done
        nonlocal output_metadata_persisted, outbox_sent, prismdoc_exported_files
        nonlocal metadata_retry_spawned
        nonlocal document_created_sent, file_changes_sent, file_changes_metadata_persisted
        nonlocal reference_metadata_persisted, artifact_reference_sources
        if artifacts_finalized:
            return
        if reference_sources is not None:
            artifact_reference_sources = reference_sources
        reference_sources = artifact_reference_sources
        _current = ArtifactScanner(tool_workspace_path).scan(_outbox_scope)
        auto_scanned = [
            path for path, signature in _current.items() if outbox_baseline.get(path) != signature
        ]
        # Declarations and this turn's delta are additive: a stale or narrow
        # present_files list must not hide another new outbox deliverable.
        all_output_files = [*output_files, *auto_scanned]
        final_output_files = _filter_existing_output_files(
            _dedupe_simple(all_output_files),
            tool_workspace_path,
            session_root=session_root,
            expected_root=trusted_root_identity,
            expected_session=session_root_identity,
            expected_outbox=outbox_root_identity,
        )
        # AI 写的格式声明是产出侧控制信息，不作为交付物展示。
        final_output_files = [
            f for f in final_output_files if not f.endswith(EXPORT_REQUEST_SUFFIX)
        ]
        export_warnings = artifact_warnings
        # Agent 自由生成的新 Word 先统一排版；PrismDoc 自动导出的 DOCX 在
        # 后面生成，不会被二次处理。旧 outbox 文件即使本轮被修改也不强排。
        if (auto_scanned or final_output_files) and not docx_style_scan_done:
            inbox_root = session_root / "inbox"
            outbox_root = session_root / "outbox"
            candidates = (
                [
                    path
                    for path in outbox_root.rglob("*")
                    if path.is_file()
                    and path.suffix.lower() == ".docx"
                    and not any(
                        part.startswith(".") for part in path.relative_to(outbox_root).parts
                    )
                ]
                if outbox_root.is_dir()
                else []
            )
            for path in candidates:
                rel = path.relative_to(outbox_root).as_posix()
                try:
                    identities: list[tuple[int, int]] = []
                    ancestors: list[tuple[str, int, int]] = []
                    eligible, reason = await asyncio.to_thread(
                        should_style_new_outbox_docx,
                        path,
                        session_root=session_root,
                        baseline=outbox_baseline,
                        outbox_key=f"outbox/{rel}",
                        inbox_root=inbox_root,
                        excluded_keys=verified_business_docx,
                        parent_identity=identities,
                        trusted_root=tool_workspace_path,
                        ancestor_identities=ancestors,
                        expected_root=trusted_root_identity,
                        expected_session=session_root_identity,
                        expected_outbox=outbox_root_identity,
                    )
                    if not eligible:
                        if reason in {
                            "trusted_root_changed",
                            "trusted_root_unavailable",
                            "trusted_session_changed",
                            "trusted_session_unavailable",
                            "trusted_outbox_changed",
                            "outside_trusted_root",
                            "stat_failed",
                        }:
                            logger.warning(
                                "web.docx.style_authorization_failed file=%s reason=%s",
                                rel,
                                reason,
                            )
                            warning = {"code": "docx_style_failed", "format": "docx"}
                            if warning not in export_warnings:
                                export_warnings.append(warning)
                        continue
                    expected_parent = identities[0] if identities else None
                    styled = await asyncio.to_thread(
                        normalize_agent_docx,
                        path,
                        expected_parent=expected_parent,
                        trusted_root=tool_workspace_path,
                        expected_ancestors=ancestors,
                        expected_root=trusted_root_identity,
                        expected_session=session_root_identity,
                        expected_outbox=outbox_root_identity,
                        session_name=session_root.name,
                    )
                    if not styled.changed and styled.reason not in {
                        "revisions",
                        "protected",
                        "signature",
                        "comments",
                    }:
                        logger.info("web.docx.style_noop file=%s reason=%s", rel, styled.reason)
                except Exception:
                    logger.warning("web.docx.style_failed file=%s", rel, exc_info=True)
                    warning = {"code": "docx_style_failed", "format": "docx"}
                    if warning not in export_warnings:
                        export_warnings.append(warning)
            # Only the first completed scan may style candidates. On retry,
            # newly created PrismDoc exports must not enter this scan again.
            docx_style_scan_done = True

        # ── 默认文稿归属登记 + 自动导出（§5.2 / P3-02 / §9 / P4-05）──
        # AI 把默认文稿写成 outbox/<标题>.pdoc（Markdown 正文）；用户明确要
        # Word / PDF 时另写一份纯文本格式声明（EXPORT_REQUEST_SUFFIX）。这里
        # 先落地实体与派生导出，再统一推送 / 落库：帧顺序仍为 OUTBOX →
        # DOCUMENT_CREATED，与改动前一致；声明文件不作为交付物展示。
        delivery_identity = {
            "expected_root": trusted_root_identity,
            "expected_session": session_root_identity,
            "expected_outbox": outbox_root_identity,
        }

        def _prismdoc_storage_valid() -> bool:
            documents = session_root / "documents"
            if documents_root_identity is None or documents.is_symlink():
                return False
            try:
                info = documents.stat()
            except OSError:
                return False
            return (info.st_dev, info.st_ino) == documents_root_identity

        def _guard_delivery_root() -> None:
            if (
                not _output_delivery_root_valid(
                    tool_workspace_path,
                    session_root=session_root,
                    **delivery_identity,
                )
                or not _prismdoc_storage_valid()
            ):
                raise ValueError("delivery_root_changed")

        delivery_root_valid = _output_delivery_root_valid(
            tool_workspace_path,
            session_root=session_root,
            **delivery_identity,
        )
        if not delivery_root_valid:
            final_output_files = []
            file_changes[:] = [
                change
                for change in file_changes
                if not _is_outbox_change_path(change.get("path"), session_root.name)
            ]
        if (
            not prismdoc_finalized
            and final_output_files
            and anchor_id
            and delivery_root_valid
            and _prismdoc_storage_valid()
        ):
            # 只登记本轮首次出现的新标题：同名 .pdoc 若已在本轮基线里，
            # 说明是整篇重写（应走 document.patch），再 materialize 一份会
            # 另起 docId、右栏用户已确认的手改不再跟随。换标题写第二份文稿
            # 仍合法（新文件名不在基线里）。判定收口在领域层纯函数，可单测。
            _pdoc_keys, _rewritten_pdocs = split_prismdoc_keys(final_output_files, outbox_baseline)
            if _rewritten_pdocs:
                logger.warning("web.document.rewrite_ignored files=%s", _rewritten_pdocs)
            for _key in _pdoc_keys[:1]:
                if not _output_delivery_root_valid(
                    tool_workspace_path,
                    session_root=session_root,
                    **delivery_identity,
                ):
                    break
                _rel = _key.split("/outbox/", 1)[-1]
                try:
                    _materialized = await asyncio.to_thread(
                        materialize_prismdoc,
                        session_root=session_root,
                        session_id=session_id,
                        user_id=str(state.user_id),
                        workspace_id=effective_workspace_id,
                        message_id=anchor_id,
                        outbox_rel=_rel,
                        before_create=_guard_delivery_root,
                    )
                except Exception:
                    logger.warning("web.document.production_failed", exc_info=True)
                    _materialized = None
                if _materialized is None:
                    continue
                _store, _meta, _envelope, _batch = _materialized
                # P4-05：只在 AI 显式声明格式时自动导出一次；失败不影响
                # PrismDoc 本身（用户仍可在右栏手动导出），不静默改格式。
                _fmt: Literal["docx", "pdf"] | None = None
                if not _output_delivery_root_valid(
                    tool_workspace_path,
                    session_root=session_root,
                    **delivery_identity,
                ):
                    continue
                try:
                    _fmt = await asyncio.to_thread(
                        read_export_request,
                        session_root=session_root,
                        outbox_rel=_rel,
                    )
                    _exported = (
                        await asyncio.to_thread(
                            export_prismdoc,
                            session_root=session_root,
                            outbox_rel=_rel,
                            store=_store,
                            fmt=_fmt,
                            before_write=_guard_delivery_root,
                        )
                        if _fmt
                        else None
                    )
                except Exception:
                    logger.warning("web.document.auto_export_failed", exc_info=True)
                    if (export_warning := auto_export_failure_warning(_fmt)) is not None:
                        export_warnings.append(export_warning)
                    _exported = None
                if _exported:
                    final_output_files.append(_exported)
                    prismdoc_exported_files.append(_exported)
                created_doc = (_meta, _envelope, _batch)
            prismdoc_finalized = True
        final_output_files.extend(prismdoc_exported_files)
        final_output_files = _filter_existing_output_files(
            _dedupe_simple(final_output_files),
            tool_workspace_path,
            session_root=session_root,
            **delivery_identity,
        )

        if (final_output_files or export_warnings) and anchor_id and not output_metadata_persisted:
            # The persistence helper reports swallowed store failures; only
            # mark durable success so terminal retry can append once later.
            output_metadata_persisted = await persist_output_files_metadata(
                deps.session_store,
                session_id=session_id,
                message_id=anchor_id,
                files=final_output_files,
                export_warnings=export_warnings,
            )
            if output_metadata_persisted and not _output_delivery_root_valid(
                tool_workspace_path,
                session_root=session_root,
                **delivery_identity,
            ):
                final_output_files = []
                output_metadata_persisted = await persist_output_files_metadata(
                    deps.session_store,
                    session_id=session_id,
                    message_id=anchor_id,
                    files=[],
                    export_warnings=export_warnings,
                    force=True,
                )
            if not output_metadata_persisted and not metadata_retry_spawned:
                metadata_retry_spawned = True
                files_snapshot = list(final_output_files)
                warnings_snapshot = [dict(item) for item in export_warnings]

                async def _retry_output_metadata() -> None:
                    nonlocal output_metadata_persisted
                    for delay in _OUTPUT_METADATA_RETRY_DELAYS:
                        await asyncio.sleep(delay)
                        if output_metadata_persisted:
                            return
                        safe_files = (
                            files_snapshot
                            if _output_delivery_root_valid(
                                tool_workspace_path,
                                session_root=session_root,
                                **delivery_identity,
                            )
                            else []
                        )
                        if await persist_output_files_metadata(
                            deps.session_store,
                            session_id=session_id,
                            message_id=anchor_id,
                            files=safe_files,
                            export_warnings=warnings_snapshot,
                            force=not safe_files and not warnings_snapshot,
                        ):
                            output_metadata_persisted = True
                            return
                    logger.warning("web.outbox.persist.retry_exhausted")

                _spawn_background(
                    _retry_output_metadata(),
                    label="output-metadata-retry",
                    session_queue=session_queue,
                )
        if not _output_delivery_root_valid(
            tool_workspace_path,
            session_root=session_root,
            **delivery_identity,
        ):
            final_output_files = []
        if (final_output_files or export_warnings) and not outbox_sent:
            # 先落库再推送：交付物已持久化，推送失败可由重连 sync 读回。
            # 这里只用短退避，避免右栏刷新失败把整轮 chat.done 拖后 ~31s。
            # At-most-once for the live frame: transport may have sent it
            # before raising. Durable metadata plus sync can recover it.
            outbox_sent = True
            await send_event_reliable(
                state,
                SERVER_OUTBOX,
                msg.conversation_id,
                {
                    "message_id": anchor_id,
                    "files": final_output_files,
                    "export_warnings": export_warnings,
                },
                backoff=INTERACTIVE_BACKOFF,
            )

        if created_doc is not None and (
            not _output_delivery_root_valid(
                tool_workspace_path,
                session_root=session_root,
                **delivery_identity,
            )
            or not _prismdoc_storage_valid()
        ):
            created_doc = None
        if created_doc is not None and anchor_id and not document_created_sent:
            _meta, _envelope, _batch = created_doc
            await persist_document_ref_metadata(
                deps.session_store,
                session_id=session_id,
                message_id=anchor_id,
                doc_id=_meta.id,
                revision=_meta.headRevision,
                batch_id=_batch.id,
            )
            if (
                _output_delivery_root_valid(
                    tool_workspace_path,
                    session_root=session_root,
                    **delivery_identity,
                )
                and _prismdoc_storage_valid()
            ):
                document_created_sent = True
                await send_event(
                    state,
                    SERVER_DOCUMENT_CREATED,
                    msg.conversation_id,
                    {
                        "conversationId": msg.conversation_id,
                        "envelope": _envelope,
                        "batchId": _batch.id,
                        "title": _meta.title,
                        "schemaVersion": _meta.schemaVersion,
                    },
                )

        if not _output_delivery_root_valid(
            tool_workspace_path,
            session_root=session_root,
            **delivery_identity,
        ):
            file_changes[:] = [
                change
                for change in file_changes
                if not _is_outbox_change_path(change.get("path"), session_root.name)
            ]
        if file_changes:
            if not file_changes_sent:
                file_changes_sent = True
                await send_event(
                    state,
                    SERVER_FILE_CHANGES,
                    msg.conversation_id,
                    {"message_id": anchor_id, "changes": file_changes},
                )
            if not _output_delivery_root_valid(
                tool_workspace_path,
                session_root=session_root,
                **delivery_identity,
            ):
                file_changes[:] = [
                    change
                    for change in file_changes
                    if not _is_outbox_change_path(change.get("path"), session_root.name)
                ]
            if anchor_id and file_changes and not file_changes_metadata_persisted:
                await _persist_file_changes_metadata(
                    deps.session_store,
                    session_id=session_id,
                    message_id=anchor_id,
                    changes=file_changes,
                )
                file_changes_metadata_persisted = True
        if reference_sources and anchor_id and not reference_metadata_persisted:
            await _persist_reference_sources_metadata(
                deps.session_store,
                session_id=session_id,
                message_id=anchor_id,
                sources=[s.model_dump() for s in reference_sources],
            )
            reference_metadata_persisted = True
        # Do not close the retry gate while output metadata is still missing.
        # Live OUTBOX may already have been sent; its own flag prevents duplicates.
        if final_output_files or export_warnings:
            if not anchor_id or not output_metadata_persisted:
                return
        # Mark only after the full finalization succeeds; a failed attempt
        # from the normal path can still be retried by the terminal-error path.
        artifacts_finalized = True

    async def _finalize_terminated_run(
        *,
        error_code: str,
        message: str,
        aborted: bool,
        review_decision_id: str | None = None,
    ) -> None:
        """异常终止的唯一收尾路径：timeline → 交付物 → 终态帧。

        正文不在这里补写：正文只来自引擎落库的终态轮（运行结束时仍在进行的
        那一轮）。本 run 被预算/超时/abort 打断时不存在终态轮，也就没有正文；
        Web 层不再把流式片段拼成第二条真相源。

        软着陆（超时 / 预算耗尽）不追加系统说明、不发 error 帧；仅在完全
        无内容时补发终止原因，避免前端表现为「任务直接断了」。
        """
        if terminal_done_sent:
            return
        # 先把 redactor 滞留的尾巴推出：它属于当前轮已输出的文本，不推会让
        # 用户所见与时间线不一致。
        try:
            await _emit_text(_drain_text())
        except Exception:
            logger.warning("web.chat.path_redactor.flush_failed", exc_info=True)

        soft_landing = error_code in _SOFT_LANDING_CODES
        if not aborted and not soft_landing and message:
            payload = _terminal_error_payload(
                error_code=error_code,
                message=message,
                review_decision_id=review_decision_id,
            )
            await send_event(state, SERVER_ERROR, msg.conversation_id, payload)

        invalidate_tree_cache(session_id)
        anchor = await _last_assistant_message_id(deps, session_id)
        if anchor and projector.has_content():
            await _persist_execution_timeline(
                deps,
                session_id=session_id,
                message_id=anchor,
                projector=projector,
            )
        await _finalize_artifacts(
            anchor,
            reference_sources=_take_reference_sources() or None,
        )

        if anchor is None and not projector.has_content() and soft_landing:
            await send_event(
                state,
                SERVER_ERROR,
                msg.conversation_id,
                {"message": message or "任务已终止", "code": error_code},
            )
        await _emit_terminal_done(
            usage={},
            aborted=aborted,
            message_id=anchor,
        )

    try:
        base_questions_task = asyncio.create_task(
            _generate_followup_questions_for_request(
                deps,
                session_id=session_id,
                user_message=user_text,
                raw_attachments=msg.attachments,
                assistant_text=None,
                max_turns=5,
            )
        )
        with contextlib.suppress(Exception):
            session_queue._track_detached(base_questions_task)
    except Exception:
        base_questions_task = None

    lifecycle_task: asyncio.Task[Any] | None = None
    run_projection_task: asyncio.Task[Any] | None = None
    # 跨分片路径脱敏：按 token 切流的绝对路径可能被切断，逐片替换会把
    # `/tmp/g` 替成 [内部路径] 后让后缀 `z_pages/x.html` 漏出。这里滞留
    # 可能是路径中段的尾部，等下一片拼接后统一处理。
    path_redactor = StreamingPathRedactor()
    # 模型把原生工具调用写成纯文本（端点缺 tool-call parser）时，标记会被
    # 分片切成 `<|DSML|tool` + `_calls>` 之类，逐片清理无法识别。先由
    # MarkupStreamFilter 吞掉标记（含未闭合块），再交给路径脱敏处理正文。
    markup_filter = MarkupStreamFilter()
    # 参考来源块（HTML 注释内的 JSON）不得进入正文：模型把来源清单写在
    # 回答末尾，这里流式吞掉，供收尾时解析成结构化来源面板。
    reference_filter = ReferenceBlockStreamFilter()

    def _feed_text(raw: str) -> str:
        """分片入口：先剥工具标记，再吞来源块，最后做跨分片路径脱敏。"""
        return path_redactor.feed(reference_filter.feed(markup_filter.feed(raw)))

    def _drain_text() -> str:
        """取回各级过滤器滞留的尾巴（未闭合块在此丢弃）。"""
        tail = markup_filter.flush()
        tail = reference_filter.feed(tail) + reference_filter.flush()
        return path_redactor.feed(tail) + path_redactor.flush()

    def _take_reference_sources() -> list[ReferenceSource]:
        """取走从流里吞掉的来源块（无块时为空，由调用方回退到 URL 抽取）。"""
        return reference_filter.take_captured_sources()

    async def _emit_text(text: str) -> None:
        """推送并累积一段**已脱敏**正文。

        三个消费方同源，否则「用户看到的」与「时间线/预览里的」会分叉：
        chat.delta 推送、projector 迭代文本、追问生成的 preview。
        新增消费方一律加在这里，不要在各分支就地追加。
        """
        nonlocal streamed_assistant_preview, refined_questions_task
        if not text:
            return
        await send_event(
            state,
            SERVER_CHAT_DELTA,
            msg.conversation_id,
            {"text": text, "segmentId": projector.current_segment},
        )
        projector.on_iteration_text(text)
        web_proj = session_queue.get_or_create_web_runtime_projection(msg.conversation_id)
        seg = projector.current_segment
        if web_proj.streaming_segment != seg:
            # 新迭代段：上一段已结束（过程过语），正文从当前段重新开始。
            web_proj.streaming_segment = seg
            web_proj.streaming_text = ""
        web_proj.streaming_text += text
        if refined_questions_task is None:
            streamed_assistant_preview = f"{streamed_assistant_preview}{text}"
            if len(streamed_assistant_preview) >= 400:
                try:
                    refined_questions_task = asyncio.create_task(
                        _generate_followup_questions_for_request(
                            deps,
                            session_id=session_id,
                            user_message=user_text,
                            raw_attachments=msg.attachments,
                            assistant_text=streamed_assistant_preview,
                            max_turns=5,
                        )
                    )
                    with contextlib.suppress(Exception):
                        session_queue._track_detached(refined_questions_task)
                except Exception:
                    refined_questions_task = None

    # try 必须覆盖 rc.active=True 之后的全部路径：rc.active 是 run 生命周期的
    # 权威信号，一旦置 True，其后任何 await 点的异常或取消都必须经 finally
    # 把它翻回 False。旧结构中下方首个 await 位于 try 之外——取消恰好落在
    # 该处时，CancelledError（BaseException，不经 except Exception）直接
    # 上抛而 finally 根本不在其保护范围内，rc.active 残留 True，
    # 形成「幽灵运行中」。
    try:
        rc.active = True
        if run_presence is not None:
            await run_presence.touch(msg.conversation_id)
            presence_task = asyncio.create_task(run_presence.heartbeat(msg.conversation_id))
        _set_loading_active(
            session_queue,
            conversation_id=msg.conversation_id,
            active=True,
        )
        await _push_task_runtime_event(
            state,
            deps=deps,
            conversation_id=msg.conversation_id,
            session_id=session_id,
        )
        # 所有自然语言 TextChunk 都即时 send_event(SERVER_CHAT_DELTA) 推到正文，
        # 不做缓冲、不做打字机回放。正文只显示「当前轮次」的文本；该轮一旦结束
        # （下一轮开始）或出现工具调用，文本即归入 timeline，正文由前端
        # selectAnswerText 的同一规则隐藏。ReasoningChunk 走 projector 思考区；
        # ToolCall* 走 projector 时间线。

        chat_service = getattr(web_deps, "chat_service", None)
        if chat_service is None:
            await send_event(
                state,
                SERVER_ERROR,
                msg.conversation_id,
                {
                    "message": "Chat service not available",
                    "code": ProtocolErrorCode.INTERNAL_ERROR.value,
                },
            )
            return
        lifecycle_task = asyncio.create_task(
            _lifecycle_broadcaster(
                state,
                deps,
                session_queue,
                msg.conversation_id,
                session_id,
            )
        )
        run_projection_task = asyncio.create_task(
            _run_projection_flusher(
                deps,
                session_id=session_id,
                conversation_id=msg.conversation_id,
                session_queue=session_queue,
            )
        )
        async for event in chat_service.start_conversation(
            request,
            tool_workspace_path=tool_workspace_path,
            control=rc,
        ):
            if isinstance(event, IterationBoundary):
                if event.kind == "llm_start" and event.iteration > 1:
                    # 滞留的疑似路径尾部属于上一轮文本，必须在 on_iteration_boundary
                    # 推进 segment 之前吐出，否则会带上下一个 segmentId 落到新一轮。
                    await _emit_text(_drain_text())
                projector.on_iteration_boundary(event)
                if event.kind == "llm_start":
                    # 新迭代开始：推一帧全量快照。上一轮此时已结束，其文本随
                    # snapshot 进入 timeline（过程过语），正文从新一轮重新开始。
                    if event.iteration > 1:
                        await _push_timeline_event(
                            state,
                            conversation_id=msg.conversation_id,
                            session_id=session_id,
                            snapshot=projector.build_snapshot_dict(assistant_message_id),
                        )
                elif event.kind == "llm_end":
                    # 迭代结束：文本已在 TextChunk 即时推送，此处无需任何回放/flush。
                    pass
                continue

            if isinstance(event, TextChunk):
                _set_loading_active(
                    session_queue,
                    conversation_id=msg.conversation_id,
                    active=False,
                )
                # 单遍实时流式：即时推送自然语言正文到 chat.delta，并累积进
                # 「当前轮次」缓冲。segmentId 随 payload 一起推——前端收到不同
                # segmentId 时清空正文缓冲，该轮文本此刻已随切段 snapshot 进入
                # timeline（过程过语），正文只显示当前未结束的轮次。
                #
                # 路径过滤：LLM 在工具执行过程中可能看到宿主真实路径（bash 输出、
                # 工具结果里的物理落点），然后在回答里暴露出来。这些实现细节对用户
                # 没有意义，必须在实时推送链路就过滤掉——不能等历史回放时再处理
                # （用户在实时打字机效果中已经看到了）。按 token 切分的分片可能把
                # 一个绝对路径切成两半，故交给有状态 redactor 滞留疑似路径尾部，
                # 与下一片拼接后再统一替换。
                await _emit_text(_feed_text(event.text))

            elif isinstance(event, ReasoningChunk):
                _set_loading_active(
                    session_queue,
                    conversation_id=msg.conversation_id,
                    active=False,
                )
                projector.on_reasoning_delta(event.reasoning)
                session_queue.get_or_create_web_runtime_projection(
                    msg.conversation_id
                ).timeline_snapshot = projector.build_snapshot_dict(assistant_message_id)
                now = time.monotonic()
                if now - last_reasoning_push >= _REASONING_PUSH_INTERVAL_S:
                    reasoning_patch = projector.reasoning_patch()
                    if reasoning_patch is not None:
                        await _push_timeline_event(
                            state,
                            conversation_id=msg.conversation_id,
                            session_id=session_id,
                            patch=reasoning_patch,
                        )
                    last_reasoning_push = now
            elif isinstance(event, ToolCallStart):
                # 该轮会产生 tool_calls。此前已实时推送的 TextChunk 文本仍在正文展示；
                # 工具调用继续走 projector 时间线，无需清缓冲（已无正文缓冲）。
                _set_loading_active(
                    session_queue,
                    conversation_id=msg.conversation_id,
                    active=False,
                )
                tool_call_meta[event.tool_call_id] = (event.name, event.arguments)
                active_tool_call_ids.add(event.tool_call_id)
                web_runtime_proj = session_queue.get_or_create_web_runtime_projection(
                    msg.conversation_id
                )
                web_runtime_proj.tool_calls.append(
                    {
                        "id": event.tool_call_id,
                        "name": event.name,
                        "status": "running",
                        "arguments": event.arguments if isinstance(event.arguments, dict) else {},
                        "startedAt": int(time.time() * 1000),
                    }
                )
                patch = projector.on_tool_call_start(event, str(tool_workspace_path))
                web_runtime_proj.timeline_snapshot = projector.build_snapshot_dict(
                    assistant_message_id
                )
                if patch is not None:
                    await _push_timeline_event(
                        state,
                        conversation_id=msg.conversation_id,
                        session_id=session_id,
                        patch=patch,
                    )
                await _push_task_runtime_event(
                    state,
                    deps=deps,
                    conversation_id=msg.conversation_id,
                    session_id=session_id,
                )
            elif isinstance(event, ToolCallEnd):
                tool_name, tool_args = tool_call_meta.get(event.tool_call_id, ("", {}))
                if tool_name in ("present_files",) and not getattr(event.result, "is_error", False):
                    output_files.extend(
                        _extract_presented_paths(
                            tool_args,
                            tool_workspace_path,
                            session_root=session_root,
                        )
                    )
                verified_business_docx.update(_verified_business_docx_keys(tool_name, event.result))

                if tool_name == "document.patch" and not getattr(event.result, "is_error", False):
                    _doc_meta = getattr(event.result, "metadata", None) or {}
                    _doc_env = _doc_meta.get("documentEnvelope")
                    if _doc_env:
                        # 与 REST commit 端点的 _emit 载荷键集保持一致，
                        # 前端同一套 DocumentEventNotice 消费两条路径。
                        await send_event(
                            state,
                            SERVER_DOCUMENT_COMMITTED,
                            msg.conversation_id,
                            {
                                "conversationId": msg.conversation_id,
                                "envelope": _doc_env,
                                "actor": "ai",
                                "kind": "patch",
                                "patches": _doc_meta.get("documentPatches") or [],
                            },
                        )

                ui_artifact = getattr(event.result, "ui_artifact", None)
                if ui_artifact is not None and ui_artifact.artifact_type == "file_changes":
                    for change in getattr(ui_artifact, "file_changes", []) or []:
                        try:
                            file_changes.append(change.model_dump(mode="python"))
                        except Exception:
                            logger.warning("web.file_changes.invalid_artifact", exc_info=True)

                result_text = _extract_tool_result_text(event)
                web_runtime_proj = session_queue.get_or_create_web_runtime_projection(
                    msg.conversation_id
                )
                is_error = getattr(event.result, "is_error", False)
                _recommended = _extract_recommendation_payload(
                    tool_name, event, is_error, result_text
                )
                if _recommended is not None:
                    # 推荐卡片：recommend_experts 结果 JSON 或 activate_skill 对
                    # 专家包目标的失败元数据（旁路转正）。解析失败只记 warning，
                    # 不影响主链路（卡片是旁路表现层）。
                    _candidates = [c for c in _recommended if isinstance(c, dict)]
                    if _candidates:
                        _payload = ExpertRecommendEvent(
                            tool_call_id=event.tool_call_id,
                            candidates=_candidates,
                        ).model_dump(mode="json", exclude={"type"})
                        await send_event(
                            state,
                            SERVER_EXPERT_RECOMMEND,
                            msg.conversation_id,
                            _payload,
                        )
                        logger.info(
                            "web.expert_recommend.emitted conversation_id=%s "
                            "tool=%s tool_call_id=%s candidates=%d",
                            msg.conversation_id,
                            tool_name,
                            event.tool_call_id,
                            len(_candidates),
                        )
                    else:
                        logger.info(
                            "web.expert_recommend.no_valid_candidates tool=%s tool_call_id=%s",
                            tool_name,
                            event.tool_call_id,
                        )
                for tc in web_runtime_proj.tool_calls:
                    if tc.get("id") == event.tool_call_id:
                        tc["status"] = "error" if is_error else "done"
                        tc["endedAt"] = int(time.time() * 1000)
                        if not is_error:
                            tc["result"] = result_text[:2000] if result_text else None
                        break
                end_patch = projector.on_tool_call_end(event, str(tool_workspace_path))
                web_runtime_proj.timeline_snapshot = projector.build_snapshot_dict(
                    assistant_message_id
                )
                if end_patch is not None:
                    await _push_timeline_event(
                        state,
                        conversation_id=msg.conversation_id,
                        session_id=session_id,
                        patch=end_patch,
                    )
                active_tool_call_ids.discard(event.tool_call_id)
                if not active_tool_call_ids:
                    _set_loading_active(
                        session_queue,
                        conversation_id=msg.conversation_id,
                        active=True,
                    )
                await _push_task_runtime_event(
                    state,
                    deps=deps,
                    conversation_id=msg.conversation_id,
                    session_id=session_id,
                )
            elif isinstance(event, ToolClarifyRequest):
                # 澄清请求：推送点号顶层 type（tool.clarify_request），前端据此
                # 弹出提问卡片。生命周期相位由 agent_loop.set_phase 更新、由独立
                # lifecycle broadcaster 周期广播，此处不再重复推 SetPhasePatch。
                _set_loading_active(
                    session_queue,
                    conversation_id=msg.conversation_id,
                    active=True,
                )
                payload = event.model_dump()
                payload.pop("type", None)
                await send_event(
                    state,
                    SERVER_TOOL_CLARIFY_REQUEST,
                    msg.conversation_id,
                    payload,
                )
            elif isinstance(event, HeartbeatEvent):
                phase_patch = SetPhasePatch(
                    phase=HeartbeatPayload(
                        state=event.phase,
                        partial_tool_name=event.detail.partial_tool_name,
                        chars_so_far=event.detail.chars_so_far,
                        elapsed_s=event.elapsed_s,
                    )
                )
                await _push_timeline_event(
                    state,
                    conversation_id=msg.conversation_id,
                    session_id=session_id,
                    patch=phase_patch,
                )
            elif isinstance(event, Done):
                _set_loading_active(
                    session_queue,
                    conversation_id=msg.conversation_id,
                    active=False,
                )
                # 吐掉 redactor 滞留的尾巴：它属于正文结尾，不推等于正文缺字。
                await _emit_text(_drain_text())

                if event.usage:
                    set_usage = getattr(session_queue, "set_last_usage", None)
                    if callable(set_usage):
                        set_usage(msg.conversation_id, event.usage)

                assistant_message_id = getattr(event, "assistant_message_id", None)
                # 来源块已在 _drain_text 里流式吞掉（不会出现在正文）。没有标准块时
                # 同步执行 URL 兜底，确保实时事件与落库使用同一份结果。
                reference_sources = _take_reference_sources()
                if not reference_sources:
                    try:
                        reference_sources = await _generate_reference_sources(
                            deps, session_id=session_id, max_turns=5
                        )
                    except Exception:
                        logger.warning("web.reference_sources.fallback_failed", exc_info=True)
                # 先把执行过程与交付物落库，再发 done。done 的契约是"本轮已完全
                # 落库"：客户端收到后立即 sync 取定稿正文与元数据；若先发 done，
                # 这些晚落库的 CustomEntry seq 高于客户端水位，而前端进入 idle 后
                # 不再触发 sync，执行过程会缺失到手动刷新为止。
                if projector.has_content():
                    session_queue.get_or_create_web_runtime_projection(
                        msg.conversation_id
                    ).timeline_snapshot = projector.build_snapshot_dict(assistant_message_id)
                    if assistant_message_id:
                        await _persist_execution_timeline(
                            deps,
                            session_id=session_id,
                            message_id=assistant_message_id,
                            projector=projector,
                        )
                await _finalize_artifacts(
                    assistant_message_id,
                    reference_sources=reference_sources,
                )
                await _emit_terminal_done(
                    usage=event.usage,
                    aborted=False,
                    message_id=assistant_message_id,
                )
                _spawn_background(
                    _push_reference_event(
                        state,
                        conversation_id=msg.conversation_id,
                        assistant_message_id=assistant_message_id,
                        sources=reference_sources,
                    ),
                    label="reference",
                    session_queue=session_queue,
                )
                if base_questions_task is not None or refined_questions_task is not None:
                    _spawn_background(
                        _await_questions_and_push(
                            state,
                            conversation_id=msg.conversation_id,
                            assistant_message_id=assistant_message_id,
                            base_questions_task=base_questions_task,
                            refined_questions_task=refined_questions_task,
                        ),
                        label="questions",
                        session_queue=session_queue,
                    )
                await _push_task_runtime_event(
                    state,
                    deps=deps,
                    conversation_id=msg.conversation_id,
                    session_id=session_id,
                )
            elif isinstance(event, ErrorEvent):
                _set_loading_active(
                    session_queue,
                    conversation_id=msg.conversation_id,
                    active=False,
                )
                # 异常退出：正文已实时推送到正文区，收尾统一走 _finalize_terminated_run。
                # 中止不在这里短路：done 已不再携带正文；done 前必须保证
                # 正文已落库（引擎已落 assistant 消息则复用，否则走消息事件补写）。
                aborted = event.error_code == "aborted"
                await _finalize_terminated_run(
                    error_code=event.error_code,
                    message=event.message,
                    aborted=aborted,
                    review_decision_id=event.review_decision_id,
                )
                if projector.has_content():
                    # 只更新运行态快照供实时消费；落库已在 done 之前完成
                    # （见 _finalize_terminated_run），此处不再重复写 CustomEntry。
                    err_snapshot_mid = assistant_message_id
                    session_queue.get_or_create_web_runtime_projection(
                        msg.conversation_id
                    ).timeline_snapshot = projector.build_snapshot_dict(err_snapshot_mid)
                await _push_task_runtime_event(
                    state,
                    deps=deps,
                    conversation_id=msg.conversation_id,
                    session_id=session_id,
                )
            else:
                # 事件分发契约：任何未知事件类型不得静默吞掉。记录告警，
                # 从根上暴露契约缺口（新增事件类型忘了补 handler 时立即可见）。
                logger.warning(
                    "web.chat.unhandled_event_type=%s conversation_id=%s",
                    type(event).__name__,
                    msg.conversation_id,
                )
        if not terminal_done_sent:
            logger.warning(
                "stream ended without Done event; forcing chat.done (conversation_id=%s)",
                msg.conversation_id,
            )
            # 流式在无 Done 情况下结束：已实时推送的正文同样必须落库再 done，
            # 否则客户端对账到 idle 后这段正文会消失。复用唯一收尾路径。
            await _finalize_terminated_run(
                error_code="stream_truncated",
                message="",
                aborted=False,
            )
    except Exception:
        logger.exception("error running chat for conversation %s", msg.conversation_id)
        # runner 崩溃与 ErrorEvent 同族：统一收尾（error 帧交代崩溃，已流出的
        # 正文照常落库保留执行现场）。
        await _finalize_terminated_run(
            error_code=ProtocolErrorCode.INTERNAL_ERROR.value,
            message="Internal error",
            aborted=False,
        )
        try:
            if projector.has_content():
                # 只更新运行态快照；timeline 的落库已在 _finalize_terminated_run
                # 内完成（done 之前），此处重复落库会产生一条重复的 timeline entry。
                exc_snapshot_mid = assistant_message_id
                session_queue.get_or_create_web_runtime_projection(
                    msg.conversation_id
                ).timeline_snapshot = projector.build_snapshot_dict(exc_snapshot_mid)
                await _push_task_runtime_event(
                    state,
                    deps=deps,
                    conversation_id=msg.conversation_id,
                    session_id=session_id,
                )
        except Exception:
            logger.warning("web.chat.finalize_timeline.failed", exc_info=True)
    finally:
        # 终态清理顺序（关键不变量）：全部为同步语句（无 await），rc.active
        # 最先翻转——任何取消/异常都不会使 run 残留在 running 列表。否则
        # 刷新后 GET /conversations/running 仍列出它，前端 hydrateRun 重建
        # 流式气泡，使已落库的执行过程（timeline）被渲染成「第二段」
        # （执行过程被分割成两段）。
        if lifecycle_task is not None:
            lifecycle_task.cancel()
        if run_projection_task is not None:
            run_projection_task.cancel()
        # 同步内存清理（无 await，绝不被取消打断）：先把 run 移出 running 列表。
        # rc.active 是「run 进行中」的权威生命周期信号（is_conversation_running
        # 判活依据），最先翻转——后续任一步骤异常也不会残留 True。
        rc.active = False
        try:
            session_queue.settle_steering_after_run(msg.conversation_id)
        except Exception:
            logger.warning(
                "web.chat.steering_settle.failed conversation_id=%s",
                msg.conversation_id,
                exc_info=True,
            )
        try:
            _set_loading_active(
                session_queue,
                conversation_id=msg.conversation_id,
                active=False,
            )
        except Exception:
            logger.warning(
                "web.chat.set_loading_active.failed conversation_id=%s",
                msg.conversation_id,
                exc_info=True,
            )
        session_queue.finish_web_runtime(msg.conversation_id)
        # 在场证明最后清理：先同步取消心跳，再删键。此处若被取消，键也会在
        # RUN_TTL_SECONDS 内自然过期，非 owner worker 最多短暂误判 active。
        if presence_task is not None:
            presence_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await presence_task
        if run_presence is not None:
            await run_presence.clear(msg.conversation_id)
