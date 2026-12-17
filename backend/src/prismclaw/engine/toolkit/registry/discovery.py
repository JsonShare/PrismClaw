from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from prismclaw.engine.execution.capabilities.catalog import RuntimeCatalog
from prismclaw.engine.execution.capabilities.discovery_runtime import (
    SkillDiscoveryRuntime,
    ToolDiscoveryRuntime,
)
from prismclaw.engine.experts.manifest.manifest import expert_kind, read_package_manifest
from prismclaw.engine.toolkit.registry.tool_runtime import ToolContext, error_result, text_result
from prismclaw.schema.content.content_types import StateDeltaArtifact, ToolResult

_DISCOVERY_FIELDS = frozenset({"query_zh", "query_en", "_call_id"})
_QUERY_MAX_CHARS = 512
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_BILINGUAL_QUERY_GUIDE = (
    "一次调用同时填写 query_zh 和 query_en，表达同一任务的核心能力、领域、对象与交付物；"
    "不要把两种语言拼进同一字段，不要复制整段对话。精确名称、错误码和代码标识符原样保留，"
    "没有合适英文表达时允许两字段相同。同一意图成功检索一次即可；参数错误可修正一次，"
    "系统异常可重试，有效零结果先读完整索引，不得用近似查询反复重搜；"
    "从索引选定具体引用后查询其描述属于允许的精确再查。"
)


@dataclass(frozen=True, slots=True)
class DiscoveryQueries:
    zh: str
    en: str

    @property
    def audit_text(self) -> str:
        return f"zh: {self.zh} | en: {self.en}"


def _parse_discovery_queries(args: dict[str, Any]) -> DiscoveryQueries | str:
    unknown = set(args) - _DISCOVERY_FIELDS
    if unknown:
        return f"不支持的参数：{', '.join(sorted(unknown))}；只接受 query_zh 和 query_en。"
    values: dict[str, str] = {}
    for field in ("query_zh", "query_en"):
        raw = args.get(field)
        if not isinstance(raw, str) or not raw.strip():
            return f"缺少必填参数 {field}（非空字符串）。"
        value = _CONTROL_CHARS_RE.sub("", raw).strip()
        if not value:
            return f"缺少必填参数 {field}（非空字符串）。"
        if len(value) > _QUERY_MAX_CHARS:
            return f"{field} 超过 {_QUERY_MAX_CHARS} 字符上限。"
        values[field] = value
    return DiscoveryQueries(zh=values["query_zh"], en=values["query_en"])


def _query_text(queries: DiscoveryQueries) -> str:
    return f"中文检索式“{queries.zh}” / English query “{queries.en}”"


def _discovery_delta(
    matches: list[Any],
    visible_names: set[str],
    call_id: str,
    query: str,
) -> StateDeltaArtifact | None:
    discoveries = [
        {
            "canonical_name": match.canonical_name,
            "query": query,
            "discovered_via": "tool_search",
            "source_tool_name": "tool_search",
            "tool_call_id": call_id or None,
        }
        for match in matches
        if match.canonical_name not in visible_names
    ]
    return (
        StateDeltaArtifact(delta_type="tool_discoveries", tool_discoveries=discoveries)
        if discoveries
        else None
    )


def _tool_availability(canonical_name: str, visible_names: set[str]) -> str:
    return "当前可直接调用" if canonical_name in visible_names else "精确检索命中后下一轮解锁"


def _render_tool_fallback(
    queries: DiscoveryQueries,
    all_surface: list[Any],
    *,
    visible_names: set[str],
    skill_search_visible: bool,
) -> str:
    """0 结果兜底：只列索引，不借兜底批量发现/解锁工具。"""
    query = _query_text(queries)
    reroute = ""
    if skill_search_visible:
        reroute = (
            " 如果你要找的是可复用工作流或领域技能，而不是具体工具，请用 `skill_search` 检索。"
        )
    lines = [
        f"按关键词评分未匹配到工具“{query}”。",
        "",
        "### 当前作用域的完整工具索引（不是已解锁清单）：",
        "",
    ]
    for entry in all_surface:
        desc = (getattr(entry, "description", "") or "")[:120]
        availability = _tool_availability(entry.canonical_name, visible_names)
        lines.append(f"- `{entry.llm_name}`（{availability}）: {desc}")
        if entry.canonical_name != entry.llm_name:
            lines.append(f"  规范名称：`{entry.canonical_name}`")
    lines.append(
        "\n---\n"
        "标注“当前可直接调用”的工具按本轮 schema 调用；标注“精确检索命中后下一轮解锁”的工具"
        "本轮不能直接调用。从索引选定候选后，用其完整名称作为两路查询做一次精确检索；"
        "只有命中候选才会写入发现记录并在下一轮进入工具面。"
        f"若没有匹配项，改用通用工具。{reroute} 不要用相同或近似查询反复搜索。"
    )
    return "\n".join(lines)


def _render_tool_matches(
    queries: DiscoveryQueries,
    matches: list[Any],
    *,
    visible_names: set[str],
) -> str:
    query = _query_text(queries)
    lines = [
        f"基于“{query}”找到 {len(matches)} 个相关工具。",
        "",
        "### 检索结果：",
    ]
    for match in matches:
        availability = _tool_availability(match.canonical_name, visible_names)
        lines.append(f"#### 工具：`{match.name}`（{availability}）")
        if match.canonical_name != match.name:
            lines.append(f"**规范名称**：`{match.canonical_name}`")
        lines.append(f"**描述**：{match.description or '未提供描述。'}")
        lines.append(f"**类别**：`{match.tool_class}`")
        lines.append(f"**副作用**：`{match.effect_class}`")
        lines.append("")
    lines.append(
        "---\n“当前可直接调用”的工具可按本轮 schema 使用；"
        "“下一轮解锁”的工具在本次发现记录写入后的下一轮才进入可用工具面，"
        "不要在本轮伪造其工具调用。"
    )
    return "\n".join(lines)


def _render_skill_fallback(queries: DiscoveryQueries, all_skills: list[Any]) -> str:
    """0 结果兜底：列出当前作用域全部技能。"""
    query = _query_text(queries)
    lines = [
        f"按关键词评分未匹配到技能“{query}”。",
        "",
        "### 全部可用技能引用（完整清单，不含描述）：",
        "**关键：调用 `activate_skill` 工具时必须使用下方完全一致的名称字符串——"
        "不要重新输入、缩写或改变大小写。**",
        "",
    ]
    for match in all_skills:
        lines.append(f"- `{match.skill_ref}`")
    lines.append(
        "\n---\n"
        "若需要核对某项技能的描述，可用其完整引用作为两路查询检索一次；"
        "这是从索引选定具体候选后的精确查询，不属于近似重搜。"
        "选定后用完整引用调用 `activate_skill`；若都不符合，改用通用工具。"
    )
    return "\n".join(lines)


def _render_skill_matches(queries: DiscoveryQueries, matches: list[Any]) -> str:
    """渲染技能搜索结果：完整引用 + description（无 instructions）。"""
    query = _query_text(queries)
    lines = [
        f"根据“{query}”找到 {len(matches)} 个相关技能。",
        "",
        "### 可用技能：",
        "**下一步：用下方完全一致的技能引用调用 `activate_skill`"
        "（逐字符复制；不要缩写或改变大小写）。在你调用 `activate_skill` 之前，"
        "该技能尚未激活。**",
        "",
    ]
    for match in matches:
        lines.append(f"- `{match.skill_ref}`：{match.description or '未提供描述。'}")
    lines.append(
        "\n---\n"
        "请立即用最匹配技能的完整引用调用 `activate_skill`，然后遵循注入的指令。"
        "若这些技能都不匹配任务，请改用通用工具——不要猜测其他技能名。"
        "同样不要用近似查询重复运行 skill_search。"
    )
    return "\n".join(lines)


class ToolSearchTool:
    name = "tool_search"
    description = (
        "在当前可用工具中检索，找到适合某项能力或任务的工具。"
        "仅用于发现工具；如需发现技能，请使用 `skill_search`。"
        + _BILINGUAL_QUERY_GUIDE
    )
    tool_class = "read"
    parameters = {
        "type": "object",
        "properties": {
            "query_zh": {
                "type": "string",
                "description": "中文任务检索式；没有中文表达时填核心标识符。",
            },
            "query_en": {
                "type": "string",
                "description": "与 query_zh 同意图的英文检索式；保留精确工具名和代码标识符。",
            },
        },
        "required": ["query_zh", "query_en"],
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
        parsed = _parse_discovery_queries(args)
        if isinstance(parsed, str):
            return error_result(call_id, parsed)
        queries = parsed

        resolved_toolset = context.resolved_toolset
        if resolved_toolset is None:
            return error_result(call_id, "本轮工具治理快照缺失，暂时无法检索工具。")
        all_surface, visible_names = self._runtime.search_surface(
            resolved_toolset=resolved_toolset,
            subagent_depth=context.subagent_depth,
        )
        matches = self._runtime.search_bilingual(
            queries.zh,
            queries.en,
            all_surface,
            limit=5,
        )
        audit_query = queries.audit_text[:1024]
        skill_search_visible = any(entry.canonical_name == "skill_search" for entry in all_surface)
        if not matches:
            return text_result(
                call_id,
                _render_tool_fallback(
                    queries,
                    all_surface,
                    visible_names=visible_names,
                    skill_search_visible=skill_search_visible,
                ),
            )
        return text_result(
            call_id,
            _render_tool_matches(
                queries,
                matches,
                visible_names=visible_names,
            ),
            state_delta=_discovery_delta(matches, visible_names, call_id, audit_query),
        )


class SkillSearchTool:
    name = "skill_search"
    description = (
        "按主题、工作流或领域检索可用技能。仅用于发现技能；如需检索工具，请使用 `tool_search`。"
        + _BILINGUAL_QUERY_GUIDE
    )
    tool_class = "read"
    parameters = {
        "type": "object",
        "properties": {
            "query_zh": {
                "type": "string",
                "description": "中文任务检索式；没有中文表达时填核心标识符。",
            },
            "query_en": {
                "type": "string",
                "description": "与 query_zh 同意图的英文检索式；保留精确技能名和代码标识符。",
            },
        },
        "required": ["query_zh", "query_en"],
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
        parsed = _parse_discovery_queries(args)
        if isinstance(parsed, str):
            return error_result(call_id, parsed)
        queries = parsed
        view = context.skill_view()
        matches = self._runtime.search_bilingual(
            queries.zh,
            queries.en,
            surface=view.surface,
            limit=5,
        )
        if not matches:
            all_skills = self._runtime.list_all(surface=view.surface)
            return text_result(call_id, _render_skill_fallback(queries, all_skills))
        return text_result(call_id, _render_skill_matches(queries, matches))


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
            (entry for entry in entries if entry.name.rsplit(":", 1)[-1] == raw.get("agentName")),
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
