from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from prismclaw.engine.execution.capabilities.view import SkillView
from prismclaw.engine.execution.skills.runtime_state import coerce_active_invocation
from prismclaw.engine.execution.skills.scope_activation import (
    entry_for_manifest,
    resolve_designated_in_scope,
)
from prismclaw.engine.toolkit.registry.tool_runtime import (
    ToolContext,
    error_result,
    text_result,
)
from prismclaw.schema.content.content_types import (
    RuntimeControlArtifact,
    ToolContextModifier,
    ToolResult,
    ToolSkillExecutionStrategy,
    ToolSkillInvocation,
)
from prismclaw.schema.services.skills import (
    SkillIdentity,
    SkillInvocation,
    SkillInvocationState,
    normalize_skill_ref,
)

if TYPE_CHECKING:
    from prismclaw.engine.execution.skills.runtime import SkillRuntime

logger = logging.getLogger(__name__)


class ActivateSkillTool:
    """Activate a discovered skill from inside the agent loop.

    Skill discovery (``skill_search`` / the available-skills listing) only
    returns names and descriptions; without an explicit activation verb the
    model has no way to load a skill after the run has started (run-start
    auto-activation requires a unique gesture/match on the original user
    message).

    The tool builds the exact same :class:`SkillExecutionStrategy` as the
    preparer's designated/auto activation paths and returns it through the
    standard ``runtime_control`` channel, which the loop already knows how to
    consume:

    * ``inline`` skills -> ``context_modifier`` activates the invocation
      state, unlocks skill-gated tools and injects the SKILL.md instructions;
    * ``fork``/``subagent`` skills -> ``skill_execution_strategy`` is
      dispatched through the subagent runtime.
    """

    name = "activate_skill"
    description = (
        "用 skill_search 结果中的完整技能引用激活技能；基础技能为裸名，"
        "专家技能为 owner:name。激活会加载该技能的分步指令，并解锁其专用工具。"
        "确定合适技能后立即调用，然后遵循返回的指令；不要猜测或改写技能引用。"
    )
    tool_class = "read"
    parameters = {
        "type": "object",
        "properties": {
            "skill_name": {
                "type": "string",
                "description": (
                    "skill_search 展示的完整引用：基础技能为裸名，专家技能为 owner:name。"
                ),
            },
            "task_context": {
                "type": "string",
                "description": ("可选的简短说明，用于描述激活该技能所服务的当前任务。"),
            },
        },
        "required": ["skill_name"],
        "additionalProperties": False,
    }
    side_effect = False
    effect_class = "pure_read"

    def __init__(self, *, skill_runtime: SkillRuntime) -> None:
        self._skill_runtime = skill_runtime

    async def execute(self, args: dict[str, Any], context: ToolContext) -> ToolResult:
        call_id = args.get("_call_id", "")
        raw_name = args.get("skill_name", "")
        if not isinstance(raw_name, str) or not raw_name.strip():
            return error_result(call_id, "缺少 'skill_name' 参数")
        skill_name = normalize_skill_ref(raw_name.strip())
        if not skill_name:
            return error_result(call_id, "缺少有效的 'skill_name' 参数")
        raw_task = args.get("task_context", "")
        task_context = raw_task.strip() if isinstance(raw_task, str) else ""
        view = context.skill_view()
        manifest, error_code = resolve_designated_in_scope(view, skill_name)
        if manifest is None:
            return _activation_failure_result(
                call_id=call_id,
                requested=raw_name.strip(),
                error_code=error_code,
                view=view,
                context=context,
                active_state=_coerce_active_skill_state(context),
            )
        resolved_entry = entry_for_manifest(context.capability_catalog, manifest)
        # 合格 ID 只用于唯一定位；后续幂等判断与 invocation 必须使用 manifest
        # 的裸技能名，不能把 owner:name 当成另一个技能。
        skill_name = manifest.name

        identity = SkillIdentity.from_entry(resolved_entry)
        active_state = _coerce_active_skill_state(context)
        active_identities = set(active_state.identities) if active_state is not None else set()
        # 仅用于“重复激活”判定；不再向父工作流累积实际调用序列。
        if identity in active_identities:
            return text_result(
                call_id,
                f"技能“{skill_name}”已处于激活状态，其指令已注入——"
                "请直接遵循这些指令，不要重复激活。"
                "请执行规定的步骤（读取引用的文件、用绝对路径运行命令），"
                "并在交付物产出后调用 present_files。",
            )

        invocation = SkillInvocation(
            skill_name=skill_name,
            task_context=task_context,
            source="model",
        )

        try:
            build_kwargs: dict[str, Any] = {
                "workspace_path": context.workspace_path,
                "resolved_entry": resolved_entry,
                "skill_view": view,
            }
            plan = self._skill_runtime.build_skill_execution(invocation, **build_kwargs)
        except LookupError as exc:
            return error_result(call_id, str(exc))
        except Exception:
            logger.warning(
                "activate_skill failed: skill=%s session=%s",
                skill_name,
                context.session_id,
                exc_info=True,
            )
            return error_result(
                call_id,
                f"技能“{skill_name}”因内部错误无法激活。"
                "请用 skill_search 确认精确名称，或改用通用工具完成任务。",
            )

        skill_invocation = ToolSkillInvocation(
            skill_name=plan.skill_name,
            task_context=task_context or plan.summary,
            source="model",
            args={"activated_via": "activate_skill"},
            identity=identity,
        )
        from prismclaw.engine.execution.skills.scope_activation import (
            active_manifests,
            resolved_skill_qid,
            review_activation_error_code,
            review_contract_for_manifests,
        )
        from prismclaw.engine.toolkit.document_review.profile import (
            ReviewBindingError,
            ReviewProfileError,
        )

        manifest = resolved_entry.manifest
        existing = context.task_spec.review_contract if context.task_spec is not None else None
        current_active_manifests = active_manifests(view, active_state)
        incoming_qid = resolved_skill_qid(resolved_entry)
        try:
            review_contract = review_contract_for_manifests(
                [
                    *current_active_manifests,
                    (incoming_qid, manifest),
                ],
                existing=existing,
                incoming_qids=frozenset({incoming_qid}),
            )
        except (ReviewProfileError, ReviewBindingError) as exc:
            error_code = review_activation_error_code(exc)
            return error_result(
                call_id,
                f"技能“{skill_name}”的审阅绑定无效，未激活：{error_code}",
                metadata={"error_code": error_code},
            )

        if plan.execution_mode == "inline":
            runtime_control = RuntimeControlArtifact(
                skill_name=plan.skill_name,
                skill_summary=plan.summary,
                skill_invocation=skill_invocation,
                context_modifier=ToolContextModifier(
                    active_skill_name=plan.skill_name,
                    allowed_tools_override=list(plan.allowed_tools)
                    if plan.allowed_tools is not None
                    else None,
                    append_messages=[dict(m) for m in plan.append_messages],
                ),
                review_contract=review_contract,
            )
            message = (
                f"技能“{plan.skill_name}”已激活。\n\n"
                "请严格遵循已注入上下文的技能指令，使用其规定的工具，"
                "并在交付物完成后用 present_files 工具展示。"
            )
        else:
            runtime_control = RuntimeControlArtifact(
                skill_name=plan.skill_name,
                skill_summary=plan.summary,
                skill_invocation=skill_invocation,
                skill_execution_strategy=ToolSkillExecutionStrategy(
                    skill_name=plan.skill_name,
                    execution_mode=plan.execution_mode,
                    allowed_tools=list(plan.allowed_tools)
                    if plan.allowed_tools is not None
                    else None,
                    subagent_manifest=plan.subagent_manifest,
                    append_messages=[dict(m) for m in plan.append_messages],
                ),
                review_contract=review_contract,
            )
            message = f"技能“{plan.skill_name}”正以“{plan.execution_mode}”执行模式分发。"

        return text_result(call_id, message, runtime_control=runtime_control)


def _activation_failure_result(
    *,
    call_id: str,
    requested: str,
    error_code: str,
    view: SkillView,
    context: ToolContext,
    active_state: SkillInvocationState | None,
) -> ToolResult:
    """激活失败的用户可见出口：包名指称转推荐卡，其余保持纯错误。

    模型拿专家包名（或其中文名）当技能名激活时，意图是"该上专家了"——引擎把
    这个意图送到正确出口：候选经 metadata 交表现层推推荐卡片（用户点选切换），
    错误文本同时告知模型已推送、请按当前方式继续作答。子代理不推卡（卡片是
    根代理交互面），保持纯错误。匹配是精确指称判定，不做关键词路由。
    """
    from prismclaw.engine.toolkit.registry.discovery import matching_expert_package_candidates

    package_candidates = (
        matching_expert_package_candidates(requested, context.capability_catalog)
        if not context.subagent_depth
        else []
    )
    message = _activation_failure_message(
        requested,
        error_code,
        view=view,
        active_state=active_state,
    )
    if package_candidates:
        name = package_candidates[0]["name"]
        message = (
            f"“{requested}”是专家包，不是技能名；不激活任何技能。\n"
            f"已把专家包「{name}」作为推荐候选推送给用户选择（卡片）——"
            "用户点选后会话将切换专家并由其接管；在此之前请按当前方式继续作答，"
            "不要重复尝试激活该包。\n" + message
        )
        return error_result(
            call_id,
            message,
            metadata={"expert_recommendation": {"recommended": package_candidates}},
        )
    return error_result(call_id, message)


def _activation_failure_message(
    requested: str,
    error_code: str,
    *,
    view: SkillView,
    active_state: SkillInvocationState | None,
) -> str:
    """把“包名/歧义/越权”翻译成模型可执行的下一步，不改变授权判定。"""
    lines = [error_code]
    owner = requested.split(":", 1)[0] if ":" in requested else requested
    names = view.surface.by_owner.get(owner, ())
    if names:
        lines.extend(
            [
                f"{owner} 是专家包，不是技能名；不会替你猜测默认工作流。",
                "该专家当前可见的技能（跨包同名时用完整限定名）：",
                *[f"- {owner}:{name}" for name in names],
            ]
        )
    elif ":" in requested and requested.split(":", 1)[1] in view.surface.by_name:
        bare = requested.split(":", 1)[1]
        lines.append(
            f"当前作用域没有 {requested}；可见的同名技能为 `{bare}`，"
            "但只有它确实属于当前专家时才能使用。"
        )
    if active_state is not None:
        owners = sorted(
            identity.expert_name for identity in active_state.identities if identity.expert_name
        )
        lines.append(
            f"当前已激活技能：{active_state.skill_name}"
            + (f"（专家 {', '.join(owners)}）" if owners else "")
            + "。若它已包含所需工作流，直接遵循已注入指令，不要重复激活。"
        )
    return "\n".join(lines)


def _coerce_active_skill_state(
    context: ToolContext,
) -> SkillInvocationState | None:
    """Return the currently ACTIVE skill invocation state, if any.

    Only a standard, ``is_active`` skill invocation counts; a command
    dispatch (``invocation_context="command"``) does not lock activation.
    """
    state = coerce_active_invocation(context.invoked_skill_state)
    if state is None:
        return None
    if state.is_active and state.invocation_context == "skill":
        return state
    return None
