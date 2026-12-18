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
from dataclasses import dataclass

from prismclaw.engine.services.llm.client import LiteLLMClient
from prismclaw.schema.llm.request import PackedLLMRequest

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


@dataclass(frozen=True, slots=True)
class SuggestCatalogEntry:
    """送入推荐 prompt 的专家目录条目（字段已本地化并截断）。"""

    id: str
    name: str
    category: str
    profession: str
    description: str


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


__all__ = [
    "DEFAULT_TIMEOUT_S",
    "MAX_CANDIDATES",
    "ExpertSuggestService",
    "SuggestCatalogEntry",
    "build_system_prompt",
    "parse_expert_ids",
]
