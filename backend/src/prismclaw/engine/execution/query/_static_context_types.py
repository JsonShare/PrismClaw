from __future__ import annotations

import hashlib
import logging
from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

if TYPE_CHECKING:
    from prismclaw.engine.execution.loop.deps import AgentRunnerDeps
    from prismclaw.schema.agent.types import RunRequest
    from prismclaw.schema.session import SessionTree

from prismclaw.engine.compression.zone_budget import ResolvedBudget
from prismclaw.engine.execution.capabilities.catalog import (
    RuntimeCatalog,
)
from prismclaw.engine.execution.request._prompt_types import (
    AvailableSubagentEntry,
    MarketplaceSummary,
    SystemPromptResult,
)
from prismclaw.schema.content.replacement_state import ReplacementDecisionState
from prismclaw.schema.services.skills import SkillInvocationState, qualified_id
from prismclaw.schema.session.projection import SessionProjectionEngine
from prismclaw.token_counting import count_text

logger = logging.getLogger(__name__)

ShellCacheKey = tuple[
    str,
    str,
    str,
    str,
    int,
    int,
    tuple[str, ...],
    tuple[str, ...],
    tuple[str, ...],  # visible_tool_names：<tools> 段的直接数据源
    str,  # skill_catalog_fingerprint
    str,  # subagent_catalog_fingerprint
    str,  # expert_id
    str,  # expert_persona_digest
    str,  # skill_view_fingerprint
    str,  # identity_digest：IDENTITY.md 结果文本摘要，改动即失效
    str,  # preferences_digest：PREFERENCES.md 结果文本摘要，改动即失效
    str,  # bootstrap_digest：bootstrap（AGENTS.md 等）文本摘要，改动即失效
    str,  # expert_positioning_digest：包定位(displayName.zh/profession.zh)摘要，改动即失效
]

MAX_STATIC_ENTRIES: Final = 64
"""静态段缓存条目上限；5 并发子代理会挤出父壳，故不能更小。"""


@dataclass
class StaticContextResult:
    prompt_inputs: Any  # PromptInputs
    prior_replacement_state: ReplacementDecisionState | None
    # 静态壳必存在：预算对象（resolved_budget）经它传给下游，缺失即断链。
    shell_snapshot: StaticTurnShellSnapshot

    @property
    def frozen_result(self) -> SystemPromptResult:
        """派生于壳快照，不另存副本——两份载体在替换/重建时会分叉。"""
        return self.shell_snapshot.frozen_result

    @property
    def history_budget(self) -> int:
        """派生于预算对象，不另存副本——避免 h 在多层级之间漂移。"""
        return self.shell_snapshot.resolved_budget.history


@dataclass(frozen=True, slots=True)
class StaticTurnShellSnapshot:
    workspace_id: str
    workspace_path: str | None
    model: str
    tool_summaries: tuple[tuple[str, str], ...]
    available_skills: tuple[str, ...]
    available_subagents: tuple[AvailableSubagentEntry, ...]
    frozen_result: SystemPromptResult
    # 配置期预算：h / tools_wire 的唯一来源，下游只读不另存副本
    resolved_budget: ResolvedBudget
    # 专家包索引：`<experts>` 的数据源
    marketplace_summaries: tuple[MarketplaceSummary, ...] = ()
    expert_persona: str = ""
    fixed_prompt_tokens: int = 0

    @property
    def history_budget(self) -> int:
        """h：与 ``resolved_budget.history`` 同源，不存第二份。"""
        return self.resolved_budget.history

    @property
    def tools_wire_tokens(self) -> int:
        """工具 schema 线上开销：与 ``resolved_budget.tools_wire`` 同源。

        drift sentinel（``log_turn_token_usage``）靠它把工具开销计入账本。
        """
        return self.resolved_budget.tools_wire


class StaticTurnShellCache:
    """静态壳缓存：键为 workspace 事实，不随决策漂移，条目数受 LRU 约束。

    会话内 ``expert_generation`` / ``discovered_tools`` / ``subagent_depth`` /
    ``skill_invocation`` 都会变化，每次都产生新条目。键可以合法地多，
    但生命周期必须有界——否则一个长会话会无限堆积整段 system 前缀。
    """

    # 覆盖单会话内的合法键变动次数（发现累积 × 专家包代际 × 技能激活 × 子代理层级），
    # 超出即淘汰最久未用条目。上限的唯一来源是上下文常量表。
    MAX_ENTRIES = MAX_STATIC_ENTRIES

    def __init__(self, max_entries: int = MAX_ENTRIES) -> None:
        self._max_entries = max_entries
        self._entries: dict[ShellCacheKey, StaticTurnShellSnapshot] = {}

    @property
    def entries(self) -> dict[ShellCacheKey, StaticTurnShellSnapshot]:
        return self._entries

    def get(self, key: ShellCacheKey) -> StaticTurnShellSnapshot | None:
        snapshot = self._entries.get(key)
        if snapshot is not None:
            # 命中即续期：dict 保序，移到末尾即最新。
            self._entries.pop(key)
            self._entries[key] = snapshot
        return snapshot

    def put(self, key: ShellCacheKey, snapshot: StaticTurnShellSnapshot) -> None:
        self._entries.pop(key, None)
        self._entries[key] = snapshot
        while len(self._entries) > self._max_entries:
            oldest = next(iter(self._entries))
            self._entries.pop(oldest)
            logger.debug("static_shell_cache.evict oldest_key=%s", oldest[:4])

    def clear(self) -> None:
        self._entries.clear()


def _load_prior_replacement_state(tree: SessionTree) -> ReplacementDecisionState | None:
    try:
        engine: SessionProjectionEngine = SessionProjectionEngine(tree)
        state = engine.replacement.get_state()
    except Exception:
        logger.warning("get_replacement_decision_state failed", exc_info=True)
        return None
    return state if state.decisions else None


def _resolve_static_shell_cache(deps: AgentRunnerDeps) -> StaticTurnShellCache:
    cache = getattr(deps, "static_shell_cache", None)
    if isinstance(cache, StaticTurnShellCache):
        return cache
    raise RuntimeError("AgentRunnerDeps.static_shell_cache is required for prompt planning")


def _expert_generation(deps: AgentRunnerDeps) -> int:
    lifecycle = getattr(deps.expert, "lifecycle_manager", None)
    generation = getattr(lifecycle, "generation", 0)
    return generation if isinstance(generation, int) else 0


def _skill_catalog_fingerprint(catalog: RuntimeCatalog | None) -> str:
    """Stable fingerprint of the enabled skill set.

    The full skill catalog lives in the frozen (cached) system-prompt prefix, so
    the cache key must break when the available skill set changes (install /
    remove / enable / disable), otherwise the model would keep seeing a stale
    catalog. Derived from canonical ids only — no manifest validation per turn.
    """
    if catalog is None:
        return ""
    ids = tuple(
        sorted(
            {qualified_id(entry.expert_name, entry.name) for entry in catalog.list_skill_entries()}
        )
    )
    if not ids:
        return ""
    return hashlib.md5("|".join(ids).encode("utf-8")).hexdigest()[:16]


def _subagent_catalog_fingerprint(catalog: RuntimeCatalog | None) -> str:
    """Stable fingerprint of the enabled subagent set.

    Same rationale as _skill_catalog_fingerprint: the frozen prefix contains
    the <experts> index and the core <subagents> block, so cache keys must
    break on any install/remove/enable/disable. Derived from canonical ids only.
    """
    if catalog is None:
        return ""
    ids = tuple(sorted({entry.name for entry in catalog.list_agent_entries()}))
    if not ids:
        return ""
    return hashlib.md5("|".join(ids).encode("utf-8")).hexdigest()[:16]


def _digest16(text: str) -> str:
    """文本内容摘要（sha256[:16]）；空文本归一为 ""，与「无此项」同键。"""
    if not text:
        return ""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _shell_cache_key(
    *,
    request: RunRequest,
    tool_workspace_path: str | None,
    effective_model: str,
    deps: AgentRunnerDeps,
    skill_invocation: SkillInvocationState | None,
    discovered_tools: set[str] | None,
    subagent_depth: int,
    visible_tool_names: set[str],
    skill_catalog_fingerprint: str = "",
    subagent_catalog_fingerprint: str = "",
    expert_id: str = "",
    expert_persona_digest: str = "",
    skill_view_fingerprint: str = "",
    identity_digest: str = "",
    preferences_digest: str = "",
    bootstrap_digest: str = "",
    expert_positioning_digest: str = "",
) -> ShellCacheKey:
    workspace_path = str(tool_workspace_path) if tool_workspace_path else ""
    active_skill_name = skill_invocation.skill_name if skill_invocation else None
    allowed_tools = tuple(skill_invocation.allowed_tools_override or ()) if skill_invocation else ()
    discovered_names = tuple(sorted(discovered_tools or ()))
    # <tools> 段直接由本轮可见集渲染，因此可见集是壳内容的
    # 事实输入，必须进键——否则同一会话内专家包作用域 / 熔断 / 技能解锁
    # 改变可见集后会命中旧壳，提示词与实际工具面再次不一致。
    visible_names = tuple(sorted(visible_tool_names))
    # identity/preferences/bootstrap 是 role、catalogs、bootstrap 段的内容源，
    # 文件改动必须换键重建壳——否则缓存命中会冻结旧身份与旧项目约定。
    # 摘要在调用点由结果文本算出（sha256[:16]），键里只存摘要。
    return (
        str(request.session_id),
        str(request.workspace_id),
        workspace_path,
        effective_model,
        _expert_generation(deps),
        subagent_depth,
        (active_skill_name or "", *allowed_tools),
        discovered_names,
        visible_names,
        skill_catalog_fingerprint,
        subagent_catalog_fingerprint,
        expert_id,
        expert_persona_digest,
        skill_view_fingerprint,
        identity_digest,
        preferences_digest,
        bootstrap_digest,
        expert_positioning_digest,
    )


# L1 注入上限：<memory_index> 是索引面不是全量面，超限部分用
# trailer 渐进披露。行数是结构上限（条目数），token 上限由调用方按配置注入。
MAX_L1_SNAPSHOT_LINES = 15

# 省略提示只有一处产出：真实未显示条数 = 活跃条目总数 − 实际渲染条数。
L1_OMISSION_TEMPLATE = "- …另有 {n} 条未显示（用 memory 工具的 search 检索）"


def _l1_render(shown: list[str], hidden: int) -> str:
    lines = ["<memory_index>", *(f"- {content}" for content in shown)]
    if hidden > 0:
        lines.append(L1_OMISSION_TEMPLATE.format(n=hidden))
    lines.append("</memory_index>")
    return "\n".join(lines)


def format_l1_snapshot(
    entries: list[Any],
    *,
    token_cap: int | None = None,
    exclude_ids: Iterable[str] = (),
) -> str:
    """渲染 <memory_index>；行数、token 上限与省略计数都在此单点决定。

    ``token_cap`` 由调用方注入（``turn_preparation.L1_SNAPSHOT_TOKEN_CAP``），
    计量走 ``token_counting`` 的权威口径——预算核算与截断
    用同一个计数器，调用点不再另立一套换算。

    ``exclude_ids`` 是本轮已经以正文形式进入上下文的条目（``<memory_facts>``
    / ``<memory_procedures>`` 里已可见的那些）。索引是「还没进正文的条目
    清单」，重复展示等于用稀缺位置复读。接受 8 位短 id 或完整 id。
    """
    if not entries:
        return ""
    excluded = {str(item) for item in exclude_ids if item}
    active: list[str] = []
    for entry in entries:
        if getattr(entry, "status", "active") != "active":
            continue
        content = getattr(entry, "content", None)
        if not content:
            continue
        entry_id = str(getattr(entry, "id", "") or "")
        if excluded and entry_id and (entry_id in excluded or entry_id[:8] in excluded):
            continue
        active.append(str(content))

    total = len(active)
    if not total:
        return ""

    shown: list[str] = []
    for content in active:
        if len(shown) >= MAX_L1_SNAPSHOT_LINES:
            break
        candidate = [*shown, content]
        # 多留一条只会让文本变长（省略行最多因位数变化少一个字符，正文行
        # 至少多 3 个），所以「此刻超限」即「最终超限」，提前 break 不会
        # 漏掉更优解，也不必两遍扫描。
        rendered = _l1_render(candidate, total - len(candidate))
        if token_cap is not None and count_text(rendered) > token_cap:
            break
        shown.append(content)

    return _l1_render(shown, total - len(shown))
