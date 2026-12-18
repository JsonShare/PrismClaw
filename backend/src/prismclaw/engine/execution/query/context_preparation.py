from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from prismclaw.engine.execution.loop.deps import AgentRunnerDeps
    from prismclaw.engine.execution.loop.runner import RunRequest
    from prismclaw.schema.agent.context import BootstrapContextProvider
    from prismclaw.schema.agent.session import SessionHeader
    from prismclaw.schema.session import SessionTree

from prismclaw.engine.compression.zone_budget import UNKNOWN_WINDOW_TOKENS
from prismclaw.engine.compression.zone_budget import complete as zone_complete
from prismclaw.engine.compression.zone_budget import resolve as zone_resolve
from prismclaw.engine.execution.capabilities.catalog import RuntimeCatalog
from prismclaw.engine.execution.capabilities.view import SkillView, derive_skill_view

# --- extracted sub-modules ---
from prismclaw.engine.execution.query._catalog_builder import (
    _build_available_skills_catalog,
    _build_available_subagents_catalog,
    _build_expert_discovery,
    _expert_positioning_digest,
    _skill_view_fingerprint,
    _tool_prompt_summaries,
)
from prismclaw.engine.execution.query._static_context_types import (
    StaticContextResult,
    StaticTurnShellSnapshot,
    _digest16,
    _load_prior_replacement_state,
    _resolve_static_shell_cache,
    _shell_cache_key,
    _skill_catalog_fingerprint,
    _subagent_catalog_fingerprint,
)
from prismclaw.engine.execution.query._turn_helpers import _require_capability_catalog
from prismclaw.engine.execution.request.model_fallback import (
    get_model_spec,
    resolve_model_max_output,
)
from prismclaw.engine.execution.request.system_prompt import (
    PromptInputs,
    build_frozen_prefix,
    build_frozen_prompt_sections,
    build_identity_text,
    build_preferences_text,
)
from prismclaw.engine.experts import prompt_slot
from prismclaw.engine.experts.codes import ExpertErrorCode
from prismclaw.engine.experts.loading.content_pipeline import (
    apply_content_pipeline,
    effective_remap_rules,
)
from prismclaw.engine.experts.loading.data_dir import get_expert_data_dir
from prismclaw.engine.experts.prompt_slot import ExpertPromptSlotCollector
from prismclaw.engine.experts.scope import Scope, prompt_mode_from_session
from prismclaw.engine.foundation.telemetry.hotpath import HotPathTelemetry
from prismclaw.engine.subagent.definition.parser import parse_agent_md
from prismclaw.schema.services.skills import SkillInvocationState
from prismclaw.schema.session.types import now_iso
from prismclaw.schema.shared.utils import estimate_tokens, truncate_by_tokens

logger = logging.getLogger(__name__)
_HOTPATH = HotPathTelemetry()

# 专家人格的降级占位文案：上下文预算余量不足（<200t，容不下任何有效角色内容）
# 清零人格时置为本串，而非置空——清零后会话仍持专家受限工具面，无任何说明
# 即半残态。占位随 <expert_persona> 正常渲染成段、计入壳长（两遍实测重算覆盖）。
_EXPERT_PERSONA_DEGRADED = "专家人格因上下文预算不足已省略；本会话按通用规则运行。"

# 人格分层截断的先撤层：示例/背景类段落（P1-A 分层摘要）。
_PERSONA_DROP_KEYWORDS = (
    "示例",
    "例子",
    "样例",
    "案例",
    "实例",
    "背景",
    "历史",
    "附录",
    "常见问题",
    "FAQ",
    "Example",
    "example",
    "Examples",
    "examples",
    "Instance",
    "instance",
    "Background",
    "background",
    "Appendix",
)


def _persona_block_is_droppable(block: str) -> bool:
    """块是否属于先撤层：首行命名示例/背景的段落才整块撤。

    命中须「标题锚定」（``#`` 标题行含关键词）或「整行标签」（首行本身就是
    关键词，可带冒号）——首行中部含关键词（「交付规则：示例见下文」）不算，
    否则交付/工具规则会被整块误撤（复验 ④-1）。
    """
    first = block.split("\n", 1)[0]
    if not any(keyword in first for keyword in _PERSONA_DROP_KEYWORDS):
        return False
    if re.match(r"^#{1,6}\s", first):
        return True
    return first.strip().rstrip(":：").strip() in _PERSONA_DROP_KEYWORDS


def _truncate_persona_layered(text: str, token_budget: int) -> str:
    """人格分层摘要式截断：先裁 examples/背景块，保角色头与交付/工具规则。

    按空行分块，首行命名示例/背景的块（``_persona_block_is_droppable``）
    整体先撤；裁后仍超预算（或无块可裁，如纯均匀文本）时退化为
    ``truncate_by_tokens`` 保头砍尾兜底。交付/工具规则所在的中段块默认保留，
    不像保头砍尾那样陪葬。
    """
    if estimate_tokens(text) <= token_budget:
        return text
    blocks = re.split(r"\n{2,}", text)
    kept = [block for block in blocks if not _persona_block_is_droppable(block)]
    candidate = "\n\n".join(kept)
    if not candidate.strip():
        candidate = text
    if estimate_tokens(candidate) <= token_budget:
        return candidate
    return truncate_by_tokens(candidate, token_budget)

# bootstrap 上次成功文本（参照 system_prompt._PROFILE_CACHE 的「成功结果记忆」
# 模式）：provider 瞬时故障时复用它参与 digest 与壳构建，否则一次抖动会把
# 缓存命中打成未命中（digest 退 ""）并重建出无 bootstrap 的壳；只有从未
# 成功加载过才退空文本。键为 session_id（bootstrap 是会话级项目约定）。
_BOOTSTRAP_LAST_SUCCESS: dict[str, str] = {}


async def build_static_context_for_runner(
    *,
    request: RunRequest,
    deps: AgentRunnerDeps,
    tree: SessionTree,
    tool_workspace_path: str | None,
    effective_model: str,
    skill_invocation: SkillInvocationState | None = None,
    discovered_tools: set[str] | None = None,
    subagent_depth: int = 0,
    visible_tool_names: set[str],
    session_scope: Scope | None,
) -> StaticContextResult:
    builder = StaticContextBuilder()
    return await builder.build(
        request=request,
        deps=deps,
        tree=tree,
        tool_workspace_path=tool_workspace_path,
        effective_model=effective_model,
        skill_invocation=skill_invocation,
        discovered_tools=discovered_tools,
        subagent_depth=subagent_depth,
        visible_tool_names=visible_tool_names,
        session_scope=session_scope,
    )


class StaticContextBuilder:
    async def build(
        self,
        *,
        request: RunRequest,
        deps: AgentRunnerDeps,
        tree: SessionTree,
        tool_workspace_path: str | None,
        effective_model: str,
        visible_tool_names: set[str],
        session_scope: Scope | None,
        skill_invocation: SkillInvocationState | None = None,
        discovered_tools: set[str] | None = None,
        subagent_depth: int = 0,
    ) -> StaticContextResult:
        started_at = time.monotonic()
        result = "built"
        try:
            capability_catalog = _require_capability_catalog(deps)
            skill_view = derive_skill_view(
                session_scope or Scope(kind="none"),
                capability_catalog.list_skill_entries(),
            )
            shell_cache = _resolve_static_shell_cache(deps)
            session = getattr(tree, "header", None)
            expert_persona = ""
            expert_id = ""
            if session is not None:

                async def resolve_expert_prompt(**_kwargs: object) -> str | None:
                    return await self._read_expert_agent_markdown(session_scope)

                expert_persona = await ExpertPromptSlotCollector(resolve_expert_prompt).collect(
                    session
                )
                expert_id = session.expert_id or ""
            expert_persona_digest = (
                hashlib.sha256(expert_persona.encode("utf-8")).hexdigest() if expert_persona else ""
            )
            # 壳内容源摘要进键（PR-2）：identity/preferences 构成 role 段，
            # bootstrap 构成 bootstrap 段——文件改动必须换键重建壳，否则缓存
            # 命中会冻结旧身份/旧偏好/旧项目约定。摘要在键构造点由结果文本
            # 现算（sha256[:16]），bootstrap 因摘要需要在此前置加载（原先只在
            # 建壳时加载）。
            identity_text = build_identity_text()
            preferences_text = build_preferences_text()
            bootstrap_text = await self._load_bootstrap_text(
                bootstrap_provider=deps.context_bootstrap_provider,
                session_id=request.session_id,
            )
            if bootstrap_text:
                logger.info("bootstrap_chars=%d", len(bootstrap_text))
            cache_key = _shell_cache_key(
                request=request,
                tool_workspace_path=tool_workspace_path,
                effective_model=effective_model,
                deps=deps,
                skill_invocation=skill_invocation,
                discovered_tools=discovered_tools,
                subagent_depth=subagent_depth,
                visible_tool_names=visible_tool_names,
                skill_catalog_fingerprint=_skill_catalog_fingerprint(capability_catalog),
                subagent_catalog_fingerprint=_subagent_catalog_fingerprint(capability_catalog),
                expert_id=expert_id,
                expert_persona_digest=expert_persona_digest,
                skill_view_fingerprint=_skill_view_fingerprint(skill_view),
                identity_digest=_digest16(identity_text),
                preferences_digest=_digest16(preferences_text),
                bootstrap_digest=_digest16(bootstrap_text),
                expert_positioning_digest=_expert_positioning_digest(capability_catalog),
            )
            shell_snapshot = shell_cache.get(cache_key)
            if shell_snapshot is None:
                shell_snapshot = await self._build_shell_snapshot(
                    request=request,
                    deps=deps,
                    capability_catalog=capability_catalog,
                    skill_view=skill_view,
                    tool_workspace_path=tool_workspace_path,
                    effective_model=effective_model,
                    subagent_depth=subagent_depth,
                    visible_tool_names=visible_tool_names,
                    expert_persona=expert_persona,
                    session=session,
                    identity_text=identity_text,
                    preferences_text=preferences_text,
                    bootstrap_text=bootstrap_text,
                )
                shell_cache.put(cache_key, shell_snapshot)
            else:
                # key 含 expert_persona_digest，命中即人格一致，直接复用。
                result = "reused"
            task_spec = getattr(request, "task_spec", None)
            tool_summaries = list(shell_snapshot.tool_summaries)
            # 冻结前缀只索引项目技能名、专家包目录与核心子代理；专家包内的
            # 技能/子代理目录按需披露（专家目录为内联 `<experts>`）。
            available_skills = shell_snapshot.available_skills
            prompt_inputs = PromptInputs(
                session_id=request.session_id,
                workspace_id=request.workspace_id,
                agent_id=request.agent_id,
                identity=identity_text,
                preferences=preferences_text,
                expert_persona=shell_snapshot.expert_persona,
                tools=tool_summaries,
                project_skill_names=available_skills,
                marketplace_summaries=shell_snapshot.marketplace_summaries,
                available_subagents=shell_snapshot.available_subagents,
                workspace_path=shell_snapshot.workspace_path,
                task_spec=task_spec,
                active_skill_name=skill_invocation.skill_name if skill_invocation else None,
                allowed_tools_override=tuple(skill_invocation.allowed_tools_override or [])
                if skill_invocation
                else (),
                invocation_context=(
                    skill_invocation.invocation_context if skill_invocation is not None else "skill"
                ),
                runtime_strategy_notes=(),
                # 注入当前时间（本地化格式 + UTC 精确时间），让模型在每一轮
                # 都能获取准确的实时日期，而不依赖训练数据中的知识截止日期。
                now_iso=now_iso(),
            )
            logger.info(
                "prompt_shell result=%s sections=%d chars=%d skills=%d packages=%d "
                "subagents=%d skill_name_chars=%d",
                result,
                len(shell_snapshot.frozen_result.blocks),
                len(shell_snapshot.frozen_result.text),
                len(shell_snapshot.available_skills),
                len(shell_snapshot.marketplace_summaries),
                len(shell_snapshot.available_subagents),
                sum(len(name) for name in shell_snapshot.available_skills),
            )
            return StaticContextResult(
                prompt_inputs=prompt_inputs,
                prior_replacement_state=_load_prior_replacement_state(tree),
                shell_snapshot=shell_snapshot,
            )
        finally:
            _HOTPATH.observe(
                "static_shell.build_ms",
                (time.monotonic() - started_at) * 1000.0,
                labels={
                    "subagent": subagent_depth > 0,
                    "result": result,
                },
            )

    async def _build_shell_snapshot(
        self,
        *,
        request: RunRequest,
        deps: AgentRunnerDeps,
        capability_catalog: RuntimeCatalog,
        skill_view: SkillView,
        tool_workspace_path: str | None,
        effective_model: str,
        subagent_depth: int,
        visible_tool_names: set[str],
        identity_text: str,
        preferences_text: str,
        expert_persona: str = "",
        session: SessionHeader | None = None,
        bootstrap_text: str | None = None,
    ) -> StaticTurnShellSnapshot:
        tool_summaries = tuple(
            _tool_prompt_summaries(
                capability_catalog=capability_catalog,
                visible_names=visible_tool_names,
                subagent_depth=subagent_depth,
            )
        )
        workspace_path = str(tool_workspace_path) if tool_workspace_path else None
        # 冻结前缀只放项目技能名、专家包目录与核心子代理；专家包内能力由
        # 目录按需披露。排序确定性保证跨轮字节稳定。
        # 静态壳是 (workspace 事实, model) 的纯函数：能力索引恒定构建，
        # 不随复杂度裁剪。
        available_skills, marketplace_summaries = _build_available_skills_catalog(
            capability_catalog=capability_catalog,
            view=skill_view,
            workspace_path=workspace_path,
            tool_summaries=tool_summaries,
        )
        available_subagents = _build_available_subagents_catalog(
            capability_catalog=capability_catalog,
            tool_summaries=tool_summaries,
        )
        # bootstrap 是项目约定（AGENTS.md 等），恒定加载随壳缓存命中：首轮付费，
        # 后续由前缀缓存覆盖。不做字符上限——超预算时它在段序最末，壳段裁剪
        # 从尾部整段丢弃，先撤的就是它（_apply_static_shell_budget，不落盘、
        # 不挖洞，保字节前缀）。
        # 加载已上移到 build()（bootstrap_digest 进缓存键），此处只消费文本。
        # 窗口与工具 schema 成本先于人格预算解析：预算几何只依赖模型能力与
        # tools_wire（zone_budget 唯一实现），与 persona 无关，zone_resolve 必须
        # 先于两遍实测完成。
        # 从历史预算里扣掉实测的工具 schema 线上成本（指纹缓存在 registry 上）。
        # 全量 registry 的测量值对经过治理过滤的请求子集是上界，预算方向上安全
        # 偏保守。
        tools_wire_tokens = 0
        tools_registry = getattr(deps, "tools", None)
        if tools_registry is not None:
            try:
                tools_wire_tokens = int(tools_registry.wire_tokens_estimate())
            except Exception:
                logger.exception("tools wire token estimate failed; budget ignores tool schemas")
        # 窗口来自预备期 effective_model 的毛 context_window，几何唯一实现在
        # zone_budget；模型未登记时按 UNKNOWN_WINDOW_TOKENS 保守兜底，不能崩、
        # 也不能退一个大窗口。
        try:
            _model_window = get_model_spec(effective_model).context_window
            _model_max_output = resolve_model_max_output(effective_model) or 0
        except Exception:
            _model_window = UNKNOWN_WINDOW_TOKENS
            _model_max_output = 0
        resolved = zone_resolve(
            window=_model_window,
            max_output=_model_max_output,
            tools_wire=tools_wire_tokens,
        )

        def _measure_shell(
            persona: str,
            *,
            identity_text: str,
            preferences_text: str,
            bootstrap_text: str | None,
        ) -> tuple[PromptInputs, int, int]:
            """重新构造 inputs + sections，返回 (inputs, 实测壳长, 不可剔核成本)。

            identity/preferences/bootstrap 由 build() 已算好的同一份文本入参
            传入（与缓存键 digest 的来源逐字节同一），不再重读文件——消除
            壳内容与 digest 键分叉的窗口。核成本 = Σ truncatable=False 段
            （含 persona 包裹开销）：人格预算只与必留段竞争（P1-A）。
            """
            inputs = PromptInputs(
                session_id=request.session_id,
                workspace_id=request.workspace_id,
                agent_id=request.agent_id,
                identity=identity_text,
                preferences=preferences_text,
                expert_persona=persona,
                tools=tool_summaries,
                project_skill_names=available_skills,
                expert_discovery=_build_expert_discovery(
                    mode=prompt_mode_from_session(
                        session.expert_id if session is not None else None,
                        subagent_depth=subagent_depth,
                    ),
                    experts_present=bool(marketplace_summaries),
                ),
                marketplace_summaries=marketplace_summaries,
                available_subagents=available_subagents,
                workspace_path=workspace_path,
            )
            sections = build_frozen_prompt_sections(inputs, bootstrap=bootstrap_text)
            shell = sum(estimate_tokens(section.text) for section in sections)
            core_cost = sum(
                estimate_tokens(section.text) for section in sections if not section.truncatable
            )
            return inputs, shell, core_cost

        # 两遍实测：第一遍 persona 全量填入求实测核长。仅当不可剔核（含
        # persona）超 s_budget 才对 persona 降级（≥200t 分层截断、否则清零并
        # 置降级占位）；可剔尾部（workspace_env/reference_sources/catalogs/
        # bootstrap）不与人格竞争，交给 _apply_static_shell_budget 从尾部整段
        # 丢（撤除序 bootstrap→catalogs→reference_sources→env，persona 核心
        # 尽量不撤，I4）。第二遍重算收口。
        frozen_prompt_inputs, shell_total, core_cost = _measure_shell(
            expert_persona,
            identity_text=identity_text,
            preferences_text=preferences_text,
            bootstrap_text=bootstrap_text,
        )
        if core_cost > resolved.s_budget and expert_persona:
            persona_tokens = estimate_tokens(expert_persona)
            # persona 预算 = s_budget − 不可剔核中人格本体之外的成本（含
            # 包裹开销），不再把可剔尾部算进人格占用。余量不足 200t 时留不下
            # 任何有效角色内容，清零并置为降级占位（保留 <expert_persona> 段，
            # 向模型声明人格已省略，避免只剩专家受限工具面的半残态）。
            available = resolved.s_budget - (core_cost - persona_tokens)
            if available < 200:
                expert_persona = _EXPERT_PERSONA_DEGRADED
                action = "cleared"
            else:
                expert_persona = _truncate_persona_layered(expert_persona, available)
                action = "truncated"
            kept_tokens = estimate_tokens(expert_persona)
            session_id = session.id if session is not None else ""
            expert_id = (session.expert_id or "") if session is not None else ""
            # estimated_tokens=人格原长（降级前）；threshold=剩余可用空间。
            prompt_slot.emit_event(
                ExpertErrorCode.EXPERT_PROMPT_TRUNCATED,
                session_id=session_id,
                expert_id=expert_id,
                detail=(
                    f"{action}: expert persona {persona_tokens}t -> {kept_tokens}t "
                    f"(available={available} s_budget={resolved.s_budget})"
                ),
                estimated_tokens=persona_tokens,
                context_window=resolved.window,
                threshold=float(available),
            )
            logger.warning(
                "%s: expert_id=%s persona %s %dt -> %dt (available=%d s_budget=%d window=%d)",
                ExpertErrorCode.EXPERT_PROMPT_TRUNCATED,
                expert_id,
                action,
                persona_tokens,
                kept_tokens,
                available,
                resolved.s_budget,
                resolved.window,
            )
            frozen_prompt_inputs, shell_total, core_cost = _measure_shell(
                expert_persona,
                identity_text=identity_text,
                preferences_text=preferences_text,
                bootstrap_text=bootstrap_text,
            )
        # 冻结区上限来自档位比例。
        system_zone_budget = resolved.s_budget
        frozen_result = build_frozen_prefix(
            frozen_prompt_inputs,
            budget=system_zone_budget,
            bootstrap=bootstrap_text,
            ports=getattr(deps, "ports", None),
        )
        # fixed_prompt_tokens = 尾裁后的实测壳长（真值，含 persona），历史预算
        # 与快照对账均用该值。zone_complete 不做 s_budget 封顶——min() 封顶会
        # 在核超 s_budget 时虚高 h（账面失真）；核超限走
        # still_over_budget_non_truncatable 决策如实记录，不静默。图片 token
        # 无法在本轮 messages 之前计数，差异由后续运行时钳制吸收。
        fixed_prompt_tokens = sum(block.estimated_tokens for block in frozen_result.blocks)
        resolved = zone_complete(resolved, shell=fixed_prompt_tokens)
        return StaticTurnShellSnapshot(
            workspace_id=request.workspace_id,
            workspace_path=workspace_path,
            model=effective_model,
            tool_summaries=tool_summaries,
            available_skills=available_skills,
            marketplace_summaries=marketplace_summaries,
            available_subagents=available_subagents,
            frozen_result=frozen_result,
            resolved_budget=resolved,
            expert_persona=expert_persona,
            fixed_prompt_tokens=fixed_prompt_tokens,
        )

    @staticmethod
    async def _read_expert_agent_markdown(scope: Scope | None) -> str | None:
        """只读作用域里已解析的人格源，不再自建 scope（每 run 只构建一次）。"""
        if scope is None:
            return None
        if scope.kind == "rejected":
            # 只有「未部署」把原因透出给调用方；禁用等状态由 run 入口早退处理。
            assert scope.reject is not None
            if scope.reject.code is ExpertErrorCode.EXPERT_UNAVAILABLE:
                raise ValueError(scope.reject.reason or "selected expert is unavailable")
            return None
        if scope.kind != "expert":
            return None
        if scope.persona_source is None:
            raise ValueError("selected expert has no persona source")
        agent = await asyncio.to_thread(parse_agent_md, scope.persona_source)
        expert = scope.expert
        if expert is not None and expert.root_path is not None:
            data_dir = get_expert_data_dir(None, expert.name)
            processed = apply_content_pipeline(
                agent.system_prompt,
                install_path=expert.root_path,
                expert_data_dir=data_dir,
                skill_dir=None,
                remap_rules=effective_remap_rules(),
                ensure_expert_data_dir=lambda: data_dir.mkdir(parents=True, exist_ok=True),
            )
            if processed is not None:
                return processed
        return agent.system_prompt

    @staticmethod
    async def _load_bootstrap_text(
        *,
        bootstrap_provider: BootstrapContextProvider,
        session_id: str,
    ) -> str:
        try:
            text = await bootstrap_provider.get_bootstrap(session_id)
        except Exception:
            logger.warning("get_bootstrap failed", exc_info=True)
            last = _BOOTSTRAP_LAST_SUCCESS.get(session_id)
            if last is not None:
                logger.warning(
                    "get_bootstrap 瞬时故障，复用上次成功文本（%d chars）", len(last)
                )
                return last
            # 从未成功过才退空文本。
            return ""
        _BOOTSTRAP_LAST_SUCCESS[session_id] = text or ""
        return text or ""
