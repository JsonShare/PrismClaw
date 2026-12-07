"""步骤 4 重构护栏：无工具回合的单一状态源、预算终态与阶段答复。

覆盖四条新契约：

* 重试计数只在 ``RunState.retry_state`` 一处，``LoopRuntime`` 不再持有副本；
* ``finalization_hint`` 是 ``LoopEvent`` 内部字段，内核据此复用既有
  ``BUDGET_TOOL_CALLS`` 终态码，无需契约；
* 阶段答复只用机械事实拼装：路径折叠、事实值 L3 脱敏、空输入仍非空；
* 工具冻结（``tool:name`` → ``tool__name``）驱动 hint 分支，终态不落
  Done、不做完成 mutation，模型答复原文不进结构化日志。
"""

from __future__ import annotations

import logging
from dataclasses import fields
from pathlib import Path
from types import SimpleNamespace

import pytest

from prismclaw.engine.compression.fact_sheet import save_fact_sheet
from prismclaw.engine.execution.checkpoint.models import (
    LoopState,
    RetryState,
    RunState,
)
from prismclaw.engine.execution.checkpoint.state_machine import RunStateMachine
from prismclaw.engine.execution.control.artifacts import ArtifactScanner
from prismclaw.engine.execution.control.budget import BudgetConfig, BudgetPolicy
from prismclaw.engine.execution.control.completion import CompletionReviewer
from prismclaw.engine.execution.control.kernel import (
    CompletionKernel,
    CompletionState,
    LoopEvent,
    RecoveryPolicy,
    TerminalReason,
)
from prismclaw.engine.execution.loop.runtime import LoopRuntime
from prismclaw.engine.execution.state.governance import (
    build_partial_answer,
    evaluate_no_tool_governance,
)
from prismclaw.engine.state.tool_loop_state import ToolLoopState
from prismclaw.engine.task_profile.service import TaskResponsePolicy
from prismclaw.engine.toolkit.registry.registry import ToolRegistry
from prismclaw.schema.agent.session import SessionHeader
from prismclaw.schema.agent.task_runtime import EvidenceRecord
from prismclaw.schema.session.types import SessionTree

# ---------------------------------------------------------------------------
# 测试夹具
# ---------------------------------------------------------------------------

_SENTINEL = "SENTINEL_MODEL_BODY_MUST_NOT_LEAK_INTO_LOGS"
# 纯 DSML 回合：剥掉标记后没有可见正文 → classification=tool_markup（可重试类）
_DSML_WITH_SENTINEL = (
    "<|DSML|tool_calls>\n"
    '<|DSML|invoke name="bash">\n'
    f'<|DSML|parameter name="command">{_SENTINEL}</|DSML|parameter>\n'
    "</|DSML|invoke>\n"
    "</|DSML|tool_calls>"
)


def _tree() -> SessionTree:
    return SessionTree(header=SessionHeader(id="s1", workspace_id="w", agent_id="a"))


def _kernel(root: Path) -> CompletionKernel:
    """无契约 + 预算不限：确保 hint 分支的 TERMINATE 不是预算/契约误判。"""
    return CompletionKernel(
        state=CompletionState(contract=None),
        reviewer=CompletionReviewer(ArtifactScanner(root)),
        budget=BudgetPolicy(BudgetConfig(max_steps=None)),
        loop_state=LoopState(steps_spent=0),
        recovery=RecoveryPolicy(limit=3),
    )


# ---------------------------------------------------------------------------
# 1. 状态源唯一化：重试计数只在 RunState
# ---------------------------------------------------------------------------


def test_reset_retry_state_clears_all_three_counters() -> None:
    old = RetryState(reasoning=3, empty=2, tool_markup=1)
    state = RunState(session_id="s1", retry_state=old)

    state.reset_retry_state()

    assert state.retry_state.model_dump() == {
        "reasoning": 0,
        "empty": 0,
        "tool_markup": 0,
    }
    # 用新对象整体替换，不留旧引用
    assert state.retry_state is not old


def test_loop_runtime_has_no_retry_counts_copy() -> None:
    field_names = {f.name for f in fields(LoopRuntime)}
    assert "retry_counts" not in field_names
    rt = LoopRuntime(deps=None, request=None)
    assert not hasattr(rt, "retry_counts")


def test_retry_counts_only_live_in_state_machine() -> None:
    """状态机的读写视图都指向同一份 RunState，不再有第二套计数器。"""
    state = RunState(session_id="s1")
    machine = RunStateMachine(state)
    assert machine.retry_counts_view() == {"reasoning": 0, "empty": 0, "tool_markup": 0}

    machine.record_retry("tool_markup")
    machine.record_retry("empty")
    assert machine.retry_counts_view() == {"reasoning": 0, "empty": 1, "tool_markup": 1}
    assert state.retry_state.tool_markup == 1

    state.reset_retry_state()
    assert machine.retry_counts_view() == {"reasoning": 0, "empty": 0, "tool_markup": 0}


# ---------------------------------------------------------------------------
# 2. 内核裁决：finalization_hint 直接落既有预算终态
# ---------------------------------------------------------------------------


def test_finalization_hint_terminates_with_budget_tool_calls_without_contract(
    tmp_path: Path,
) -> None:
    kernel = _kernel(tmp_path)
    assert kernel.state.contract is None

    decision = kernel.decide(
        LoopEvent(site="preflight", iteration=0, finalization_hint="budget_exhausted")
    )

    assert (decision.verdict, decision.code) == (
        "TERMINATE",
        TerminalReason.BUDGET_TOOL_CALLS,
    )
    assert decision.code == "budget_tool_calls"
    assert decision.should_continue is False


# ---------------------------------------------------------------------------
# 3. 阶段答复：纯机械事实，非空 / 路径折叠 / L3 脱敏
# ---------------------------------------------------------------------------


def test_build_partial_answer_is_nonempty_for_empty_inputs() -> None:
    out = build_partial_answer(tree=_tree(), evidence_ledger=[], task_id="t1")

    assert out.strip()
    assert "阶段性结论" in out
    assert "尚无已记录的工具调用" in out
    assert "暂无已确认事实" in out


def test_build_partial_answer_folds_evidence_paths() -> None:
    host_path = "/home/alice/sessions/s1/outbox/report.md"
    evidence = EvidenceRecord(
        evidence_id="e1",
        task_id="t1",
        tool_name="write_file",
        status="ok",
        wrote_paths=[host_path],
    )

    out = build_partial_answer(tree=_tree(), evidence_ledger=[evidence], task_id="t1")

    # 只暴露模型可见的虚拟路径，宿主绝对路径不得泄漏
    assert "outbox/report.md" in out
    assert host_path not in out
    assert "/home/alice" not in out
    assert "write_file" in out


def test_build_partial_answer_sanitizes_fact_values_at_l3() -> None:
    tree = _tree()
    save_fact_sheet(tree, {"patient_contact": "alice@example.com", "status": "已确认"})

    out = build_partial_answer(tree=tree, evidence_ledger=[], task_id="t1")

    assert "[PHI_REDACTED_EMAIL]" in out
    assert "alice@example.com" not in out
    assert "已确认" in out  # 非 PHI 事实保留


# ---------------------------------------------------------------------------
# 4. 工具冻结判定：tool:name → tool__name 归一化
# ---------------------------------------------------------------------------


def test_frozen_tool_name_normalization_matches_llm_schema_name() -> None:
    llm_name = ToolRegistry.to_llm_name("ns:write")
    assert llm_name == "ns__write"

    tools_for_llm = [
        {"type": "function", "function": {"name": llm_name, "parameters": {}}},
    ]
    visible = {
        tool["function"]["name"]
        for tool in tools_for_llm
        if isinstance(tool, dict) and tool.get("function")
    }
    frozen = {ToolRegistry.to_llm_name(name) for name in ("ns:write",)}
    assert visible & frozen
    assert not (visible - frozen)  # 全部冻结 → tools_available=False


# ---------------------------------------------------------------------------
# 5. 终态语义 + 结构化日志：集成路径（stub 掉落盘，不伪造裁决）
# ---------------------------------------------------------------------------


async def test_governance_budget_hint_terminal_semantics(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    tmp_path: Path,
) -> None:
    """真实治理路径：冻结工具 + 纯 DSML 回合 → 预算终态，不落 Done。

    只 stub 会话落盘回调（``_append``），裁决、hint 计算、阶段答复拼装全部
    走生产代码，避免用假返回值自证。
    """
    from prismclaw.engine.execution.loop import tree_writer

    appended: list[object] = []

    async def _capture_append(deps: object, tree: object, entry: object) -> None:
        appended.append(entry)

    monkeypatch.setattr(tree_writer, "_append", _capture_append)

    state = RunState(session_id="s1")
    machine = RunStateMachine(state)
    response_policy = TaskResponsePolicy(
        reasoning_retry_limit=2,
        empty_retry_limit=1,
        tool_markup_retry_limit=1,
    )
    # OpenAI function schema 暴露 ns__write，冻结面存原名 ns:write
    tools_for_llm = [
        {
            "type": "function",
            "function": {"name": "ns__write", "parameters": {}},
        }
    ]
    prepared_turn = SimpleNamespace(
        tools_for_llm=tools_for_llm,
        query_loop_state=SimpleNamespace(
            query_view=SimpleNamespace(source_messages=SimpleNamespace(messages=[]))
        ),
    )
    rt = LoopRuntime(
        deps=SimpleNamespace(
            config=SimpleNamespace(
                retry=SimpleNamespace(reasoning_only_limit=2, empty_response_limit=1)
            )
        ),
        request=SimpleNamespace(session_id="s1", task_id="t1"),
        state_machine=machine,
        tool_loop_state=ToolLoopState(frozen_tools={"ns:write"}),
        run_state=state,
        task_runtime=SimpleNamespace(task_id="t1"),
        tree=_tree(),
        evidence_ledger=[],
        tool_ctx=SimpleNamespace(goal_block_intent=None),
    )

    with caplog.at_level(logging.INFO):
        result = await evaluate_no_tool_governance(
            rt,
            response=SimpleNamespace(text=_DSML_WITH_SENTINEL, tool_calls=[]),
            event=LoopEvent(site="preflight", iteration=0, is_stop=True),
            kernel=_kernel(tmp_path),
            response_policy=response_policy,
            prepared_turn=prepared_turn,
            total_input_tokens=0,
            total_output_tokens=0,
            total_cache_creation_tokens=0,
            total_cache_read_tokens=0,
        )

    # 终态语义：预算终态码 + 非空阶段正文，不落 Done、不产生完成 mutation
    assert result.decision.verdict == "TERMINATE"
    assert result.decision.code == TerminalReason.BUDGET_TOOL_CALLS
    assert result.done_event is None
    assert result.terminated_by == TerminalReason.BUDGET_TOOL_CALLS
    assert result.terminal_code == TerminalReason.BUDGET_TOOL_CALLS
    assert result.terminal_message and result.terminal_message.strip()
    assert "阶段性结论" in result.terminal_message

    # 非空 assistant 正文被显式落树（不是模型原文，也不是空消息）
    assert len(appended) == 1
    entry = appended[0]
    assert getattr(entry, "role", None) == "assistant"
    assert getattr(entry, "content", "") == result.terminal_message
    assert _SENTINEL not in entry.content

    # 结构化日志：冻结判定可观测，但模型答复原文绝不出现
    assert "tools_available=False" in caplog.text
    assert "finalization_hint=budget_exhausted" in caplog.text
    assert _SENTINEL not in caplog.text
