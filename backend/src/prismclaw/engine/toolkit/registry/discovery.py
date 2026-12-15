from __future__ import annotations

import json
from typing import Any

from prismclaw.engine.execution.capabilities.catalog import RuntimeCatalog
from prismclaw.engine.execution.capabilities.discovery_runtime import (
    SkillDiscoveryRuntime,
    ToolDiscoveryRuntime,
)
from prismclaw.engine.execution.skills.runtime_state import coerce_active_invocation
from prismclaw.engine.experts.manifest.manifest import expert_kind, read_package_manifest
from prismclaw.engine.toolkit.registry.tool_runtime import ToolContext, error_result, text_result
from prismclaw.schema.content.content_types import StateDeltaArtifact, ToolResult
from prismclaw.schema.services.skills import SkillInvocationState


def _coerce_skill_invocation(context: ToolContext) -> SkillInvocationState | None:
    return coerce_active_invocation(context.invoked_skill_state)


def _coerce_discovered_tools(context: ToolContext) -> set[str] | None:
    raw_turn_state = context.turn_state
    if raw_turn_state is None:
        return None
    from prismclaw.engine.state.turn_state import TurnState

    if isinstance(raw_turn_state, TurnState):
        discovered = raw_turn_state.discovered_tool_names()
        return discovered or None
    if not isinstance(raw_turn_state, dict):
        return None
    try:
        restored = TurnState.model_validate(raw_turn_state)
    except Exception:
        return None
    discovered = restored.discovered_tool_names()
    return discovered or None


def _coerce_headless(context: ToolContext) -> bool:
    """是否为无头执行（无法暂停等用户回答）。由 runner 写入 ToolContext。"""
    return bool(context.headless)


def _render_tool_fallback(query: str, all_surface: list[Any], *, skill_search_visible: bool) -> str:
    """0 结果兜底：列出全部可见工具，避免模型因"没找到"而盲目重试同一 query。"""
    reroute = ""
    if skill_search_visible:
        reroute = (
            " 如果你要找的是可复用工作流或领域技能，而不是具体工具，请用 `skill_search` 检索。"
        )
    lines = [
        f"按关键词评分未匹配到工具“{query}”。",
        "",
        "### 全部可见工具（请按名称/描述选择最接近的一项）：",
        "",
    ]
    for entry in all_surface:
        desc = (getattr(entry, "description", "") or "")[:120]
        lines.append(f"- `{entry.canonical_name}`: {desc}")
    lines.append(
        "\n---\n"
        "若其中某项工具符合需求，请直接使用；否则改用通用工具。"
        f"{reroute} "
        "不要用相同或近似查询重复运行 tool_search。"
    )
    return "\n".join(lines)


def _render_tool_matches(query: str, matches: list[Any], *, skill_search_visible: bool) -> str:
    if not matches:
        reroute = ""
        if skill_search_visible:
            reroute = (
                " 如果你要找的是可复用工作流或领域技能，而不是具体工具，请用 `skill_search` 检索。"
            )
        return f"未找到匹配“{query}”的工具。若上下文中的现有工具已足够，请直接使用。{reroute}"
    lines = [
        f"基于“{query}”找到 {len(matches)} 个相关工具。",
        "",
        "### 可用工具：",
    ]
    for match in matches:
        lines.append(f"#### 工具：`{match.name}`")
        if match.canonical_name != match.name:
            lines.append(
                f"**规范名称**：`{match.canonical_name}`（可调用的运行时名称为 `{match.name}`）"
            )
        lines.append(f"**描述**：{match.description or '未提供描述。'}")
        lines.append(f"**类别**：`{match.tool_class}`")
        lines.append(f"**副作用**：`{match.effect_class}`")
        lines.append("")
    lines.append("---\n请使用运行时已提供的工具 schema 直接调用上述工具之一。")
    return "\n".join(lines)


def _render_skill_fallback(query: str, all_skills: list[Any]) -> str:
    """0 结果兜底：列出全部技能，避免模型因"没找到"而盲目重试同一 query。"""
    lines = [
        f"按关键词评分未匹配到技能“{query}”。",
        "",
        "### 全部可用技能（请按名称/描述选择最接近的一项）：",
        "**关键：调用 `activate_skill` 工具时必须使用下方完全一致的名称字符串——"
        "不要重新输入、缩写或改变大小写。**",
        "",
    ]
    for match in all_skills:
        lines.append(f"- `{match.name}`：{match.description or '未提供描述。'}")
        if match.expert_name:
            desc = f" — {match.expert_description}" if match.expert_description else ""
            lines.append(f"  专家包：{match.expert_name}{desc}")
    lines.append(
        "\n---\n"
        "若上方有技能符合你的任务，请立即用其精确名称调用 `activate_skill`。"
        "若都不符合，请改用通用工具（Read、Write、Edit、Bash）——"
        "不要用相同或近似查询重复运行 skill_search。"
    )
    return "\n".join(lines)


def _render_skill_matches(query: str, matches: list[Any]) -> str:
    """渲染技能搜索结果：name + description（无 instructions）。"""
    if not matches:
        return (
            f"未找到匹配“{query}”的技能。"
            "该任务没有对应技能。"
            "请直接使用通用工具（Read、Write、Edit、Bash）继续。"
        )
    lines = [
        f"根据“{query}”找到 {len(matches)} 个相关技能。",
        "",
        "### 可用技能：",
        "**下一步：用下方完全一致的名称字符串调用 `activate_skill`"
        "（逐字符复制；不要缩写或改变大小写）。在你调用 `activate_skill` 之前，"
        "该技能尚未激活。**",
        "",
    ]
    for match in matches:
        lines.append(f"- `{match.name}`：{match.description or '未提供描述。'}")
        if match.expert_name:
            desc = f" — {match.expert_description}" if match.expert_description else ""
            lines.append(f"  专家包：{match.expert_name}{desc}")
    lines.append(
        "\n---\n"
        "请立即用最匹配技能的精确名称调用 `activate_skill`，然后遵循注入的指令。"
        "若这些技能都不匹配任务，请改用通用工具——不要猜测其他技能名。"
        "同样不要用近似查询重复运行 skill_search。"
    )
    return "\n".join(lines)


class ToolSearchTool:
    name = "tool_search"
    description = (
        "在当前可用工具中检索，找到适合某项能力或任务的工具。"
        "仅用于发现工具；如需发现技能，请使用 `skill_search`。"
    )
    tool_class = "read"
    parameters = {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "用自然语言描述你需要的能力，或直接给出精确的工具名。",
            }
        },
        "required": ["query"],
        "additionalProperties": False,
    }
    side_effect = False
    effect_class = "pure_read"

    def __init__(self, *, capability_catalog: RuntimeCatalog) -> None:
        registry = capability_catalog.tool_registry
        if registry is None:
            raise RuntimeError("ToolSearchTool requires capability_catalog.tool_registry")
        self._registry = registry
        self._runtime = ToolDiscoveryRuntime(capability_catalog=capability_catalog)

    async def execute(self, args: dict[str, Any], context: ToolContext) -> ToolResult:
        call_id = args.get("_call_id", "")
        query = args.get("query", "")
        if not isinstance(query, str) or not query.strip():
            return error_result(call_id, "缺少必填参数 'query'")

        skill_invocation = _coerce_skill_invocation(context)
        discovered_tools = _coerce_discovered_tools(context)
        scope = context.session_scope
        all_surface = self._runtime.visible_surface(
            skill_invocation=skill_invocation,
            discovered_tools=discovered_tools,
            subagent_depth=context.subagent_depth,
            headless=_coerce_headless(context),
            tool_surface=scope.tool_surface if scope is not None else None,
        )
        matches = self._runtime.search_visible_surface(
            query,
            all_surface,
            limit=5,
        )
        discovered: list[dict[str, Any]] = []
        if matches:
            for match in matches:
                discovered.append(
                    {
                        "canonical_name": match.canonical_name,
                        "query": query.strip(),
                        "discovered_via": "tool_search",
                        "source_tool_name": self.name,
                        "tool_call_id": call_id or None,
                    }
                )

        skill_search_visible = any(entry.canonical_name == "skill_search" for entry in all_surface)
        if not matches:
            # 0 结果兜底：列出全部可见工具名，避免模型盲目重试同一 query 触发 doom-loop
            return text_result(
                call_id,
                _render_tool_fallback(
                    query, all_surface, skill_search_visible=skill_search_visible
                ),
            )
        return text_result(
            call_id,
            _render_tool_matches(
                query,
                matches,
                skill_search_visible=skill_search_visible,
            ),
            state_delta=(
                StateDeltaArtifact(
                    delta_type="tool_discoveries",
                    tool_discoveries=discovered,
                )
                if discovered
                else None
            ),
        )


class SkillSearchTool:
    name = "skill_search"
    description = (
        "按主题、工作流或领域检索可用技能。仅用于发现技能；如需检索工具，请使用 `tool_search`。"
    )
    tool_class = "read"
    parameters = {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "用自然语言描述你需要的技能、工作流或领域。",
            }
        },
        "required": ["query"],
        "additionalProperties": False,
    }
    side_effect = False
    effect_class = "pure_read"

    def __init__(self, *, capability_catalog: RuntimeCatalog) -> None:
        self._runtime = SkillDiscoveryRuntime(
            capability_catalog=capability_catalog,
        )

    async def execute(self, args: dict[str, Any], context: ToolContext) -> ToolResult:
        call_id = args.get("_call_id", "")
        query = args.get("query", "")
        if not isinstance(query, str) or not query.strip():
            return error_result(call_id, "缺少必填参数 'query'")
        view = context.skill_view()
        matches = self._runtime.search(
            query,
            surface=view.surface,
            workspace_path=context.workspace_path,
            limit=5,
        )
        if not matches:
            # 0 结果兜底：列出全部技能，避免模型盲目重试同一 query 触发 doom-loop
            all_skills = self._runtime.list_all(
                surface=view.surface, workspace_path=context.workspace_path
            )
            return text_result(call_id, _render_skill_fallback(query, all_skills))
        return text_result(call_id, _render_skill_matches(query, matches))


def _localized_text(value: object) -> str:
    """从 plugin.json 的中英双语字段取中文；纯字符串直返，缺 zh 时退 en。"""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        for key in ("zh", "en"):
            text = value.get(key)
            if isinstance(text, str) and text:
                return text
    return ""


def _expert_candidates(catalog: RuntimeCatalog) -> list[dict[str, Any]]:
    """按专家包聚合可派发的 lead agent。不打分、不重排，只做确定性投影。

    id 必须是 catalog 中的 canonical ``owner:agent`` 名——`RuntimeCatalog.get_agent_entry`
    精确解析该格式；裸 agent 名在跨包重名时会被判歧义。无法在 catalog 中定位 lead 的包
    直接跳过，不臆造 id。
    """
    by_owner: dict[str, list[Any]] = {}
    for entry in catalog.list_agent_entries():
        if entry.expert_name:
            by_owner.setdefault(entry.expert_name, []).append(entry)

    results: list[dict[str, Any]] = []
    for owner, entries in by_owner.items():
        roots = {entry.expert_root for entry in entries if entry.expert_root is not None}
        if not roots:
            continue
        root = next(iter(roots))
        plugin_file = root / ".plugin" / "plugin.json"
        try:
            raw = json.loads(plugin_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        kind = expert_kind(read_package_manifest(root))

        lead = next(
            (
                entry
                for entry in entries
                if entry.name.rsplit(":", 1)[-1] == raw.get("agentName")
            ),
            None,
        )
        if lead is None:
            continue

        results.append(
            {
                "id": lead.name,
                "name": _localized_text(raw.get("displayName")) or owner,
                "description": _localized_text(raw.get("displayDescription"))
                or lead.description
                or "",
                "scenarios": [
                    text for text in (_localized_text(tag) for tag in raw.get("tags") or []) if text
                ],
                "package": owner,
                "kind": "expert_team" if kind == "team" else "expert",
            }
        )
    results.sort(key=lambda item: item["id"])
    return results


class SearchPluginsTool:
    name = "search_plugins"
    description = (
        "检索专家与专家团队，找出适配当前任务的候选。"
        "任务需要专业判断、深入调研、特定专业角色或多角色协同时先查这里，不要凭通用知识直接作答。"
    )
    tool_class = "read"
    parameters = {
        "type": "object",
        "properties": {},
        "required": [],
        "additionalProperties": False,
    }
    side_effect = False
    effect_class = "pure_read"

    def __init__(self, *, capability_catalog: RuntimeCatalog) -> None:
        self._catalog = capability_catalog

    async def execute(self, args: dict[str, Any], context: ToolContext) -> ToolResult:
        call_id = args.get("_call_id", "")
        # 「已选专家时不可推荐」由工具面保证：search_plugins 不在专家模式下发的
        # 内置面里（EXPERT_MODE_TOOLS），专家会话根本看不到本工具。
        results = _expert_candidates(self._catalog)
        payload = {"results": results}
        return text_result(call_id, json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
