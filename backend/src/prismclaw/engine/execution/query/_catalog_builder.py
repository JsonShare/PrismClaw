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
    owners = tuple(
        sorted((owner or "", names) for owner, names in view.surface.by_owner.items())
    )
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
# 三处分工（2026-12-14 三次修正，按用途而非按内容切分）：
#   1. 技能 description —— 触发判据的唯一来源。它同时被 <expert_discovery> 逐字嵌入，
#      所以改一处即两处生效，结构上不可能漂移。判据的写法见 SKILL.md frontmatter。
#   2. 本常量 —— description 装不下的两件事：①「命中即先查」这个动作及其违反方式；
#      ② 查到之后的处置。SKILL.md 正文的工作流与规则留在激活后，不进固定 prompt。
#   3. SKILL.md 正文 —— 激活后的操作流程，因此不再复述判据（复述就是第三个漂移源）。
#
# 判据从「后果 / 规范 / 核验」换成「任务形态」四类，原因是前者要求模型评估自身产出的
# 严重性，而模型系统性低估——13 页 NDA 审查三条判据全中却 0 次 `search_plugins` 就是证据；
# 「这是不是一次深入调研、要不要一个专职角色」是任务表面的形态特征，一眼可判。
#
# 但只换判据不够：实测 30 个会话里 `recommend-experts` 激活 0 次，模型的第一个动作
# 永远是读输入，进入「读 → 答」轨迹后不再回头做能力匹配。WorkBuddy 的
# plugin-recommendation.md 之所以有效，靠的是一句否定式禁令——
# 「search Experts **instead of answering from general knowledge**」——它把「不检索就作答」
# 直接命名为错误行为。正面的「该做什么」无法打断既有轨迹，否定式的「你正在做的事是错的」
# 才能。故本常量补上违反方式，并把动作挂进「理解」阶段，避免与 L1 第 1 步
# 「能直接回答的直接回答」争优先级——后者讲的是一次任务的边界，前者讲的是这次任务由谁来做，
# 二者不在同一层，不必裁决。
_EXPERT_DISCOVERY_RULES = """命中上述任一类形态时，先调用 `search_plugins` 比对候选，再开始作答。
这是「理解」阶段的一部分——先判断这件事该由谁来做，再判断怎么做；只查不派发，不算扩大范围。
不得以「我已经知道怎么做」「先把材料读完再说」为由跳过检索：凭通用知识直接交付专业判断，
是本系统明确拒绝的做法。

未命中（查一两个事实、改格式、调代码、按用户既有指令执行）时直接做，不检索。

查到之后：说明推荐哪个（些）专家、为何匹配、采用后能改善什么，由用户决定是否切换；
同一候选只说一次；都不合适就静默继续，不要提「未找到专家」。"""


def _build_expert_discovery(
    *,
    capability_catalog: RuntimeCatalog | None,
    view: SkillView,
    tool_summaries: Sequence[tuple[str, str]],
) -> str:
    """专家发现入口的常驻描述。

    从已解析的 skill manifest frontmatter 取 name + description 逐字嵌入，再追加
    description 装不下的动作指令；触发判据只有 description 这一份来源，本函数不另写。
    流程 A 的工具面不含 `search_plugins`，此处自然返回空串，段不输出。
    技能未落地时同样为空——新增技能会改变 skill_catalog_fingerprint，使 shell
    缓存重建。
    """
    if "search_plugins" not in {name for name, _desc in tool_summaries}:
        return ""
    if capability_catalog is None:
        return ""
    entry = view.surface.by_name.get("recommend-experts")
    if entry is None or not entry.description:
        return ""
    return f"`recommend-experts`：{entry.description}\n\n{_EXPERT_DISCOVERY_RULES}"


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
            (
                (owner, names)
                for owner, names in view.surface.by_owner.items()
                if owner is not None
            ),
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
    校验使用同一注册表。专家包子代理保留在目录里供 ``search_plugins`` 检索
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
