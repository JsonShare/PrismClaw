from __future__ import annotations

import hashlib
import logging
from collections.abc import Sequence

from prismclaw.engine.execution.capabilities.catalog import RuntimeCatalog
from prismclaw.engine.execution.capabilities.view import SkillView
from prismclaw.engine.execution.query._static_context_types import _digest16
from prismclaw.engine.execution.request._prompt_types import (
    AvailableSubagentEntry,
    MarketplaceSummary,
)
from prismclaw.engine.execution.request.system_prompt import (
    _subagent_compact_description,
)
from prismclaw.engine.experts.scope import PromptMode
from prismclaw.engine.toolkit.registry.discovery import expert_package_positioning

logger = logging.getLogger(__name__)


def _skill_view_fingerprint(view: SkillView) -> str:
    owners = tuple(sorted((owner or "", names) for owner, names in view.surface.by_owner.items()))
    return hashlib.sha256(repr(owners).encode("utf-8")).hexdigest()[:16]


def _expert_positioning_digest(catalog: RuntimeCatalog | None) -> str:
    """包定位（displayName.zh / profession.zh）摘要：壳缓存键的换键分量。

    `<experts>` 目录行文案取自各包 plugin.json，只哈希包名的目录指纹盖不住
    文案改动——包升级/改定位后壳缓存命中会冻结旧目录行。这里把
    ``expert_package_positioning`` 返回的 ``(package, display_zh, profession_zh)``
    元组整体 ``_digest16``，随 ``ShellCacheKey`` 换键（P2-C②）。
    """
    if catalog is None:
        return ""
    try:
        positioning = expert_package_positioning(catalog)
    except Exception:
        logger.warning("expert_positioning_digest.failed", exc_info=True)
        return ""
    if not positioning:
        return ""
    return _digest16(repr(tuple(positioning)))


def _tool_prompt_summaries(
    *,
    capability_catalog: RuntimeCatalog,
    visible_names: set[str],
    subagent_depth: int = 0,
) -> list[tuple[str, str]]:
    """``<tools>`` 段的工具摘要，数据源是本轮可见集。

    ``visible_names`` 取自 ``TurnPlan.toolset``，与实发 ``tools_for_llm``
    同源，因此提示词不可能宣传模型调不到的工具（SDD D14）。
    """
    return [
        (entry.llm_name, entry.description)
        for entry in capability_catalog.list_visible_tool_entries(
            visible_names=visible_names,
            subagent_depth=subagent_depth,
        )
    ]


# 专家发现入口的常驻文本（PR-3 单一常量：判据 + 动作规则 + 违反方式 + 处置）。
#
# 内容即 `system_prompt_重构后预期输出.md` §3.1 的目标全文（逐字采用）：
# 目录唯一真源是内联 `<experts>`，动作 = 从 `<experts>` 挑 ≤3 → `recommend_experts`
# （package 逐字取自 `<experts>`）或 `sub_agent` 临时委派；不再有目录查询工具。
#
# 判据的写法是「任务形态」而非「后果 / 规范 / 核验」：后者要求模型评估自身产出
# 的严重性，而模型系统性低估——13 页 NDA 审查三条判据全中却 0 次检索就是证据；
# 「这是不是一次深入调研、要不要一个专职角色」是任务表面的形态特征，一眼可判。
# 只换判据不够：实测 30 个会话里正面的「该做什么」无法打断「读 → 答」既有轨迹，
# 否定式禁令（「不推荐就作答是错的」）才能，故必须显式命名违反方式。
# 判据首句与 RecommendExpertsTool.description 保持同措辞（工具 schema 是
# tool-call 决策时注意力最高的文本）；改判据措辞必须两处联动。
_EXPERT_DISCOVERY_BODY = (
    "当任务需要专业判断、深入调研、特定专业角色或多角色协同，且当前会话未选定专家时，"
    "从 `<experts>` 目录挑能承担该任务的专家包。"
    "判断依据是任务的表面形态，不是对产出重要性的评估。"
    "\n"
    "命中上述任一类形态时，先对照 `<experts>` 选好专家，再开始作答。\n"
    "不得以「我已经知道怎么做」「先把材料读完再说」为由跳过这一步："
    "凭通用知识直接交付专业判断，是本系统明确拒绝的做法。\n"
    "\n"
    "未命中（查一两个事实、改格式、调代码、按用户既有指令执行）时直接做，不推荐、不委派。\n"
    "\n"
    "查到之后，按你的意图选择：\n"
    "- 请用户选用专家：挑最多 3 个最匹配的专家包，"
    "调用 `recommend_experts` 提交（package 逐字取自 `<experts>`）；\n"
    "  系统会把候选以卡片呈现给用户点选切换，你不需要在回答里罗列候选名单，也不要复述每项描述；\n"
    "  如要交代，一句话说明建议方向即可（可选）。\n"
    "- 这一步子任务本身需要专家包来做："
    "调用 `sub_agent(agent_name=<专家包名>, task=…)` 临时委派该专家包执行——\n"
    "  它不改变当前会话的专家状态，也不代表用户已选用该专家；"
    "委派给谁与是否再推荐给用户，由你按任务自行判断。\n"
    "  临时委派适合让专家包做子任务分析、专业意见或草稿；"
    "最终交付提交（审阅/讨论稿）与给用户的呈现由你收口，\n"
    "  子代理不直接面向用户呈现——需要直接与用户交互时，优先请用户点选激活专家。\n"
    "一次响应最多调用一次 `recommend_experts`；同一候选只说一次；"
    "都不合适就静默继续，不要提「未找到专家」。\n"
    "未调用 `recommend_experts` 时不要在文字里推荐或列举专家：推荐候选只能经由卡片到达用户。"
    "专家路由只有「推荐卡片」与 `sub_agent` 委派两条路：不要用 `activate_skill` "
    "激活专家包——它的参数是技能名，专家包名不是技能名，专家技能要等用户点选专家后才可用。\n"
)


def _build_expert_discovery(*, mode: PromptMode, experts_present: bool) -> str:
    """专家发现入口的常驻文本：仅 ``mode == NONE`` 且 `<experts>` 目录非空输出。

    其余模式（expert-member / expert-lead / subagent）或空目录返回空串，段不输出
    ——0 专家即 0 噪声。mode 由 Scope/会话派生（``resolve_prompt_mode``），
    不再按工具名探测；委派条已并入单一常量（NONE 模式恒有 `sub_agent` 委派语义）。
    """
    if mode is not PromptMode.NONE or not experts_present:
        return ""
    return _EXPERT_DISCOVERY_BODY


def _build_available_skills_catalog(
    *,
    capability_catalog: RuntimeCatalog | None,
    view: SkillView,
    workspace_path: str | None,
    tool_summaries: Sequence[tuple[str, str]],
) -> tuple[tuple[str, ...], tuple[MarketplaceSummary, ...]]:
    """项目技能名 + 专家包目录（三层披露的第一层）。

    - 项目技能：逐个列名。用户主动安装、数量有界，全量保留；名称列表只在
      ``skill_search`` 在工具面时构建（检索/激活入口同在）。
    - 专家包目录：``<experts>`` 的唯一数据源，``(name, display_zh, profession_zh)``
      一行一包（Q6：displayName.zh + profession.zh 拼接）。枚举与
      ``recommend_experts`` 白名单同源（``expert_package_positioning``），
      不随技能视图收窄——目录是推荐/委派的全局事实，技能视图只管技能可见性。
    - 未加载技能与作用域外技能已在派生 ``view.surface`` 时排除，此处不再重复过滤。

    Returns ``(project_skill_names, marketplace_summaries)``。
    """
    if capability_catalog is None or not workspace_path:
        return (), ()
    tool_names = {name for name, _desc in tool_summaries}
    project_names = (
        tuple(sorted(view.surface.by_owner.get(None, ()))) if "skill_search" in tool_names else ()
    )
    try:
        positioning = expert_package_positioning(capability_catalog)
    except Exception:
        logger.warning("available_skills_catalog.expert_positioning_failed", exc_info=True)
        positioning = ()
    summaries = tuple(
        MarketplaceSummary(name=package, display_zh=display_zh, profession_zh=profession_zh)
        for package, display_zh, profession_zh in positioning
    )
    return project_names, summaries


def _build_available_subagents_catalog(
    *,
    capability_catalog: RuntimeCatalog | None,
    tool_summaries: Sequence[tuple[str, str]],
) -> tuple[AvailableSubagentEntry, ...]:
    """子代理目录（全量，不截断）。

    单一数据源：``RuntimeCatalog.list_agent_entries()``，与派发时
    校验使用同一注册表。专家包子代理保留在目录里供 ``<experts>`` 目录聚合
    与派发校验，但名称不进入固定 prompt。
    """
    if capability_catalog is None:
        return ()
    tool_names = {name for name, _desc in tool_summaries}
    if "sub_agent" not in tool_names:
        return ()
    try:
        catalog_entries = capability_catalog.list_agent_entries()
    except Exception:
        logger.warning("available_subagents_catalog.list_agents_failed", exc_info=True)
        return ()
    return tuple(
        AvailableSubagentEntry(
            name=entry.name,
            description=_subagent_compact_description(entry.description),
            expert_name=entry.expert_name,
        )
        for entry in sorted(catalog_entries, key=lambda e: e.name)
    )
