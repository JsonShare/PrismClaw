from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from prismclaw.engine.execution.dispatch.pipeline import (
    LLMStreamError,
    PipelineParams,
    _OutcomeHolder,
    call_llm_stream_with_outcome,
)
from prismclaw.engine.execution.loop.stream import stream_llm
from prismclaw.schema.content.streaming import ErrorEvent, TextChunk


class _TimedOutStream:
    def __aiter__(self):
        return self

    async def __anext__(self):
        raise TimeoutError("simulated 240s provider timeout")


class _LLM:
    def stream(self, **_kwargs):
        async def chunks():
            yield SimpleNamespace(
                text_delta="已经写出的部分正文",
                reasoning_delta=None,
                tool_call_deltas=None,
                finish_reason=None,
                usage=None,
            )
            await asyncio.sleep(3600)

        return chunks()


def _pipeline_rt(llm) -> SimpleNamespace:
    return SimpleNamespace(
        deps=SimpleNamespace(
            llm=llm,
            config=SimpleNamespace(timeouts=SimpleNamespace(idle_seconds=1)),
        ),
        request=SimpleNamespace(session_id="s"),
        tree=SimpleNamespace(order=[]),
        snapshot=SimpleNamespace(prompt_cache_runtime=None),
        iteration=0,
    )


def _params(**overrides) -> PipelineParams:
    values = dict(
        prepared_turn=SimpleNamespace(
            preflight=SimpleNamespace(packed_request=object()),
            tools_for_llm=None,
        ),
        effective_model="test-model",
        remaining_run=240.0,
        run_deadline_s=240.0,
        run_started=0.0,
        traj_turn_counter=0,
        iteration_pre_advance=0,
        abort_event=asyncio.Event(),
        max_idle_retries=0,
        cap_s=0.01,
        is_last_turn=True,
    )
    values.update(overrides)
    return PipelineParams(**values)


def test_timeout_preserves_received_text_on_error_outcome(monkeypatch) -> None:
    import prismclaw.engine.execution.dispatch.pipeline as pipeline_module

    async def _no_failure_audit(**_kwargs):
        return None

    monkeypatch.setattr(pipeline_module, "_publish_llm_failure", _no_failure_audit)
    rt = _pipeline_rt(_LLM())
    holder = _OutcomeHolder()

    async def _collect():
        return [
            event
            async for event in call_llm_stream_with_outcome(
                rt, _params(), _outcome=holder
            )
        ]

    events = asyncio.run(_collect())

    assert any(isinstance(event, TextChunk) and event.text for event in events)
    assert isinstance(holder.outcome, LLMStreamError)
    assert holder.outcome.error_event.error_code == "budget_timeout"
    assert holder.outcome.partial_text == "已经写出的部分正文"


def test_expired_parent_remaining_still_times_out_a_hanging_stream(monkeypatch) -> None:
    import time

    import prismclaw.engine.execution.dispatch.pipeline as pipeline_module

    async def _no_failure_audit(**_kwargs):
        return None

    monkeypatch.setattr(pipeline_module, "_publish_llm_failure", _no_failure_audit)

    class _HangingLLM:
        def stream(self, **_kwargs):
            async def _chunks():
                await asyncio.sleep(3600)
                yield None

            return _chunks()

    holder = _OutcomeHolder()
    params = _params(
        remaining_run=-1.0,
        run_started=time.time(),
        run_deadline_s=240.0,
        cap_s=0.0,
    )

    async def _collect():
        return [
            event
            async for event in call_llm_stream_with_outcome(
                _pipeline_rt(_HangingLLM()), params, _outcome=holder
            )
        ]

    asyncio.run(_collect())

    assert isinstance(holder.outcome, LLMStreamError)
    assert holder.outcome.error_event.error_code == "budget_timeout"


def test_stream_error_persists_one_incomplete_partial_message_before_terminal() -> None:
    appended = []
    terminated = []

    async def _append(_deps, _tree, entry):
        appended.append(entry)

    async def _terminate(_rt, _state, code, **kwargs):
        terminated.append((code, kwargs))
        _state.terminal_error = ErrorEvent(error_code=code, message="terminal")

    outcome = LLMStreamError(
        error_event=ErrorEvent(error_code="timeout", message="provider timeout"),
        partial_text="未完成草稿",
        phase="generating",
    )
    state = SimpleNamespace(
        prepared_turn=SimpleNamespace(preflight=None),
        llm_outcome=None,
        terminal_error=None,
        frame=SimpleNamespace(llm_start_monotonic=0.0),
        perf=SimpleNamespace(llm_calls=1),
        ledger=SimpleNamespace(),
    )
    loop_state = SimpleNamespace(
        started_at=1.0,
        steps_spent=0,
        tool_calls_spent=0,
        tool_wrapup_step=-1,
    )
    rt = SimpleNamespace(
        run_state=SimpleNamespace(loop_state=loop_state),
        run_started=1.0,
        run_deadline_s=240.0,
        effective_model="test-model",
        abort_event=asyncio.Event(),
        budget_policy=SimpleNamespace(
            evaluate=lambda *_a, **_kw: SimpleNamespace(
                per_call_cap_s=0.0,
                last_turn=True,
                signals=(),
            )
        ),
        request=SimpleNamespace(session_id="s"),
        traj_scope=None,
        overflow_recovered=False,
        terminal_messages={"timeout": "timeout"},
        deps=SimpleNamespace(),
        tree=SimpleNamespace(entries={}, leaf_id="leaf"),
        iteration=1,
    )

    import prismclaw.engine.execution.dispatch.response_handling as response_module
    import prismclaw.engine.execution.loop.terminal as terminal_module

    original_append = response_module.append_assistant_response
    original_terminate = terminal_module.terminate

    async def _append_response(**kwargs):
        from prismclaw.schema.agent.session import MessageEntry

        entry = MessageEntry(
            id="partial-1",
            parent_id="leaf",
            timestamp="2026-12-10T00:00:00Z",
            role="assistant",
            content=kwargs["text"],
            metadata=kwargs["metadata"],
        )
        await _append(kwargs["deps"], kwargs["tree"], entry)
        return entry

    response_module.append_assistant_response = _append_response
    terminal_module.terminate = _terminate
    try:
        async def _collect():
            return [event async for event in stream_llm(rt, state)]

        # 让 holder 直接收到预置错误，避免本测试再跑一次 LLM。
        import prismclaw.engine.execution.dispatch.pipeline as pipeline_module

        async def _fake_stream(_rt, _params, *, _outcome):
            _outcome.outcome = outcome
            if False:
                yield None

        original_call = pipeline_module.call_llm_stream_with_outcome
        pipeline_module.call_llm_stream_with_outcome = _fake_stream
        try:
            asyncio.run(_collect())
        finally:
            pipeline_module.call_llm_stream_with_outcome = original_call
    finally:
        response_module.append_assistant_response = original_append
        terminal_module.terminate = original_terminate

    assert len(appended) == 1
    assert appended[0].content == "未完成草稿"
    assert appended[0].metadata["complete"] is False
    assert appended[0].metadata["interrupted"] is True
    assert appended[0].metadata["phase"] == "generating"
    assert appended[0].metadata["status"] == "partial"
    assert appended[0].metadata["timeout_source"] == "provider_or_idle"
    assert appended[0].metadata["terminal_reason"] == "timeout"
    assert len(terminated) == 1
    assert terminated[0][0] == "timeout"


def test_hard_cancellation_persists_partial_and_propagates_cancel() -> None:
    from prismclaw.engine.execution.loop import stream as stream_module

    appended = []

    async def _fake_persist(_rt, outcome):
        appended.append(outcome.partial_text)

    rt = SimpleNamespace(
        run_started=1.0,
        run_deadline_s=240.0,
        run_state=SimpleNamespace(
            loop_state=SimpleNamespace(
                started_at=1.0,
                steps_spent=0,
                tool_calls_spent=0,
                tool_wrapup_step=-1,
            )
        ),
        terminated_by=None,
        effective_model="m",
        request=SimpleNamespace(session_id="s"),
        traj_scope=None,
        abort_event=asyncio.Event(),
        budget_policy=SimpleNamespace(
            evaluate=lambda *_a, **_kw: SimpleNamespace(
                per_call_cap_s=0.0,
                last_turn=True,
                signals=(),
                wrapping=False,
            )
        ),
        deps=SimpleNamespace(config=SimpleNamespace(context=None)),
        overflow_recovered=False,
    )
    state = SimpleNamespace(
        llm_outcome=None,
        prepared_turn=SimpleNamespace(preflight=None),
        frame=SimpleNamespace(llm_start_monotonic=0.0),
        perf=SimpleNamespace(llm_calls=0),
    )

    class _CancelStream:
        def __aiter__(self):
            return self

        async def __anext__(self):
            raise asyncio.CancelledError

    async def _fake_pipeline(_rt, _params, *, _outcome):
        _outcome.outcome = LLMStreamError(
            error_event=ErrorEvent(error_code="cancelled", message="cancelled"),
            partial_text="取消前正文",
        )
        async for event in _CancelStream():
            yield event

    # stream_llm 在函数内 import，替换源模块符号即可拦截。
    import prismclaw.engine.execution.dispatch.pipeline as pipeline_module

    original = pipeline_module.call_llm_stream_with_outcome
    pipeline_module.call_llm_stream_with_outcome = _fake_pipeline
    original_persist = stream_module._persist_partial_text
    stream_module._persist_partial_text = _fake_persist
    try:
        async def _run():
            with pytest.raises(asyncio.CancelledError):
                async for _event in stream_llm(rt, state):
                    pass

        asyncio.run(_run())
    finally:
        pipeline_module.call_llm_stream_with_outcome = original
        stream_module._persist_partial_text = original_persist

    assert appended == ["取消前正文"]
    assert rt.terminated_by.value == "aborted"
