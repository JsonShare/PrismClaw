"""ProviderRequestAdapter：上下文传输只有两条路径。

有 ``context_payload`` 时渲染为尾部 ``<system-context>`` 消息；无 payload 的
辅助调用直接发送，不进入桥接。
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from prismclaw.engine.services.llm import client as llm_client
from prismclaw.engine.services.llm.client import LiteLLMClient, ProviderRequestAdapter
from prismclaw.schema.llm.provider_types import ModelEntry, ProviderConfig


def _request(context_payload: dict | None) -> SimpleNamespace:
    return SimpleNamespace(
        messages=[{"role": "user", "content": "hi"}],
        system="sys",
        context_payload=context_payload,
    )


def test_without_payload_skips_bridge() -> None:
    prepared = ProviderRequestAdapter().adapt(
        request=_request(None),
        llm_provider="openai",
        prompt_cache_runtime=None,
    )
    assert [m["role"] for m in prepared.messages] == ["system", "user"]
    assert "<system-context>" not in str(prepared.messages)


def test_payload_is_appended_as_system_context() -> None:
    prepared = ProviderRequestAdapter().adapt(
        request=_request({"blocks": [{"kind": "runtime_context", "content": "t"}]}),
        llm_provider="openai",
        prompt_cache_runtime=None,
    )
    last = prepared.messages[-1]
    assert last["role"] == "user"
    assert "<system-context>" in last["content"][0]["text"]
    assert not hasattr(prepared, "extensions")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ({}, None),
        ({"enable_thinking": True}, True),
        ({"enable_thinking": False}, False),
        ({"disable_thinking": True}, False),
        ({"disable_thinking": False}, None),
    ],
)
def test_model_entry_enable_thinking_semantics(raw: dict, expected: bool | None) -> None:
    entry = ModelEntry.model_validate(raw)

    assert entry.enable_thinking is expected


def test_model_entry_rejects_simultaneous_thinking_keys() -> None:
    with pytest.raises(ValueError, match="enable_thinking"):
        ModelEntry.model_validate({"enable_thinking": True, "disable_thinking": True})


class _EmptyStream:
    def __aiter__(self) -> _EmptyStream:
        return self

    async def __anext__(self) -> None:
        raise StopAsyncIteration


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ({}, None),
        ({"enable_thinking": True}, True),
        ({"enable_thinking": False}, False),
        ({"disable_thinking": True}, False),
        ({"disable_thinking": False}, None),
    ],
)
def test_stream_sends_configured_enable_thinking(
    monkeypatch: pytest.MonkeyPatch, raw: dict[str, Any], expected: bool | None
) -> None:
    import litellm

    captured: dict[str, Any] = {}

    async def fake_acompletion(**kwargs: object) -> _EmptyStream:
        captured.update(kwargs)
        return _EmptyStream()

    monkeypatch.setattr(litellm, "acompletion", fake_acompletion)
    monkeypatch.setattr(llm_client, "_estimate_input_tokens", lambda *_args: 1)

    model = "thinking-model"
    provider = ProviderConfig(
        base_url="http://llm.test/v1",
        llm_provider="openai",
        models={model: ModelEntry.model_validate(raw)},
    )
    llm = LiteLLMClient(
        default_model=model,
        providers={"test": provider},
        default_provider="test",
    )
    request = _request(None)
    request.max_output_tokens = 128

    async def run() -> None:
        async for _chunk in llm.stream(request=request):
            pass

    asyncio.run(run())

    if expected is None:
        assert "chat_template_kwargs" not in captured
    else:
        assert captured["chat_template_kwargs"] == {"enable_thinking": expected}
