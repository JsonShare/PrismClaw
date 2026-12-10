from __future__ import annotations

import copy
import logging
from dataclasses import replace
from typing import Any

from prismclaw.engine.execution.capabilities.catalog import RuntimeCatalog
from prismclaw.engine.experts.scope import ToolSurface
from prismclaw.engine.security.gate.types import ParallelTaskExtras
from prismclaw.engine.subagent.core.executor import SubAgentExecutor
from prismclaw.engine.subagent.runtime.collaboration import (
    SubagentCollaborationError,
    SubagentCollaborationService,
    SubagentRunLaunch,
)
from prismclaw.engine.subagent.runtime.parallel import ParallelTaskRuntimeRecord
from prismclaw.engine.subagent.runtime.records import AgentSessionRecord
from prismclaw.engine.toolkit.registry.tool_runtime import (
    ToolContext,
    error_result,
    text_result,
)
from prismclaw.schema.content.content_types import RuntimeControlArtifact, ToolResult

logger = logging.getLogger(__name__)


class SubagentControlTool:
    name = "subagent_control"
    description = (
        "管理当前主会话拥有的子代理。"
        "寻址使用 (agent_id, task_id) 组合，除 list 外两个键都必须提供；"
        "list 只按 agent_id 过滤，不接受 task_id。"
        "confirm_recovery=true 表示接受未决副作用的不确定性，不代表已回滚。"
    )
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["send", "status", "list", "interrupt", "resume", "close"],
            },
            "agent_id": {
                "type": "string",
                "description": (
                    "sub_agent 返回的完整 ag: 标识；除 list 外必须与 task_id 同时提供。"
                    "list 时作为可选的单代理过滤条件。"
                ),
            },
            "task_id": {
                "type": "string",
                "description": (
                    "sub_agent 后台派发返回的 pt: 任务标识；除 list 外必须与 agent_id "
                    "同时提供，二者组合定位一个 Run。list 不接受该参数。"
                ),
            },
            "content": {
                "type": "string",
                "description": "action='send' 时追加给 persistent Agent 的消息。",
            },
            "request_id": {
                "type": "string",
                "description": "可选幂等标识；send 重试时必须保持不变。",
            },
            "lifecycle": {
                "type": "string",
                "enum": ["one_shot", "persistent"],
                "description": "action='list' 时按生命周期过滤。",
            },
            "status": {
                "type": "string",
                "enum": ["idle", "running", "interrupted", "recovery_blocked", "closed"],
                "description": "action='list' 时按 Agent 状态过滤。",
            },
            "confirm_recovery": {
                "type": "boolean",
                "description": "resume 时接受未决工具副作用的不确定性；不会重放原调用。",
                "default": False,
            },
        },
        "required": ["action"],
        "additionalProperties": False,
    }
    side_effect = True
    is_concurrency_safe = False
    tool_class = "write"
    effect_class = "local_mutation"
    read_only_allowed = True
    skill_gated = False
    visibility_scope = "main_only"

    def __init__(
        self,
        *,
        collaboration: SubagentCollaborationService,
        capability_catalog: RuntimeCatalog,
        executor: SubAgentExecutor,
    ) -> None:
        self._collaboration = collaboration
        self._capability_catalog = capability_catalog
        self._executor = executor

    async def execute(self, args: dict[str, Any], context: ToolContext) -> ToolResult:
        call_id = str(args.get("_call_id") or "")
        action = args.get("action")
        if action not in {"send", "status", "list", "interrupt", "resume", "close"}:
            return error_result(call_id, f"subagent_control：无效 action {action!r}")
        agent_id = ""

        try:
            if action == "list":
                if str(args.get("task_id") or "").strip():
                    return error_result(
                        call_id,
                        "subagent_control：action='list' 不接受 'task_id'",
                    )
                filter_agent_id = str(args.get("agent_id") or "").strip()
                agents = await self._collaboration.list(
                    session_id=context.session_id,
                    lifecycle=args.get("lifecycle"),
                    status=args.get("status"),
                )
                if filter_agent_id:
                    agents = [agent for agent in agents if agent.agent_id == filter_agent_id]
                listed = [agent.model_dump(mode="json") for agent in agents]
                task_records = [
                    record
                    for record in await self._current_run_tasks(context)
                    if not filter_agent_id
                    or filter_agent_id in {record.agent_id, record.agent_name}
                ]
                task_items = [self._task_status_payload(record) for record in task_records]
                # lifecycle/status 是 persistent AgentSession 过滤条件；
                # one-shot task 没有这些字段，因此过滤结果只包含 persistent
                # agent 对应的 task，而不是把本轮全部任务清空。
                session_filters_active = bool(args.get("lifecycle") or args.get("status"))
                if session_filters_active:
                    visible_agent_ids = {agent.agent_id for agent in agents}
                    task_items = [
                        item
                        for item, record in zip(task_items, task_records, strict=False)
                        if record.agent_id in visible_agent_ids
                    ]
                scope_note = (
                    "仅显示当前 root run 的任务记录。"
                    if context.request_id
                    else "当前上下文缺少 request_id；未把无法确认轮次的历史任务混入。"
                )
                lines = [
                    f"当前会话共有 {len(agents)} 个符合条件的持久子代理，"
                    f"本轮有 {len(task_items)} 条真实派发记录。",
                    scope_note,
                ]
                for item in task_items:
                    lines.append(self._format_task_line(item))
                return text_result(
                    call_id,
                    "\n".join(lines),
                    metadata={"agents": listed, "tasks": task_items},
                )
            agent_id, task_id = await self._resolve_composite(args, context)
            if action == "status":
                task_record = await self._get_task(context, agent_id, task_id)
                session_record = None
                if task_record is not None:
                    session_record = await self._collaboration.records.get_session(
                        session_id=context.session_id,
                        agent_id=agent_id,
                    )
                if task_record is not None and session_record is None:
                    # 已先确认不存在 AgentSession，才能按 one-shot 降级；
                    # 存储故障、run 不匹配等仍由 collaboration.status 抛出。
                    payload = {
                        "agent": None,
                        "run": None,
                        "active_run": None,
                        "unacked_message_count": 0,
                    }
                else:
                    payload = await self._collaboration.status(
                        session_id=context.session_id,
                        agent_id=agent_id,
                        run_id=task_record.run_id if task_record is not None else None,
                    )
                run = payload.get("run") or {}
                task_payload = self._task_status_payload(task_record) if task_record else None
                if task_payload is not None:
                    payload["task"] = task_payload
                submission = (task_payload or {}).get("submission_status") or "unknown"
                display_name = (task_payload or {}).get("agent_name") or agent_id
                agent_line = (
                    f"Agent {display_name}（instance={agent_id}）："
                    f"status={payload['agent']['status']}，"
                    f"run_id={run.get('run_id') or '无'}，"
                    f"unacked={payload['unacked_message_count']}"
                    if payload.get("agent") is not None
                    else (
                        f"Agent {display_name}（instance={agent_id}）："
                        "one-shot execution（无持久 AgentSession）"
                    )
                )
                return text_result(
                    call_id,
                    "\n".join(
                        [
                            agent_line,
                            (
                                f"task={task_id} execution="
                                f"{(task_payload or {}).get('execution_status', 'unknown')} "
                                f"submission={submission}"
                            ),
                        ]
                    ),
                    metadata=payload,
                )

            agent = await self._owned_agent(context.session_id, agent_id)
            request_id = args.get("request_id")
            if action == "interrupt":
                updated = await self._collaboration.interrupt(
                    session_id=context.session_id,
                    agent_id=agent_id,
                    request_id=request_id,
                )
                return self._agent_result(call_id, "已请求在安全边界中断", updated)
            if action == "close":
                updated = await self._collaboration.close(
                    session_id=context.session_id,
                    agent_id=agent_id,
                    request_id=request_id,
                )
                return self._agent_result(call_id, "已关闭子代理", updated)

            launch = self._build_launch(
                agent,
                context,
                call_id=call_id,
            )
            if action == "send":
                content = args.get("content")
                if not isinstance(content, str) or not content.strip():
                    return error_result(
                        call_id,
                        "subagent_control：action='send' 需要非空 'content'",
                    )
                updated, message_id, replayed = await self._collaboration.send_message(
                    session_id=context.session_id,
                    agent_id=agent_id,
                    content=content,
                    request_id=request_id,
                    launch=launch,
                )
                result = self._agent_result(call_id, "消息已持久化并调度", updated)
                result.metadata = {**(result.metadata or {}), "message_id": message_id}
                if not replayed:
                    result.runtime_control = self._followup_control(
                        context=context,
                        agent=updated,
                        task_id=task_id,
                        action=action,
                    )
                return result

            updated = await self._collaboration.resume(
                session_id=context.session_id,
                agent_id=agent_id,
                launch=launch,
                confirm_recovery=args.get("confirm_recovery") is True,
            )
            result = self._agent_result(call_id, "恢复流程已处理", updated)
            if not result.is_error:
                result.runtime_control = self._followup_control(
                    context=context,
                    agent=updated,
                    task_id=task_id,
                    action=action,
                )
            return result
        except (SubagentCollaborationError, ValueError) as exc:
            return error_result(call_id, f"subagent_control：{exc}")
        except Exception as exc:
            logger.exception("subagent control failed action=%s agent_id=%s", action, agent_id)
            return error_result(
                call_id,
                f"subagent_control：{type(exc).__name__}: {exc}",
            )

    @staticmethod
    async def _current_run_tasks(context: ToolContext) -> list[Any]:
        store = context.task_runtime.parallel_task_store
        if store is None or not context.request_id:
            return []
        records = await store.list_for_session(session_id=context.session_id)
        return [record for record in records if record.root_run_id == context.request_id]

    @staticmethod
    async def _get_task(
        context: ToolContext,
        agent_id: str,
        task_id: str,
    ) -> ParallelTaskRuntimeRecord | None:
        store = context.task_runtime.parallel_task_store
        if store is None:
            return None
        return await store.get(
            session_id=context.session_id,
            agent_id=agent_id,
            task_id=task_id,
        )

    @classmethod
    def _task_status_payload(cls, record: ParallelTaskRuntimeRecord) -> dict[str, Any]:
        projection = dict(record.projection_payload or {})
        envelope = projection.get("subagent_envelope")
        if not isinstance(envelope, dict):
            envelope = {}
        result_envelope = envelope.get("result_envelope")
        if not isinstance(result_envelope, dict):
            result_envelope = {}
        handoff = projection.get("latest_handoff")
        if not isinstance(handoff, dict):
            handoff = {}
        validation = envelope.get("artifact_validation")
        if not isinstance(validation, dict):
            validation = {}
        handoff_validation = envelope.get("handoff_validation")
        artifact_refs = result_envelope.get("artifact_refs")
        if not isinstance(artifact_refs, list):
            artifact_refs = []
        missing = validation.get("missing")
        if not isinstance(missing, list):
            missing = []
        questions = (
            handoff.get("missing_facts_or_files")
            or handoff.get("next_stage_questions")
            or result_envelope.get("open_questions")
            or []
        )
        return {
            "task_id": record.task_id,
            "agent_id": record.agent_id,
            "agent_name": record.agent_name,
            "run_id": record.run_id or envelope.get("run_id"),
            "child_session_id": envelope.get("child_session_id"),
            "call_id": record.source_call_id,
            "task_goal": record.task_goal_preview,
            "execution_status": record.status,
            "outcome": projection.get("outcome") or envelope.get("outcome"),
            "submission_status": envelope.get("submission_status"),
            "submission_attempts": envelope.get("submission_attempts"),
            "handoff_id": envelope.get("handoff_id"),
            "handoff_validation": (
                handoff_validation.get("status")
                if isinstance(handoff_validation, dict)
                else None
            ),
            "artifact_status": validation.get("status"),
            "artifact_refs": [str(ref) for ref in artifact_refs[:10]],
            "missing_artifacts": [str(ref) for ref in missing[:10]],
            "open_questions": cls._bounded_preview(questions),
            "partial_reason": projection.get("partial_reason")
            or result_envelope.get("partial_reason"),
            "to_agent": handoff.get("to_agent"),
            "stage": handoff.get("stage"),
            "handoff_status": handoff.get("status"),
            "error_summary": record.error_summary,
            "created_at_epoch_ms": record.created_at_epoch_ms,
            "completed_at_epoch_ms": record.completed_at_epoch_ms,
        }

    @staticmethod
    def _bounded_preview(value: object, *, limit: int = 5) -> list[object]:
        if not isinstance(value, list):
            return []
        preview: list[Any] = []
        for item in value[:limit]:
            if isinstance(item, str):
                preview.append(item[:500] + ("…" if len(item) > 500 else ""))
            elif isinstance(item, dict):
                preview.append(
                    {
                        str(key): (
                            str(text)[:500] + ("…" if len(str(text)) > 500 else "")
                            if isinstance(text, str)
                            else text
                        )
                        for key, text in list(item.items())[:8]
                    }
                )
            else:
                preview.append(item)
        return preview

    @staticmethod
    def _format_task_line(item: dict[str, Any]) -> str:
        identity = item.get("agent_name") or item.get("agent_id")
        line = (
            f"- {identity} task={item['task_id']} "
            f"execution={item.get('execution_status')} "
            f"submission={item.get('submission_status') or 'unknown'}"
        )
        if item.get("handoff_id"):
            line += f" handoff={item['handoff_id']}"
        if item.get("artifact_status"):
            line += f" artifacts={item['artifact_status']}"
        if item.get("missing_artifacts"):
            line += f" missing={item['missing_artifacts']}"
        if item.get("partial_reason"):
            reason = str(item["partial_reason"])
            line += f" partial={reason[:300]}"
        return line

    async def _resolve_composite(
        self,
        args: dict[str, Any],
        context: ToolContext,
    ) -> tuple[str, str]:
        """校验并返回 ``(agent_id, task_id)`` 组合。

        ``(agent_id, task_id)`` 组合唯一标识一个 Run：agent 可以有多个 task，
        但一个 task 只属于一个 agent。非 list 动作必须同时提供两个键，
        并能在当前会话的并行任务记录中找到该组合。
        """
        agent_id = str(args.get("agent_id") or "").strip()
        task_id = str(args.get("task_id") or "").strip()
        if not agent_id or not task_id:
            missing = "agent_id" if not agent_id else "task_id"
            raise SubagentCollaborationError(
                f"action={args.get('action')!r} 需要同时提供 'agent_id' 与 "
                f"'task_id'（缺少 {missing}）"
            )

        store = context.task_runtime.parallel_task_store
        if store is None:
            raise SubagentCollaborationError("当前会话缺少并行任务存储，无法按组合键定位子代理任务")
        record = await store.get(
            session_id=context.session_id,
            agent_id=agent_id,
            task_id=task_id,
        )
        if record is not None:
            return agent_id, task_id

        records = await store.list_for_session(session_id=context.session_id)
        owner = next((item for item in records if item.task_id == task_id), None)
        if owner is not None and (
            owner.agent_id == agent_id or owner.agent_name == agent_id
        ):
            # Lead 从 handoff 看到的是包内成员 ID；状态工具同时接受它和
            # 运行时 agent_id，但返回的 persistent 查询仍用真实实例 ID。
            return owner.agent_id, task_id
        if owner is not None:
            raise SubagentCollaborationError(
                f"task_id {task_id!r} 属于 agent {owner.agent_id!r}"
                f"（{owner.agent_name or 'unknown'}），"
                f"与提供的 agent_id {agent_id!r} 不匹配"
            )
        raise SubagentCollaborationError(
            f"当前会话中未找到 (agent_id={agent_id!r}, task_id={task_id!r}) 对应的子代理任务"
        )

    async def _owned_agent(self, session_id: str, agent_id: str) -> AgentSessionRecord:
        agent = await self._collaboration.records.get_session(
            session_id=session_id,
            agent_id=agent_id,
        )
        if agent is None:
            raise SubagentCollaborationError(f"当前会话中未找到子代理 {agent_id!r}")
        return agent

    def _build_launch(
        self,
        agent: AgentSessionRecord,
        context: ToolContext,
        *,
        call_id: str,
    ) -> SubagentRunLaunch:
        entry = self._capability_catalog.get_agent_entry(agent.agent_name)
        if entry is None:
            raise SubagentCollaborationError(
                "definition_changed: current agent definition is unavailable"
            )
        overrides = agent.definition_snapshot.get("overrides") or {}
        if not isinstance(overrides, dict):
            raise SubagentCollaborationError("definition snapshot overrides are invalid")
        manifest = entry.manifest.model_copy(update=overrides)
        registry = self._capability_catalog.tool_registry
        if registry is None:
            raise SubagentCollaborationError("当前能力目录没有工具注册表")
        parent_ctx = _control_child_context(context)
        team_snapshot = agent.definition_snapshot.get("expert_team")
        if team_snapshot is not None:
            surface = team_snapshot["tool_surface"]
            scope = parent_ctx.session_scope
            # session_scope 为 None 表示无作用域上下文（headless/测试/装配未就绪），
            # 保持 None 语义＝不限制，不凭空创建作用域。
            if scope is not None:
                restored_surface = ToolSurface(
                    active=frozenset(surface["active"]),
                    deferred=frozenset(surface["deferred"]),
                    member=frozenset(surface["member"]),
                    restricted=surface["restricted"],
                )
                parent_ctx.session_scope = replace(
                    scope, member=True, tool_surface=restored_surface
                )
            parent_ctx.team_registry = None
        return SubagentRunLaunch(
            manifest=manifest,
            executor=self._executor,
            parent_ctx=parent_ctx,
            tool_registry=registry,
            call_id=call_id,
            agent_source=agent.agent_source,
            overrides=overrides,
        )

    @staticmethod
    def _followup_control(
        *,
        context: ToolContext,
        agent: AgentSessionRecord,
        task_id: str,
        action: str,
    ) -> RuntimeControlArtifact:
        """Mark a successful follow-up as the newest state for this agent.

        This is not a fake accepted handoff or a completion claim.  It tells
        the wait-state projection that the previous question/blocker has been
        superseded by an explicit control action; a later real handoff can
        still report needs-input again.
        """

        return RuntimeControlArtifact(
            delivery_facts={
                "members": [
                    {
                        "task_id": task_id,
                        "run_id": agent.active_run_id,
                        "agent_id": agent.agent_id,
                        "agent_name": agent.agent_name,
                        "lifecycle": agent.lifecycle,
                        "execution_status": f"control_{action}",
                        "submission_status": "control_followup",
                        "handoff_status": None,
                        "root_run_id": context.request_id or None,
                    }
                ],
            }
        )

    @staticmethod
    def _agent_result(
        call_id: str,
        message: str,
        agent: AgentSessionRecord,
    ) -> ToolResult:
        result = text_result(
            call_id,
            f"{message}：{agent.agent_id}（status={agent.status}）",
            metadata={"agent": agent.model_dump(mode="json")},
        )
        result.is_error = agent.status == "recovery_blocked"
        return result


def _control_child_context(context: ToolContext) -> ToolContext:
    parent_extras = context.task_runtime
    context.task_runtime = ParallelTaskExtras(task_runtime=parent_extras.task_runtime)
    try:
        child = copy.deepcopy(context)
    finally:
        context.task_runtime = parent_extras
    child.task_runtime = ParallelTaskExtras(
        task_runtime=parent_extras.task_runtime,
        parallel_task_store=parent_extras.parallel_task_store,
    )
    child.completion_state = context.completion_state
    child.hook_dispatcher = context.hook_dispatcher
    child.abort = context.abort
    child.task_manager = context.task_manager
    child.subagent_terminal_sink = context.subagent_terminal_sink
    return child


__all__ = ["SubagentControlTool"]
