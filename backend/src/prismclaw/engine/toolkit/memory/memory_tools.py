"""Memory tool — search, persist, and archive durable memories."""

from __future__ import annotations

import time
import uuid
from datetime import datetime
from typing import Any

from prismclaw.engine.toolkit.registry.tool_runtime import ToolContext, error_result, text_result
from prismclaw.schema.agent.memory import MemoryGatewayProtocol
from prismclaw.schema.content.content_types import ToolResult
from prismclaw.schema.memory.classify import CANONICAL_TYPES, normalize_type
from prismclaw.schema.memory.memory_types import MemoryEntry
from prismclaw.schema.session.ids import derive_memory_session_key
from prismclaw.schema.storage.storage_types import MemoryStore, SessionStore

_MEMORY_ACTIONS = ("save", "archive", "search")

# 检索结果单条正文上限：检索是「找回来读」的入口，不是全文倾倒的出口。
_SEARCH_BODY_CHARS = 160
_SEARCH_DEFAULT_LIMIT = 10
_SEARCH_MAX_LIMIT = 20


def _short_date(timestamp: object) -> str:
    """把 updated_at 渲染成日期——索引行已不承载时间（见 L1 预览说明）。"""
    # 先 isinstance 收窄再用 float()：既让「非数值返回空串」成为显式判断，
    # 也让 mypy 能静态证明 float() 的入参合法（原先只能靠 except TypeError 兜）。
    if not isinstance(timestamp, (int, float)):
        return ""
    try:
        return datetime.fromtimestamp(float(timestamp)).strftime("%Y-%m-%d")
    except (ValueError, OSError, OverflowError):
        return ""


class MemoryTool:
    """Single entry point for durable memory: search, save, archive.

    Merged from the former MemorizeTool (save) / ForgetTool (archive) so the
    shared session guard lives here once. ``search`` is the read side: it
    must work without the write guard, otherwise a fresh session cannot look
    up what it stored, and the index could only point at a tool it cannot use.
    """

    name = "memory"
    description = (
        "检索、持久化或归档长期记忆。\n"
        "用户明确要求记住，或出现跨会话仍有用的偏好、环境事实、工作流时 save；"
        "密钥与凭据永不写入。\n"
        "save 的 type 决定存储层：procedure 存 L3（工作流），其余存 L2（事实/偏好）；\n"
        "search 按语义检索已存记忆（只读），返回 `[type|8位id] 正文 (日期)` 行，"
        "既用于确认既有记忆，也用于取回 archive 所需的 id；\n"
        "archive 需 entry_id（记忆行中以 `[type|8位id]` 展示）与原因。\n"
        "\n"
        "⚠️ Never Infer 敏感属性约束："
        "健康状态、法律状态、政治/宗教/种族、财务状况、个人身份这些敏感属性，"
        "**只有用户明确说自己/他人患有/使用/是 X 时才能存成 fact**。"
        "如果用户只是询问、讨论、帮朋友问 X，绝对禁止存成 fact——"
        "可存成 preference（用户关注 X 主题）或 observation（讨论过 X）。"
    )
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": list(_MEMORY_ACTIONS),
                "description": (
                    "save：持久化一条新记忆；archive：归档一条过时记忆；"
                    "search：检索已存记忆（只读）。"
                ),
            },
            "content": {
                "type": "string",
                "description": "要记住的事实、偏好或工作流（save）。",
            },
            "type": {
                "type": "string",
                "enum": sorted(CANONICAL_TYPES),
                "description": (
                    "类别（受控词表）：fact / preference / constraint / procedure / "
                    "observation / decision；环境事实与项目背景归入 fact（save，默认 fact）。"
                ),
            },
            "entry_id": {
                "type": "string",
                "description": (
                    "要归档的记忆 ID：8 位短 id，即记忆行 `[type|8位id]` 中 `|` 之后那段"
                    "（archive）。"
                ),
            },
            "query": {
                "type": "string",
                "description": "检索要点，用自然语言描述你想找什么（search）。",
            },
            "limit": {
                "type": "integer",
                "description": (
                    f"返回条数，默认 {_SEARCH_DEFAULT_LIMIT}，最多 {_SEARCH_MAX_LIMIT}（search）。"
                ),
            },
            "reason": {
                "type": "string",
                "description": "该记忆过时的原因：步骤陈旧、执行失败、环境变更（archive）。",
            },
        },
        "required": ["action"],
        "additionalProperties": False,
    }
    side_effect = True
    tool_class = "memory-write-safe"
    effect_class = "local_mutation"
    visibility_scope = "main_only"

    def __init__(
        self,
        memory_store: MemoryStore,
        session_store: SessionStore,
        *,
        gateway: MemoryGatewayProtocol | None = None,
    ) -> None:
        self._memory_store = memory_store
        self._session_store = session_store
        # SDD B2: arbitration gateway — when present and mode != off, writes
        # route through submit() instead of direct store.
        self._gateway = gateway

    async def execute(self, args: dict[str, Any], context: ToolContext) -> ToolResult:
        call_id = args.get("_call_id", "")
        action = args.get("action")
        if action not in _MEMORY_ACTIONS:
            allowed = ", ".join(_MEMORY_ACTIONS)
            return error_result(call_id, f"memory：无效的 action '{action}'（允许值：{allowed}）")

        # search 是只读的：不要求活跃会话守卫，否则新会话连自己存过什么都
        # 查不到，而索引又会指向这个查不到东西的工具。
        if action == "search":
            return await self._search(call_id, args, context)

        # Shared session guard: write verbs require an active session with at
        # least one successful tool use (prevents memory writes from bare chat).
        tree, guard_error = await self._load_active_session(context)
        if guard_error is not None:
            return error_result(call_id, f"memory: {guard_error}")

        if action == "save":
            return await self._save(call_id, args, context)
        return await self._archive(call_id, args, context)

    # ── search ─────────────────────────────────────────────────────────

    async def _search(
        self, call_id: str, args: dict[str, Any], context: ToolContext
    ) -> ToolResult:
        query = str(args.get("query") or "").strip()
        if not query:
            return error_result(call_id, "memory：search 需要 'query'（检索要点）")
        raw_limit = args.get("limit")
        limit = (
            min(int(raw_limit), _SEARCH_MAX_LIMIT)
            if isinstance(raw_limit, int) and not isinstance(raw_limit, bool) and raw_limit > 0
            else _SEARCH_DEFAULT_LIMIT
        )
        session_key = derive_memory_session_key(context.session_id)
        try:
            entries = await self._memory_store.search(
                session_key, query, layers=["L2", "L3"], limit=limit
            )
        except Exception as exc:
            return error_result(call_id, f"memory：检索失败：{exc}")

        if not entries:
            return text_result(call_id, f"未检索到与「{query[:40]}」相关的记忆。")

        lines = [f"检索到 {len(entries)} 条（按相关度排序）："]
        for entry in entries:
            entry_id = str(getattr(entry, "id", "") or "")[:8]
            type_label = getattr(entry, "type", "fact")
            body = " ".join(str(getattr(entry, "content", "") or "").split())
            if len(body) > _SEARCH_BODY_CHARS:
                body = body[:_SEARCH_BODY_CHARS] + "…"
            head = f"[{type_label}|{entry_id}]" if entry_id else f"[{type_label}]"
            stamp = _short_date(getattr(entry, "updated_at", None))
            lines.append(f"- {head} {body}" + (f" ({stamp})" if stamp else ""))
        return text_result(call_id, "\n".join(lines))

    # ── shared guard ───────────────────────────────────────────────────

    async def _load_active_session(self, context: ToolContext) -> tuple[Any, str | None]:
        """Load the session tree. 唯一 guard：会话必须存在（有地方写）。

        历史上曾要求「必须有至少一次成功的工具执行」才能写记忆——设计初衷是
        防止 agent 在未验证内容时就写，避免幻觉污染记忆库。但这个假设不成立：

        1. LLM 第一轮回答就需要写记忆（用户偏好/关键事实），等工具执行过就晚了；
        2. 调了工具但工具报错，这个 guard 反而会错误放行；
        3. memory.save 本身就是 LLM 的自主决策——存不存、存什么由模型对自己负责，
           这是 tool description 里已经明确的契约，不需要额外硬性门槛。

        SDD D8 已废止：`_has_non_error_tool_use` 整个移除，仅保留 session 存在检查。
        """
        try:
            tree = await self._session_store.load(context.session_id)
        except Exception as exc:
            return None, f"加载会话失败：{exc}"
        if tree is None:
            return None, "会话不存在，无法写入记忆"
        return tree, None

    # ── save ───────────────────────────────────────────────────────────

    async def _save(self, call_id: str, args: dict[str, Any], context: ToolContext) -> ToolResult:
        content = args.get("content")
        # SDD D7: normalize_type 现在直接 raise（非兼容变更），单点把关。
        # memory_tools 不再重复 CANONICAL_TYPES check——normalize_type 已经校验。
        try:
            entry_type = normalize_type(args.get("type", "fact"))
        except ValueError as exc:
            return error_result(call_id, f"memory：{exc}")

        if not isinstance(content, str) or not content.strip():
            return error_result(call_id, "memory：'content' 必须是非空字符串")
        # 层由 type 派生：procedure → L3（工作流），其余 → L2。让模型分别填写
        # 两个参数会制造矛盾状态（如 fact 存进 L3），故不暴露 layer。
        layer = "L3" if entry_type == "procedure" else "L2"

        session_key = derive_memory_session_key(context.session_id)
        now = time.time()
        entry = MemoryEntry(
            id=str(uuid.uuid4()),
            layer=layer,
            type=entry_type,
            content=content,
            source_session_id=context.session_id,
            created_at=now,
            updated_at=now,
            # SDD D7：写侧质量控制——confidence 与来源标记确定性补齐。
            # save 是模型在会话内沉淀的知识，无工具结果/用户明示可区分信号，
            # 统一中等置信度；更细的来源推断留待归因体系（D14 决策）处理。
            confidence=0.7,
            origin_stage="memorize_tool",
        )

        try:
            if self._gateway is not None:
                from prismclaw.engine.memory.gateway import GatewayLockError

                try:
                    result = await self._gateway.submit(session_key, entry, source="memorize")
                except GatewayLockError as exc:
                    return error_result(call_id, f"memory：仲裁锁繁忙，请重试：{exc}")
                summary = f"已记忆（{layer}/{entry_type}，id={entry.id[:8]}）：{content[:80]}" + (
                    "..." if len(content) > 80 else ""
                )
                if result.notes:
                    summary += f" [{','.join(result.notes)}]"
                # NOOP reporting only reflects reality in active mode: in
                # shadow the legacy store ALWAYS ran, so "skipped" would lie
                # to the model about what actually happened.
                if result.decision == "NOOP" and result.mode == "active":
                    summary = f"已跳过记忆（与既有记忆重复）：{content[:80]}"
                return text_result(call_id, summary)
            await self._memory_store.store(session_key, entry)
        except Exception as exc:
            return error_result(call_id, f"memory：写入失败：{exc}")

        return text_result(
            call_id,
            f"已记忆（{layer}/{entry_type}，id={entry.id[:8]}）：{content[:80]}"
            + ("..." if len(content) > 80 else ""),
        )

    # ── archive ────────────────────────────────────────────────────────

    async def _archive(
        self, call_id: str, args: dict[str, Any], context: ToolContext
    ) -> ToolResult:
        entry_id = args.get("entry_id", "").strip()
        reason = args.get("reason", "").strip()

        if not entry_id:
            return error_result(call_id, "memory：archive 操作需要 'entry_id'")
        if not reason:
            return error_result(call_id, "memory：archive 操作需要 'reason'（说明该记忆为何过时）")

        session_key = derive_memory_session_key(context.session_id)
        prefix_match = len(entry_id) < 32
        full_id, content_preview = await self._memory_store.get_entry_by_id(
            session_key, entry_id, prefix_match=prefix_match
        )
        if full_id is None or content_preview is None:
            return error_result(call_id, content_preview or "memory：条目查询失败")

        archived = await self._memory_store.archive_entry(session_key, full_id, reason=reason)
        if not archived:
            return error_result(call_id, f"memory：条目 '{entry_id}' 已归档或不存在")

        preview = content_preview[:50] + "..." if len(content_preview) > 50 else content_preview
        return text_result(call_id, f"已归档：{preview}\n原因：{reason}")
