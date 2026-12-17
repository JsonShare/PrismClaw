from __future__ import annotations

import hashlib
import logging
from collections.abc import Sequence

from prismclaw.engine.execution.capabilities.catalog import RuntimeCatalog
from prismclaw.engine.execution.capabilities.view import SkillView
from prismclaw.engine.execution.request._prompt_types import (
    AvailableSubagentEntry,
    MarketplaceSummary,
)
from prismclaw.engine.execution.request.system_prompt import (
    _subagent_compact_description,
)

logger = logging.getLogger(__name__)


def _skill_view_fingerprint(view: SkillView) -> str:
    owners = tuple(sorted((owner or "", names) for owner, names in view.surface.by_owner.items()))
    return hashlib.sha256(repr(owners).encode("utf-8")).hexdigest()[:16]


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


def _subagent_catalog_state(catalog: RuntimeCatalog | None) -> int:
    if catalog is None:
        return 0
    return len(catalog.list_agent_entries())


# 专家发现的常驻提示。
#
# 两处分工（按用途切分；判据只存一处，动作规则只存一处）：
#   1. `_EXPERT_DISCOVERY_CRITERIA` —— 触发判据的唯一真源（四类任务形态 + 领域锚点）。
#      判据的写法从「后果 / 规范 / 核验」换成「任务形态」四类，原因是前者要求模型评估
#      自身产出的严重性，而模型系统性低估——13 页 NDA 审查三条判据全中却 0 次检索就是
#      证据；「这是不是一次深入调研、要不要一个专职角色」是任务表面的形态特征，一眼可判。
#   2. `_EXPERT_DISCOVERY_RULES` —— description 装不下的两件事：①「命中即先查」这个动作
#      及其违反方式；② 查到之后的处置。委派条是唯一占位符 `{delegation}`，由
#      `_build_expert_discovery` 按 `sub_agent` 是否在工具面决定填 / 不填（目录工具与
#      subagent 开关解耦，会出现「有 search_experts、无 sub_agent」的工具面）。
#
# 只换判据不够：实测 30 个会话里旧推荐技能激活 0 次，模型的第一个动作永远是读输入，
# 进入「读 → 答」轨迹后不再回头做能力匹配。WorkBuddy 的 plugin-recommendation.md
# 之所以有效，靠的是一句否定式禁令——它把「不检索就作答」直接命名为错误行为。
# 正面的「该做什么」无法打断既有轨迹，否定式的「你正在做的事是错的」才能。故本常量
# 补上违反方式，并把动作挂进「理解」阶段，避免与「能直接回答的直接回答」争优先级——
# 后者讲的是一次任务的边界，前者讲的是这次任务由谁来做，二者不在同一层。
_EXPERT_DISCOVERY_CRITERIA = (
    "当任务需要专业判断、深入调研、特定专业角色或多角色协同，且当前会话未选定专家时，"
    "先用 `search_experts` 查找能承担该任务的专家包或专家团队，"
    "再用 `recommend_experts` 把选中的候选推荐给用户点选。"
    "判断依据是任务的表面形态，不是对产出重要性的评估。这类任务包括但不限于："
    "投资与金融、法律与合规、医疗与诊断、财务与审计、市场与内容、数据分析、"
    "招聘与人事、教育、工程与架构。"
)

_EXPERT_DISCOVERY_DELEGATION = (
    "- 这一步子任务本身需要专家包来做："
    "调用 `sub_agent(agent_name=<专家包名>, task=…)` 临时委派该专家包执行——\n"
    "  它不改变当前会话的专家状态，也不代表用户已选用该专家；"
    "委派给谁与是否再推荐给用户，由你按任务自行判断。\n"
    "  临时委派适合让专家包做子任务分析、专业意见或草稿；"
    "最终交付提交（审阅/讨论稿）与给用户的呈现由你收口，\n"
    "  委派子代理不能直接向用户提问或提交交付物——"
    "需要这些时优先请用户点选激活专家。\n"
)

_EXPERT_DISCOVERY_RULES = (
    "命中上述任一类形态时，先调用 `search_experts` 比对专家包目录，再开始作答。\n"
    "这是「理解」阶段的一部分——先判断这件事该由谁来做，再判断怎么做；"
    "`search_experts` 本身只查不派发，不算扩大范围。\n"
    "不得以「我已经知道怎么做」「先把材料读完再说」为由跳过检索：凭通用知识直接交付专业判断，"
    "是本系统明确拒绝的做法。\n"
    "\n"
    "未命中（查一两个事实、改格式、调代码、按用户既有指令执行）时直接做，不检索。\n"
    "\n"
    "查到之后，按你的意图选择：\n"
    "- 请用户选用专家：挑最多 3 个最匹配的专家包，"
    "调用 `recommend_experts` 提交（package 逐字取自目录）；\n"
    "  系统会把候选以卡片呈现给用户点选切换，你不需要在回答里罗列候选名单，也不要复述每项描述；\n"
    "  如要交代，一句话说明建议方向即可（可选）。\n"
    "{delegation}"
    "一次响应最多调用一次 `recommend_experts`；同一候选只说一次；"
    "都不合适就静默继续，不要提「未找到专家」。\n"
    "未调用 `recommend_experts` 时不要在文字里推荐或列举专家：推荐候选只能经由卡片到达用户。"
)


def _build_expert_discovery(*, tool_summaries: Sequence[tuple[str, str]]) -> str:
    """专家发现入口的常驻文本：判据常量（唯一真源）+ 动作规则。

    流程 A 工具面无 `search_experts`，返回空串，段不输出；`sub_agent` 不在工具面
    （subagent 关闭或工具面被裁剪）时不渲染委派条，避免规则指向不存在的工具。
    """
    names = {name for name, _desc in tool_summaries}
    if "search_experts" not in names:
        return ""
    delegation = _EXPERT_DISCOVERY_DELEGATION if "sub_agent" in names else ""
    rules = _EXPERT_DISCOVERY_RULES.format(delegation=delegation)
    return f"{_EXPERT_DISCOVERY_CRITERIA}\n\n{rules}"


def _build_available_skills_catalog(
    *,
    capability_catalog: RuntimeCatalog | None,
    view: SkillView,
    workspace_path: str | None,
    tool_summaries: Sequence[tuple[str, str]],
) -> tuple[tuple[str, ...], tuple[MarketplaceSummary, ...]]:
    """项目技能名 + 专家包索引（三层披露的第一层）。

    - 项目技能：逐个列名。用户主动安装、数量有界，全量保留。
    - 专家包：只聚合包名 / 外层描述 / 技能计数；子专家包与具体技能不进入
      prompt，由 ``skill_search`` 检索、``activate_skill`` 按名激活。
    - 未加载技能与作用域外技能已在派生 ``view.surface`` 时排除，此处不再重复过滤。

    Returns ``(project_skill_names, marketplace_summaries)``。
    """
    if capability_catalog is None or not workspace_path:
        return (), ()
    tool_names = {name for name, _desc in tool_summaries}
    if "skill_search" not in tool_names:
        return (), ()
    try:
        entries = capability_catalog.list_skill_entries()
    except Exception:
        logger.warning("available_skills_catalog.list_skills_failed", exc_info=True)
        return (), ()

    project_names = view.surface.by_owner.get(None, ())
    summaries = tuple(
        MarketplaceSummary(
            name=owner,
            description=next(
                (
                    entry.expert_description
                    for entry in entries
                    if entry.expert_name == owner and entry.expert_description
                ),
                "",
            )
            or "",
            skill_count=len(names),
        )
        for owner, names in sorted(
            ((owner, names) for owner, names in view.surface.by_owner.items() if owner is not None),
            key=lambda item: item[0],
        )
    )
    return tuple(sorted(project_names)), summaries


def _build_available_subagents_catalog(
    *,
    capability_catalog: RuntimeCatalog | None,
    tool_summaries: Sequence[tuple[str, str]],
) -> tuple[AvailableSubagentEntry, ...]:
    """子代理目录（全量，不截断）。

    单一数据源：``RuntimeCatalog.list_agent_entries()``，与派发时
    校验使用同一注册表。专家包子代理保留在目录里供 ``search_experts`` 目录聚合
    与 ``<packages>`` 计数，但名称不进入固定 prompt。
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
            expert_description=entry.expert_description,
        )
        for entry in sorted(catalog_entries, key=lambda e: e.name)
    )
