"""溢出三形态在 loop 里的接线契约。

- error 形态走异常路径（context_overflow）→ 允许续跑一次。
- silent / filled 只能从**成功响应**的 usage + finish_reason 识别 → 压缩但
  绝不重发（这是它们与 error 的关键区别）。

这些测试从 `stream_llm` 入口注入真实 outcome，断言的是「压缩真的发生 /
没有发生」与「状态里没有重发指令」，不是 mock 调用次数。
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from prismclaw.engine.compression._autocompact_breaker import AutocompactBreaker
from prismclaw.engine.compression.zone_budget import resolve
from prismclaw.engine.execution.dispatch.pipeline import LLMStreamError, LLMStreamResult
from prismclaw.engine.execution.loop.stream import stream_llm
from prismclaw.engine.execution.query.pre_request_pipeline import PreparedTurn
from prismclaw.schema.agent.session import MessageEntry, SessionHeader
from prismclaw.schema.content.compaction import CompactResult
from prismclaw.schema.content.streaming import ErrorEvent
from prismclaw.schema.llm.types import LLMResponse, LLMUsage
from prismclaw.schema.session.cache_types import CompressionRuntimeState
from prismclaw.schema.session.types import CompactionEntry, SessionTree


def _tree() -> SessionTree:
    tree = SessionTree(header=SessionHeader(id="sess-1", workspace_id="ws", agent_id="ag"))
    for i in range(2):
        tree.append(
            MessageEntry(
                id=f"m{i}",
                parent_id=tree.leaf_id,
                role="user" if i == 0 else "assistant",
                content=f"消息 {i}",
            )
        )
    return tree


class _Compactor:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def compact(self, **kwargs) -> CompactResult:
        self.calls.append(kwargs)
        return CompactResult(
            ok=True,
            compacted=True,
            summary="<summary>压缩完成</summary>",
            first_kept_entry_id="m1",
            tokens_before=90_000,
            tokens_after=1_000,
        )


class _SessionStore:
    def __init__(self) -> None:
        self.events: list = []

    async def commit_events(self, events) -> None:
        self.events.extend(events)


class _Ports:
    async def notify_before_compaction(self, ctx) -> None:
        return None

    async def notify_after_compaction(self, ctx, result) -> None:
        return None

    async def invoke_compaction_hooks(self, *, event, ctx, payload=None):
        return None

    def build_compaction_context(self, **kwargs):
        return SimpleNamespace(**kwargs)


def _deps(compactor: _Compactor) -> SimpleNamespace:
    safety = SimpleNamespace(
        enable_soft_budget=False,
        soft_budget=None,
        enable_autocompact_breaker=True,
        max_consecutive_failures=3,
    )
    config = SimpleNamespace(
        context=SimpleNamespace(
            compaction=SimpleNamespace(
                safety=safety,
                model="fake-model",
                history=SimpleNamespace(min_interval_entries=0),
            )
        ),
        effective_model="fake-model",
    )
    return SimpleNamespace(
        context_compactor=compactor,
        session_store=_SessionStore(),
        config=config,
        autocompact_breaker=AutocompactBreaker(),
        ports=_Ports(),
    )


def _query_loop_state(messages: list[dict]) -> SimpleNamespace:
    message_set = SimpleNamespace(messages=messages, meta_messages=[])
    return SimpleNamespace(
        query_view=SimpleNamespace(
            messages_for_query=message_set,
            source_messages=SimpleNamespace(messages=messages),
        )
    )


def _runtime_and_state(compactor: _Compactor) -> tuple[SimpleNamespace, SimpleNamespace]:
    tree = _tree()
    messages = [
        {"role": entry.role, "content": entry.content}
        for entry in tree.get_branch()
        if isinstance(entry, MessageEntry)
    ]
    # 用真的 PreparedTurn：h / tools_wire 是它从 resolved_budget 派生的
    # property，SimpleNamespace 桩模拟不了 property，只会固化一个假契约。
    prepared = PreparedTurn(
        tools_for_llm=None,
        callable_tools=(),
        resolved_toolset=None,
        turn_state_delta=None,
        audit_trail=[],
        query_loop_state=_query_loop_state(messages),
        prompt_inputs=None,
        resolved_budget=resolve(window=100_000, max_output=8_192),
    )
    state = SimpleNamespace(
        prepared_turn=prepared,
        snapshot=SimpleNamespace(
            prompt_cache_runtime=None,
            compression_runtime=CompressionRuntimeState(),
        ),
        tree=tree,
        llm_outcome=None,
        llm_response=None,
        terminal_error=None,
        frame=SimpleNamespace(llm_start_monotonic=0.0),
        perf=SimpleNamespace(llm_calls=1),
        ledger=SimpleNamespace(
            total_input_tokens=0,
            total_output_tokens=0,
            total_cache_creation_tokens=0,
            total_cache_read_tokens=0,
        ),
    )
    rt = SimpleNamespace(
        run_state=SimpleNamespace(
            loop_state=SimpleNamespace(
                started_at=1.0,
                steps_spent=0,
                tool_calls_spent=0,
                tool_wrapup_step=-1,
            )
        ),
        run_started=1.0,
        run_deadline_s=240.0,
        effective_model="fake-model",
        abort_event=asyncio.Event(),
        budget_policy=SimpleNamespace(
            evaluate=lambda *_a, **_kw: SimpleNamespace(
                per_call_cap_s=0.0,
                last_turn=False,
                signals=(),
            )
        ),
        deps=_deps(compactor),
        request=SimpleNamespace(session_id="sess-1", workspace_id="ws", agent_id="ag"),
        tree=tree,
        traj_scope=None,
        overflow_recovered=False,
        terminal_messages={},
        iteration=1,
    )
    return rt, state


async def _drive(rt, state, outcome) -> None:
    """把 outcome 直接塞给 holder，跳过真实 provider 调用。"""
    import prismclaw.engine.execution.dispatch.pipeline as pipeline_module

    async def _fake_stream(_rt, _params, *, _outcome):
        _outcome.outcome = outcome
        if False:
            yield None

    original = pipeline_module.call_llm_stream_with_outcome
    pipeline_module.call_llm_stream_with_outcome = _fake_stream
    try:
        async for _event in stream_llm(rt, state):
            pass
    finally:
        pipeline_module.call_llm_stream_with_outcome = original


def _success(*, finish_reason: str, input_tokens: int, cache_read: int, output: int):
    response = LLMResponse(
        text="正常回复",
        tool_calls=[],
        usage=LLMUsage(
            input_tokens=input_tokens,
            output_tokens=output,
            cache_read_input_tokens=cache_read,
        ),
        finish_reason=finish_reason,
    )
    return LLMStreamResult(
        response=response,
        llm_end=1.0,
        metrics_snapshot=None,
        first_token_at=0.1,
    )


@pytest.mark.asyncio
async def test_silent_overflow_from_success_compacts_without_resend():
    """正常 stop，但 input+cache_read 越过窗口 → 压缩一次，不重发。

    cache_read 漏算会让 90k 的 input 看起来没超窗口，这个用例就是钉住这一条。
    """
    compactor = _Compactor()
    rt, state = _runtime_and_state(compactor)
    outcome = _success(finish_reason="stop", input_tokens=90_000, cache_read=10_100, output=200)

    await _drive(rt, state, outcome)

    assert len(compactor.calls) == 1, "silent 形态必须触发压缩"
    assert state.llm_outcome is outcome, "静默形态不允许重发（outcome 不得被换成 retry）"
    assert any(isinstance(entry, CompactionEntry) for entry in state.tree.get_branch())
    assert rt.overflow_recovered is False, "静默形态不占用 error 路径的一次性续跑位"


@pytest.mark.asyncio
async def test_filled_overflow_from_success_compacts_without_resend():
    """length + 输出 0 token + 输入贴近窗口 → 压缩一次，不重发。"""
    compactor = _Compactor()
    rt, state = _runtime_and_state(compactor)
    outcome = _success(finish_reason="length", input_tokens=99_500, cache_read=0, output=0)

    await _drive(rt, state, outcome)

    assert len(compactor.calls) == 1, "filled 形态必须触发压缩"
    assert state.llm_outcome is outcome, "filled 形态不允许重发"
    assert any(isinstance(entry, CompactionEntry) for entry in state.tree.get_branch())


@pytest.mark.asyncio
async def test_under_window_success_does_not_compact():
    """证据不足（未越窗）时什么都不做：既压缩也不改 outcome。"""
    compactor = _Compactor()
    rt, state = _runtime_and_state(compactor)
    outcome = _success(finish_reason="stop", input_tokens=50_000, cache_read=0, output=200)
    before = list(state.tree.order)

    await _drive(rt, state, outcome)

    assert compactor.calls == []
    assert list(state.tree.order) == before
    assert state.llm_outcome is outcome


@pytest.mark.asyncio
async def test_rate_limit_error_is_not_treated_as_overflow():
    """限流文案即使带 context_overflow 码、input 远超窗口，也不压缩、不续跑。"""
    compactor = _Compactor()
    rt, state = _runtime_and_state(compactor)
    error = LLMStreamError(
        error_event=ErrorEvent(
            error_code="context_overflow",
            message="Too many tokens, please wait",
        ),
    )
    before = list(state.tree.order)

    await _drive(rt, state, error)

    assert compactor.calls == [], "限流不是溢出，压缩解决不了还会白烧一次摘要调用"
    assert list(state.tree.order) == before
