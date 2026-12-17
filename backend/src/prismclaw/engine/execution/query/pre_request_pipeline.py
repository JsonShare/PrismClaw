from __future__ import annotations

import copy
import json
import logging
import time as _time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from prismclaw.engine.compression._result_budget import RESULT_DYNAMIC_CHARS_FACTOR
from prismclaw.engine.compression.compaction import estimate_tokens
from prismclaw.engine.compression.digest import build_tool_pool_id
from prismclaw.engine.compression.file_reinjection import (
    build_file_reinjection_messages,
)
from prismclaw.engine.context.microcompact import (
    batch_microcompact_tick,
)
from prismclaw.engine.execution.checkpoint import RequestAssemblySnapshot
from prismclaw.engine.execution.query._turn_helpers import TurnPreflightResult
from prismclaw.engine.execution.query.builder import rebuild_query_loop_state
from prismclaw.engine.execution.query.context_preparation import build_static_context_for_runner
from prismclaw.engine.execution.query.state import QueryLoopState
from prismclaw.engine.execution.query.turn_planner import TurnPlanner
from prismclaw.engine.execution.request.model_fallback import resolve_model_max_output
from prismclaw.engine.state.turn_state import ToolGovernanceState, TurnState
from prismclaw.infra.workspace_paths import session_dir_in
from prismclaw.schema.agent.session import SystemReminderProjection
from prismclaw.schema.llm.request import PackedLLMRequest
from prismclaw.schema.session.types import SessionTree
from prismclaw.schema.shared.utils import count_image_parts

if TYPE_CHECKING:
    import asyncio

    from prismclaw.engine.compression.orchestrator import (
        CompressionOrchestrator,
        CompressionPreparation,
    )
    from prismclaw.engine.compression.zone_budget import ResolvedBudget
    from prismclaw.engine.execution.loop.deps import AgentRunnerDeps
    from prismclaw.engine.execution.query.turn_planner import TurnPlan
    from prismclaw.engine.execution.request.system_prompt import PromptInputs
    from prismclaw.engine.toolkit.registry.tool_runtime import ToolContext
    from prismclaw.schema.agent.types import RunRequest
    from prismclaw.schema.services.skills import SkillInvocationState
    from prismclaw.schema.session.cache_types import CompressionRuntimeState

logger = logging.getLogger(__name__)


def _discovered_in_order(turn_state: TurnState) -> list[str]:
    """按发现顺序返回已发现工具名（append_only 的尾部追加顺序来源）。"""
    ledger = getattr(turn_state, "discovered_tool_ledger", None)
    if ledger is None:
        return []
    records = sorted(
        getattr(ledger, "records", []),
        key=lambda record: int(getattr(record, "discovery_order", 0) or 0),
    )
    return [
        str(record.canonical_name) for record in records if getattr(record, "canonical_name", "")
    ]


def order_visible_tools_append_only(
    *,
    sorted_visible_tools: list[Any],
    discovered_ordered_names: list[str],
) -> list[Any]:
    """append_only 顺序：核心可见工具保持传入 registry 排序，已发现工具追加到末尾。

    ``sorted_visible_tools`` 必须是 ``ToolRegistry.list_tools(...)`` 的产物
    （已按 (is_mcp, name) 排序）。本函数只做「核心在前、发现追加在后」的分区，
    不重排核心前缀。
    """
    discovered = set(discovered_ordered_names)
    core = [tool for tool in sorted_visible_tools if getattr(tool, "name", None) not in discovered]
    by_name = {getattr(tool, "name", ""): tool for tool in sorted_visible_tools}
    tail = [by_name[name] for name in discovered_ordered_names if name in by_name]
    return [*core, *tail]


def _build_request_snapshot(
    *,
    request_id: str | None,
    query_loop_state: QueryLoopState,
    effective_model: str,
    packed_request: PackedLLMRequest,
    tools_for_llm: list[Any],
) -> RequestAssemblySnapshot:
    return RequestAssemblySnapshot(
        request_id=str(request_id or ""),
        query_loop_revision_id=query_loop_state.loop_revision_id,
        model=effective_model,
        messages_for_api=list(packed_request.messages),
        system=packed_request.system,
        context_payload=packed_request.context_payload,
        tool_schemas_fingerprint=build_tool_pool_id(tools_for_llm) if tools_for_llm else None,
        cache_strategy=dict(packed_request.cache_strategy or {}),
    )


def _collect_active_tool_call_ids(
    messages: Iterable[Mapping[str, Any] | SystemReminderProjection],
) -> set[str]:
    active_tool_call_ids: set[str] = set()
    for msg in messages:
        if isinstance(msg, SystemReminderProjection):
            continue
        if msg.get("role") == "tool":
            tool_call_id = msg.get("tool_call_id")
            if isinstance(tool_call_id, str):
                active_tool_call_ids.add(tool_call_id)
        if msg.get("role") == "assistant":
            tool_calls = msg.get("tool_calls")
            if isinstance(tool_calls, list):
                for tool_call in tool_calls:
                    if isinstance(tool_call, dict):
                        call_id = tool_call.get("id")
                        if isinstance(call_id, str):
                            active_tool_call_ids.add(call_id)
    return active_tool_call_ids


def format_turn_plan_log(plan: TurnPlan) -> str:
    """单行 `TurnPlan` 摘要（G4）。

    抽成纯函数只为可测：字段清单就是「plan 的全部决策」，
    新增字段必须同步进来，否则观测会与真实决策脱节。
    """
    return (
        f"turn_plan visible_tools={len(plan.toolset.visible_tools_for_llm)} "
        f"searchable={len(plan.toolset.searchable_tools)} "
        f"headless={plan.headless}"
    )


@dataclass
class PreparedTurn:
    tools_for_llm: list[Any]
    callable_tools: tuple[str, ...]
    resolved_toolset: Any
    turn_state_delta: TurnState
    audit_trail: list[dict[str, Any]]
    query_loop_state: QueryLoopState
    prompt_inputs: PromptInputs
    # 预算对象整份传下来：h / tools_wire / window 都从它派生，
    # 拆成散值会让下游为了拿 window 回 registry 取，等于造第二真值。
    resolved_budget: ResolvedBudget
    preflight: TurnPreflightResult | None = None
    compression_preparation: CompressionPreparation | None = None

    @property
    def history_budget(self) -> int:
        """h：与 ``resolved_budget.history`` 同源，不存第二份。"""
        return self.resolved_budget.history

    @property
    def tools_wire_tokens(self) -> int:
        """工具 schema 线上开销：与 ``resolved_budget.tools_wire`` 同源。"""
        return self.resolved_budget.tools_wire


class PreRequestPipeline:
    """
    Pipeline for constructing the request to the LLM.
    This pipeline MUST be functional: it should NOT mutate the provided `tree` or global state.
    It takes immutable snapshots as input and returns a `PreparedTurn`.
    """

    async def run(
        self,
        *,
        request: RunRequest,
        deps: AgentRunnerDeps,
        tree: SessionTree,
        turn_state: TurnState,
        tool_workspace_path: str | None,
        effective_model: str,
        tool_ctx: ToolContext,
        skill_invocation: SkillInvocationState | None,
        attachment_guidance: str | None,
        query_loop_state: QueryLoopState,
        compression_runtime: CompressionRuntimeState,
        abort_event: asyncio.Event,
        compression_orchestrator: CompressionOrchestrator,
    ) -> PreparedTurn:
        _deepcopy_start = _time.monotonic()
        new_turn_state = copy.deepcopy(turn_state)
        _deepcopy_ms = (_time.monotonic() - _deepcopy_start) * 1000
        if _deepcopy_ms > 1.0:
            logger.debug("pre_request_deepcopy %.1fms", _deepcopy_ms)
        audit_trail: list[dict[str, Any]] = []

        # ① 唯一决策点：governance / 熔断剔除 / 无头 都在这里
        # 算一次，后续静态壳与工具面共同消费，不再各自收窄（R3）。
        _tls = query_loop_state.tracking.tool_loop_state
        _frozen_tools = frozenset(_tls.frozen_tools) if _tls is not None else frozenset()
        plan = TurnPlanner().plan(
            deps=deps,
            turn_state=turn_state,
            tool_ctx=tool_ctx,
            skill_invocation=skill_invocation,
            frozen_tools=_frozen_tools,
        )
        logger.info(format_turn_plan_log(plan))
        subagent_depth = tool_ctx.subagent_depth if tool_ctx else 0

        # ② 工具面与静态壳共用 plan 的同一份终集（已含熔断剔除）。
        # 任何二次收窄都会让 `<tools>` 与实发工具面分叉。
        visible_tool_names = set(plan.toolset.visible_tools_for_llm)
        _callable_tools = set(plan.toolset.callable_tools)

        # ③ 静态壳：只消费 workspace 事实 + model + 本轮终集，不受复杂度
        # 影响（R1）。
        static_plan = await build_static_context_for_runner(
            request=request,
            deps=deps,
            tree=tree,
            tool_workspace_path=tool_workspace_path,
            effective_model=effective_model,
            skill_invocation=skill_invocation,
            discovered_tools=turn_state.discovered_tool_names(),
            subagent_depth=subagent_depth,
            visible_tool_names=visible_tool_names,
            session_scope=tool_ctx.session_scope,
        )

        # 工具数组顺序收口（批 4b-2）：append_only 保护前缀缓存——核心可见工具
        # 沿用 registry 稳定排序，本轮已发现工具只追加到末尾，绝不重排/中间插入。
        _sorted_tools = deps.tools.list_tools(
            visible_tool_names,
            subagent_depth=subagent_depth,
        )
        # AgentRunnerDeps.config 是必填 dataclass 字段（AgentRunConfig），
        # tool_mutation_policy 是 Literal 字段：直接读，不存在"缺失即默认"。
        _tool_policy = deps.config.tool_mutation_policy
        if _tool_policy == "unbounded":
            tools_for_llm = [deps.tools._to_openai_function(tool) for tool in _sorted_tools]
        else:
            if _tool_policy == "frozen":
                logger.warning(
                    "tool_mutation_policy=frozen is incompatible with dynamic "
                    "discovery; degrading to append_only"
                )
            _discovered = _discovered_in_order(turn_state)
            _ordered = order_visible_tools_append_only(
                sorted_visible_tools=_sorted_tools,
                discovered_ordered_names=_discovered,
            )
            tools_for_llm = [deps.tools._to_openai_function(tool) for tool in _ordered]
            _tail_appended = [n for n in _discovered if n in visible_tool_names]
            if _tail_appended:
                logger.info(
                    "tools_order cache_invalidated=tail_append visible=%d tail_appended=%d",
                    len(tools_for_llm),
                    len(_tail_appended),
                )
        tools_for_llm = tools_for_llm or []
        state_contract = (
            tool_ctx.completion_state.review_contract
            if tool_ctx.completion_state is not None
            else None
        )
        task_contract = (
            tool_ctx.task_spec.review_contract if tool_ctx.task_spec is not None else None
        )
        if (
            state_contract is not None
            and task_contract is not None
            and state_contract != task_contract
        ):
            raise RuntimeError("review_engine_binding_immutable")
        review_contract = state_contract or task_contract
        from prismclaw.engine.toolkit.document_review.schema_projection import (
            project_review_tool_schema,
        )

        tools_for_llm = project_review_tool_schema(tools_for_llm, review_contract)
        declared_tool_names = set(deps.tools.names())
        # 必须使用过滤后的可见集，否则 governance 审计里仍声称写工具可见，
        # 与实发 tools_for_llm 不一致。
        visible_name_set = set(visible_tool_names)
        # P0-①（工具注入量观测）：visible 子集的真实 wire 字节
        # （json.dumps 即请求体实发字符），与 declared 数一起给出
        # 注册→注入衰减明细。区别于 registry.wire_tokens_estimate()
        # 的全注册表 token 上界估算，此值为治理过滤后的实发口径。
        if tools_for_llm:
            logger.info(
                "tools_wire visible=%d declared=%d wire_bytes=%d",
                len(tools_for_llm),
                len(declared_tool_names),
                len(json.dumps(tools_for_llm, ensure_ascii=False).encode("utf-8")),
            )
        governance_state = ToolGovernanceState.from_contract(
            declared_tools=declared_tool_names,
            visible_tools=visible_tool_names,
            callable_tools=list(_callable_tools),
            gated_tools=plan.toolset.denied_tools,
            discovered_tool_names=turn_state.discovered_tool_names(),
            active_skill_name=getattr(skill_invocation, "skill_name", None),
            restricted=(
                visible_name_set != declared_tool_names or _callable_tools != declared_tool_names
            ),
        )
        new_turn_state.canonical_decision_state.tool_governance_state = governance_state
        new_turn_state.capability_decision_bundle.tool_governance = governance_state
        new_turn_state.capability_decision_bundle.decision_digest = ""

        # 3. Context Assembly
        source_message_set = query_loop_state.query_view.source_messages

        # Layer 3: microcompact — read-time projection on messages_for_query.
        # Clears old tool_result content while preserving the pair structure.
        # When working_dir is available, cleared results are archived to disk
        # and replaced with <persisted-output> references (readable via Read tool).
        effective_message_set = source_message_set
        # working_dir 必须是 session 根（不是 workspace 根）—— 否则 microcompact
        # 会把 tool_results mkdir 到 workspace 根，与 session 级隔离冲突。
        _mc_ws = tool_workspace_path
        _mc_sid = tool_ctx.session_id
        mc_working_dir: str | None = (
            str(session_dir_in(Path(str(_mc_ws)), _mc_sid)) if _mc_ws and _mc_sid else None
        )

        # batch 触发：不每轮滚动改写；只累加 R 区字符，超预算才批量清理一次。
        # 阈值 = 动态区 token 预算 × 字符系数。dynamic 段由预算对象独家持有
        # （档位比例 × 模型窗口已在 zone_budget 解析完毕），此处不再二次解析模型。
        microcompact_result = None
        try:
            _new_counter, _new_total, microcompact_result = batch_microcompact_tick(
                messages=list(source_message_set.messages),
                counter=compression_runtime.tool_result_chars_since_cleanup,
                prev_total=compression_runtime.tool_result_chars_probe,
                threshold=(
                    static_plan.shell_snapshot.resolved_budget.dynamic * RESULT_DYNAMIC_CHARS_FACTOR
                ),
                working_dir=mc_working_dir,
            )
            compression_runtime.tool_result_chars_since_cleanup = _new_counter
            compression_runtime.tool_result_chars_probe = _new_total
        except Exception:
            microcompact_result = None

        if microcompact_result is not None and microcompact_result.changed:
            effective_message_set = source_message_set.replace_messages(
                microcompact_result.messages
            )

        # Layer 6: file re-injection — only after a compaction has occurred;
        # ephemeral (query-time rebuild, never persisted into the tree).
        # 是否注入由函数内部按「本分支是否发生过 CompactionEntry」判断，
        # 与本轮问题难度无关，故此处无条件调用。
        reinjected: list[Any] = build_file_reinjection_messages(
            tree=tree,
            estimate_tokens=estimate_tokens,
        )
        if reinjected:
            effective_message_set = effective_message_set.replace_messages(
                [*effective_message_set.messages, *reinjected]
            )

        compression_preparation = await compression_orchestrator.prepare_turn(
            request=request,
            deps=deps,
            tree=tree,
            static_result=static_plan,
            attachment_guidance=attachment_guidance,
            query_loop_state=rebuild_query_loop_state(
                query_loop_state,
                messages_for_query=effective_message_set,
            ),
            compression_runtime=compression_runtime,
            model=effective_model,
            abort_event=abort_event,
            turn_state=turn_state,
            model_max_output=resolve_model_max_output(effective_model),
            visible_tool_names=visible_tool_names,
        )

        preflight: TurnPreflightResult | None = None
        if compression_preparation.preflight and compression_preparation.preflight.packed_request:
            preflight = compression_preparation.preflight

        # 4. State Pruning:替换状态只保留当前请求仍在使用的 tool_call_id，防止无界增长。
        # 必须拿到打包后的消息才能判断「仍在使用」；preflight 缺失时无从判断，
        # 传空集会把全部冻结替换/seen_ids 清空（反而丢掉缓存前缀稳定性）。
        if new_turn_state.replacement_state and preflight is not None:
            removed_ids = new_turn_state.replacement_state.retain_only(
                _collect_active_tool_call_ids(preflight.packed_request.messages)
            )
            for removed_id in removed_ids:
                audit_trail.append(
                    {"action": "pruned_replacement_state", "tool_call_id": removed_id}
                )

        packed_request = preflight.packed_request if preflight is not None else None
        # 批 4b-2：为 client 填充 input_budget
        # （absolute=window−image_tokens，仅影响钳制与日志，不改 history 预算计算）。
        if packed_request is not None:
            # AgentRunConfig.vision 是必填子模型（VisionConfig），
            # tokens_per_image / max_images_inline 均为 ge=0 的必填 int 字段：
            # 直接读。原实现把读取包在 except Exception 里、失败即当 0 张图片，
            # 配置错误会被静默降级成"无图预算"，预算面失真且无日志。
            _tpr = int(deps.config.vision.tokens_per_image)
            _cap = int(deps.config.vision.max_images_inline)
            _image_tokens = min(count_image_parts(packed_request.messages), _cap) * _tpr
            # 毛窗口取自静态壳快照的预算对象（几何唯一实现）。
            _window = int(static_plan.shell_snapshot.resolved_budget.window)
            _input_budget = max(0, _window - _image_tokens)
            packed_request.input_budget = _input_budget
        prepared_query_loop_state = rebuild_query_loop_state(
            query_loop_state,
            messages_for_query=effective_message_set,
            compression_state=compression_preparation,
        )
        if preflight is not None:
            preflight.request_snapshot = _build_request_snapshot(
                request_id=getattr(request, "request_id", None),
                query_loop_state=prepared_query_loop_state,
                effective_model=effective_model,
                packed_request=preflight.packed_request,
                tools_for_llm=tools_for_llm,
            )

        return PreparedTurn(
            tools_for_llm=tools_for_llm,
            callable_tools=tuple(sorted(_callable_tools)),
            resolved_toolset=plan.toolset,
            turn_state_delta=new_turn_state,
            audit_trail=audit_trail,
            query_loop_state=prepared_query_loop_state,
            prompt_inputs=static_plan.prompt_inputs,
            resolved_budget=static_plan.shell_snapshot.resolved_budget,
            preflight=preflight,
            compression_preparation=compression_preparation,
        )
