"""输入期专家推荐（独立推荐链路）。

前端在输入停顿后调用一次，依据当前输入文本从专家目录中挑选 1-3 个最合适的
专家包。它与对话内模型自主推荐（``recommend_experts`` 工具 + WS 卡片）互不
依赖：不进入 agent 主循环、不读写会话状态、不推 WS 事件；失败或超时一律返回
空列表（fail-open），不阻塞输入。

Note: 本模块豁免 E501 —— 中文 prompt 长句按代码行宽拆行只会破坏可读性。
"""

# ruff: noqa: E501

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Sequence

from prismclaw.engine.experts.registry.expert_registry import ExpertRegistry
from prismclaw.engine.services.llm.client import LiteLLMClient
from prismclaw.schema.llm.request import PackedLLMRequest
from prismclaw.schema.services.experts import (
    ExpertPackage,
    ExpertPackageManifest,
    SuggestCatalogEntry,
)

logger = logging.getLogger(__name__)

MAX_CANDIDATES = 3
DEFAULT_TIMEOUT_S = 2.5
MAX_TEXT_CHARS = 800
DESCRIPTION_LIMIT = 60
MAX_OUTPUT_TOKENS = 160

_SYSTEM_PROMPT_HEAD = """你是 PrismClaw 的专家推荐助手。用户还没发送消息，输入框里是一段任务描述（可能是未写完的草稿），你需要从下面的专家目录中挑出最适合承担该任务的专家包（最多 3 个，按相关度从高到低排序）。

判定依据是任务的表面形态，不是对产出重要性的评估：当任务需要专业判断、深入调研、特定专业角色或多角色协同时，就该由具备相应能力的专家来做。

规则：
1. 只输出 JSON：{"experts": ["专家包 id", ...]}，不要输出任何解释、Markdown 代码块或其他文字。
2. id 必须逐字取自目录，禁止编造、改写或拼接；目录中既有单专家包也有专家团，按任务是否需要多角色协同挑选，同领域相近的只保留最合适的。
3. 命中上述任一形态时，给出 1-3 个最匹配的专家包，按相关度从高到低排序；不必等用户补全细节，按当前可见信息判断。
4. 未命中（查一两个事实、改格式、写简单文案、调代码、按用户既有指令执行、普通翻译、算术、闲聊）时，输出 {"experts": []}。
5. 不要因为目录里有相近领域就硬凑；没有合适的就返回空数组。

专家目录（格式：id | 中文名 | 分类 | 专业定位 | 说明）：
"""

_JSON_OBJECT_RE = re.compile(r"\{.*\}", re.DOTALL)


def build_system_prompt(entries: Sequence[SuggestCatalogEntry]) -> str:
    """把专家目录压成紧凑的逐行清单拼进系统提示词。"""
    lines = []
    for entry in entries:
        description = " ".join(entry.description.split())[:DESCRIPTION_LIMIT]
        lines.append(
            f"- {entry.id} | {entry.name} | {entry.category} | {entry.profession} | {description}"
        )
    return _SYSTEM_PROMPT_HEAD + "\n".join(lines)


def parse_expert_ids(raw: str) -> list[str]:
    """从模型输出中解析 ``{"experts": [id, ...]}``；解析失败返回空列表。"""
    text = (raw or "").strip()
    if not text:
        return []
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].startswith("```"):
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    match = _JSON_OBJECT_RE.search(text)
    if match is None:
        return []
    try:
        payload = json.loads(match.group(0))
    except json.JSONDecodeError:
        return []
    if not isinstance(payload, dict):
        return []
    ids = payload.get("experts")
    if not isinstance(ids, list):
        return []
    return [item.strip() for item in ids if isinstance(item, str) and item.strip()]


class ExpertSuggestService:
    """单次轻量 LLM 快判：输入文本 → 至多 ``max_candidates`` 个合法专家包 id。"""

    def __init__(
        self,
        llm_client: LiteLLMClient,
        *,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        max_candidates: int = MAX_CANDIDATES,
    ) -> None:
        self._llm_client = llm_client
        self._timeout_s = timeout_s
        self._max_candidates = max_candidates

    async def suggest(
        self,
        text: str,
        entries: Sequence[SuggestCatalogEntry],
    ) -> list[str]:
        prompt_text = " ".join((text or "").split())[:MAX_TEXT_CHARS]
        if not prompt_text or not entries:
            return []
        allowed = {entry.id for entry in entries}
        request = PackedLLMRequest(
            messages=[{"role": "user", "content": prompt_text}],
            system=build_system_prompt(entries),
            context_payload=None,
            cache_strategy={},
            timeout_s=self._timeout_s,
            max_output_tokens=MAX_OUTPUT_TOKENS,
        )
        try:
            response = await asyncio.wait_for(
                self._llm_client.complete(request=request, temperature=0.0),
                timeout=self._timeout_s,
            )
        except Exception:  # noqa: BLE001 - 输入辅助通道：任何失败都静默降级为空
            logger.warning("expert_suggest: LLM 快判失败，返回空候选", exc_info=True)
            return []
        return self._validate(parse_expert_ids(response.text), allowed)

    def _validate(self, raw_ids: Sequence[str], allowed: set[str]) -> list[str]:
        """白名单校验 + 去重 + 截断：只信任目录里逐字存在的 id。"""
        result: list[str] = []
        for raw_id in raw_ids:
            if raw_id not in allowed or raw_id in result:
                continue
            result.append(raw_id)
            if len(result) >= self._max_candidates:
                break
        return result


def read_expert_manifest(expert: ExpertPackage) -> ExpertPackageManifest | None:
    """读专家包展示清单（``.plugin/plugin.json``）；不可读返回 None，由调用方降级。

    manifest 读取的唯一实现：路由层（HTTP 语境失败转 4xx）与会话层
    （``suggest_expert_cards`` 失败静默跳过）共用，不各写一份路径拼接。
    """
    from pathlib import Path as _Path

    root = expert.root_path or _Path(expert.path)
    path = root / ".plugin" / "plugin.json"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return ExpertPackageManifest.model_validate(raw)
    except Exception:
        return None


def _suggest_entries_from_registry(registry: ExpertRegistry) -> list[SuggestCatalogEntry]:
    """注册表 → 快判目录条目；清单损坏的包跳过（fail-open），不影响其余专家。"""
    entries: list[SuggestCatalogEntry] = []
    for expert in sorted(registry.list_experts(), key=lambda item: item.name):
        manifest = read_expert_manifest(expert)
        if manifest is None:
            logger.warning("expert_suggest: skip expert %s without valid manifest", expert.name)
            continue
        display = manifest.display_name.zh if hasattr(manifest.display_name, "zh") else str(manifest.display_name)
        profession = manifest.profession.zh if hasattr(manifest.profession, "zh") else str(manifest.profession)
        description = (
            manifest.display_description.zh
            if hasattr(manifest.display_description, "zh")
            else str(manifest.display_description)
        )
        entries.append(
            SuggestCatalogEntry(
                id=expert.name,
                name=display,
                category=manifest.category_name,
                profession=profession,
                description=description,
            )
        )
    return entries


async def suggest_expert_cards(
    llm_client: LiteLLMClient,
    registry: ExpertRegistry,
    text: str,
) -> list[dict[str, str]]:
    """会话层快判：输入文本 → 推荐卡片候选（与 ``recommend_experts`` 卡同形状）。

    返回 ``[{"package", "name", "description"}]``；文本为空、目录为空、快判失败
    一律返回空列表（fail-open），调用方不推卡即可。零候选不抛错——推荐是旁路
    表现层，任何异常都不能影响主回答链路。
    """
    prompt_text = " ".join((text or "").split())[:MAX_TEXT_CHARS]
    if not prompt_text:
        return []
    entries = _suggest_entries_from_registry(registry)
    if not entries:
        return []
    ids = await ExpertSuggestService(llm_client).suggest(prompt_text, entries)
    by_id = {entry.id: entry for entry in entries}
    cards: list[dict[str, str]] = []
    for expert_id in ids:
        entry = by_id.get(expert_id)
        if entry is None:
            continue
        cards.append(
            {
                "package": entry.id,
                "name": entry.name,
                "description": entry.description or entry.profession,
            }
        )
    return cards


__all__ = [
    "DEFAULT_TIMEOUT_S",
    "MAX_CANDIDATES",
    "ExpertSuggestService",
    "build_system_prompt",
    "parse_expert_ids",
    "read_expert_manifest",
    "suggest_expert_cards",
]
