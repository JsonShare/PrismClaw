from __future__ import annotations

import json
import secrets
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from prismclaw.app.auth import resolve_profile
from prismclaw.app.auth.auth import get_current_user
from prismclaw.app.session_router import SessionRouter
from prismclaw.app.web._routes_helpers import _clean_workspace_id
from prismclaw.app.web.routers.workspace import resolve_workspace_tag
from prismclaw.engine.execution.dispatch.turn_utils import strip_noise
from prismclaw.infra.settings import WebSettings
from prismclaw.infra.workspace_paths import resolve_workspace_dir
from prismclaw.schema.agent.types import RunRequest
from prismclaw.schema.content.streaming import Done, ReasoningChunk, TextChunk
from prismclaw.schema.services.chat_service import ChatService
from prismclaw.schema.session.ids import build_openapi_session_key
from prismclaw.schema.shared.reference_block import (
    ReferenceBlockStreamFilter,
    strip_reference_block,
)
from prismclaw.schema.shared.tool_markup import MarkupStreamFilter

if TYPE_CHECKING:
    from redis.asyncio import Redis

    from prismclaw.engine.security.sandbox.policy import SandboxPolicy

openai_router = APIRouter(prefix="/api/v1", tags=["openai"])

_chat_service: ChatService | None = None
_session_router: SessionRouter | None = None
_web_settings: WebSettings | None = None
_redis_client: Redis | None = None
_sandbox_policy: SandboxPolicy | None = None


def _require_sandbox_policy(sandbox_policy: SandboxPolicy | None) -> SandboxPolicy:
    if sandbox_policy is None:
        raise RuntimeError(
            "openai web runtime requires sandbox_policy to be resolved before dependency wiring"
        )
    return sandbox_policy


def set_openai_deps(
    chat_service: ChatService,
    session_router: SessionRouter,
    sandbox_policy: SandboxPolicy | None,
    web_settings: WebSettings | None = None,
    redis_client: Redis | None = None,
) -> None:
    global _chat_service, _session_router, _web_settings, _redis_client, _sandbox_policy
    _chat_service = chat_service
    _session_router = session_router
    _web_settings = web_settings
    _redis_client = redis_client
    _sandbox_policy = _require_sandbox_policy(sandbox_policy)


class ChatMessage(BaseModel):
    role: str
    content: str


# 工作区 id 的合法性由 ``clean_workspace_id`` 统一裁决（与 /chat 同一套白名单：
# 字母/数字/`_`/`-`/中文，长度 ≤64，不含 `.` `/` `\`），不在此另立正则。
# 唯一补充是存在性：不存在的目录会让 bwrap 在 bind/chdir 阶段报出与
# "工作区不存在"无关的错误，排查成本极高。
def _resolve_workspace_id(user_id: str, raw: str | None) -> str:
    """校验请求体里的 ``workspace_id``（不可信输入）。非法 → 400，不存在 → 404。"""
    wid = _clean_workspace_id(raw)
    if wid == "default":
        return wid
    if not resolve_workspace_dir(user_id, wid).is_dir():
        raise HTTPException(404, f"workspace not found: {wid}")
    return wid


class ChatCompletionRequest(BaseModel):
    model: str = "default"
    messages: list[ChatMessage]
    stream: bool = False
    temperature: float | None = None
    max_tokens: int | None = None
    user: str | None = None
    # 目标工作区。缺省走 "default"，与改动前行为完全一致，现有客户端零影响。
    # 仅影响沙箱档位与会话分桶，不影响用户身份（身份只认 JWT，见下方 body.user 注释）。
    workspace_id: str | None = None


@openai_router.post("/chat/completions", response_model=None)
async def chat_completions(
    body: ChatCompletionRequest,
    user_id: str = Depends(get_current_user),
) -> StreamingResponse | dict[str, Any]:
    if _chat_service is None or _session_router is None:
        raise HTTPException(500, "OpenAI compat deps not configured")

    # Task 10.3: ignore body.user to prevent session spoofing
    wid = _resolve_workspace_id(user_id, body.workspace_id)
    session_key = build_openapi_session_key(user_id, wid)

    user_messages = [m for m in body.messages if m.role == "user"]
    if not user_messages:
        raise HTTPException(400, "No user message")
    last_msg = user_messages[-1].content

    session_id, _tree = await _session_router.resolve_or_create(session_key, wid)

    user_profile = None
    if _web_settings is not None:
        user_profile = await resolve_profile(
            channel="web",
            user_id=user_id,
            redis_client=_redis_client,
        )

    request = RunRequest(
        session_id=session_id,
        workspace_id=wid,
        agent_id="default",
        user_message=last_msg,
        user_id=user_id,
        user_profile=user_profile,
        sandbox_policy=_sandbox_policy,
        workspace_tag=resolve_workspace_tag(user_id, wid),
        # HTTP 调用方只能等一个响应体，无法回答 tool.clarify：本端点没有
        # conversation_id，澄清/确认根本没有可投递的通道。不置位的话，模型
        # 一旦提问就会挂在这个请求上，直到客户端超时。
        unattended=True,
    )

    tool_workspace = _resolve_tool_workspace(user_id, wid)

    if body.stream:
        return StreamingResponse(
            _stream_sse(request, body.model, tool_workspace),
            media_type="text/event-stream",
            headers={"X-Accel-Buffering": "no"},
        )

    return await _complete_response(request, body.model, tool_workspace)


def _resolve_tool_workspace(user_id: str, workspace_id: str) -> Path:
    """本次运行的工具工作区根目录，与 ``/chat`` 用同一套解析。

    必须按 ``workspace_id`` 落到 ``<user_root>/<wid>/``，不能用 ``<user_root>``：
    后者会让 STRICT 档的 bwrap 绑定整个用户根，把其它工作区一并暴露出去，
    而 ``workspace_tag`` / ``session_id`` 声称的却是 ``wid``。
    """
    workspace = resolve_workspace_dir(user_id, workspace_id)
    workspace.mkdir(parents=True, exist_ok=True)
    return workspace.resolve()


async def _stream_sse(
    request: RunRequest, model: str, tool_workspace: Path
) -> AsyncIterator[str]:
    assert _chat_service is not None
    completion_id = f"chatcmpl-{secrets.token_hex(12)}"

    first_chunk = {
        "id": completion_id,
        "object": "chat.completion.chunk",
        "created": int(time.time()),
        "model": model,
        "choices": [{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}],
    }
    yield f"data: {json.dumps(first_chunk)}\n\n"

    # 流式通道必须用有状态过滤器：标记可能被 token 切分跨两个 chunk，
    # 逐片 strip_tool_markup 无法识别半截标记，会把残留漏给调用方。
    markup_filter = MarkupStreamFilter()
    reference_filter = ReferenceBlockStreamFilter()

    async for event in _chat_service.start_conversation(
        request, tool_workspace_path=tool_workspace
    ):
        if isinstance(event, TextChunk):
            text = reference_filter.feed(markup_filter.feed(event.text or ""))
            if not text:
                continue
            chunk = {
                "id": completion_id,
                "object": "chat.completion.chunk",
                "created": int(time.time()),
                "model": model,
                "choices": [
                    {
                        "index": 0,
                        "delta": {"content": text},
                        "finish_reason": None,
                    }
                ],
            }
            yield f"data: {json.dumps(chunk)}\n\n"
        elif isinstance(event, ReasoningChunk):
            # Transparent passthrough as ``delta.reasoning_content`` — the
            # OpenAI-compat field used by GLM/Qwen/DeepSeek reasoning models.
            # Keeps the SSE channel consistent with the WS channel so reasoning
            # is not silently dropped here.
            chunk = {
                "id": completion_id,
                "object": "chat.completion.chunk",
                "created": int(time.time()),
                "model": model,
                "choices": [
                    {
                        "index": 0,
                        "delta": {"reasoning_content": event.reasoning},
                        "finish_reason": None,
                    }
                ],
            }
            yield f"data: {json.dumps(chunk)}\n\n"
        elif isinstance(event, Done):
            # 吐回过滤器滞留的尾巴：不推等于正文缺结尾（正文可能以路径字符
            # 或半截标记结束，被 holdback 扣住了）。
            tail = reference_filter.feed(markup_filter.flush()) + reference_filter.flush()
            if tail:
                tail_chunk = {
                    "id": completion_id,
                    "object": "chat.completion.chunk",
                    "created": int(time.time()),
                    "model": model,
                    "choices": [
                        {
                            "index": 0,
                            "delta": {"content": tail},
                            "finish_reason": None,
                        }
                    ],
                }
                yield f"data: {json.dumps(tail_chunk)}\n\n"
            final: dict[str, Any] = {
                "id": completion_id,
                "object": "chat.completion.chunk",
                "created": int(time.time()),
                "model": model,
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
            }
            if event.usage:
                final["usage"] = _format_openai_usage(event.usage)
            yield f"data: {json.dumps(final)}\n\n"
            break

    yield "data: [DONE]\n\n"


async def _complete_response(
    request: RunRequest, model: str, tool_workspace: Path
) -> dict[str, Any]:
    assert _chat_service is not None
    completion_id = f"chatcmpl-{secrets.token_hex(12)}"
    collected_text: list[str] = []
    collected_reasoning: list[str] = []
    usage: dict[str, int] = {}

    async for event in _chat_service.start_conversation(
        request, tool_workspace_path=tool_workspace
    ):
        if isinstance(event, TextChunk):
            collected_text.append(event.text)
        elif isinstance(event, ReasoningChunk):
            collected_reasoning.append(event.reasoning)
        elif isinstance(event, Done):
            usage = event.usage
            break

    message: dict[str, Any] = {
        "role": "assistant",
        # 与 Web 实时链路同源清洗：端点缺 tool-call parser 时模型会把原生工具
        # 调用标记（<|DSML|calls>…）当正文吐出来，这条通道也必须剥掉。
        "content": strip_reference_block(strip_noise("".join(collected_text))),
    }
    # Reasoning passthrough (non-stream path). Only attached when present so
    # non-reasoning models get the standard shape unchanged.
    reasoning_text = "".join(collected_reasoning)
    if reasoning_text:
        message["reasoning_content"] = reasoning_text

    return {
        "id": completion_id,
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": message,
                "finish_reason": "stop",
            }
        ],
        "usage": _format_openai_usage(usage),
    }


def _format_openai_usage(done_usage: dict[str, int]) -> dict[str, Any]:
    input_tokens = done_usage.get("input", 0)
    output_tokens = done_usage.get("output", 0)
    cache_read = done_usage.get("cache_read", 0)
    return {
        "prompt_tokens": input_tokens,
        "completion_tokens": output_tokens,
        "total_tokens": input_tokens + output_tokens,
        "prompt_tokens_details": {"cached_tokens": cache_read},
    }


@openai_router.get("/models")
async def list_models() -> dict[str, Any]:
    return {
        "object": "list",
        "data": [{"id": "prismclaw-default", "object": "model", "owned_by": "prismclaw"}],
    }
