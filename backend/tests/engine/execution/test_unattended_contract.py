"""无人值守执行的接线契约测试。

无人值守不是一个执行模式，只是每个 run 的一个事实（``RunRequest.unattended``）。
它落在三处、缺一即可静默退化，而退化后表现都是「任务永不完成」这类难以
从日志看出的故障，所以这里直接对**真实源码**做结构断言，而不是复刻一份逻辑：

1. ``preparer``：tool_ctx.headless 必须由 ``request.unattended`` 参与决定。
   少这一项，定时任务仍向模型宣传 AskUserQuestion，模型一调就挂在 clarify
   通道无限等待。
2. ``turn_preparation``：行为契约文案（``_UNATTENDED_NOTES``）只在无人值守时
   注入。摘除交互工具只保证模型「不能」提问，契约才让它「不想」提问。
3. ``chat_auth``：交互式入口（chat.send）永远不得置位——「有没有人回答」是
   每次 run 的事实，不能从渠道推断，更不能被客户端协议影响。

前若干条是同步用例：对**源码结构**的断言（防止接线被重构悄悄抹掉）。后两条
是 async 用例，用真实 ``RunPreparer`` 跑出两种情形（无人值守 / 有人值守），
锁住「无人值守摘除交互面、有人值守保留交互面」这对对称性——只测其中一边，
都会把「无条件摘除交互工具」当成通过。
"""

from __future__ import annotations

import ast
import json
from dataclasses import fields
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from prismclaw.engine.execution.query.turn_preparation import _UNATTENDED_NOTES
from prismclaw.schema.agent.task_runtime import PreflightProbeResult
from prismclaw.schema.agent.task_types import TaskSpec
from prismclaw.schema.agent.types import RunRequest

_SRC_ROOT = Path(__file__).resolve().parents[3] / "src/prismclaw"


def _parse(rel_path: str) -> ast.Module:
    return ast.parse(
        (_SRC_ROOT / rel_path).read_text(encoding="utf-8"),
        filename=rel_path,
    )


def _kwarg_values(module: ast.Module, kwarg: str) -> list[str]:
    """收集所有 Call 上名为 ``kwarg`` 的实参源码文本。"""
    return [
        ast.unparse(keyword.value)
        for node in ast.walk(module)
        if isinstance(node, ast.Call)
        for keyword in node.keywords
        if keyword.arg == kwarg
    ]


def test_tool_context_headless_derives_from_unattended() -> None:
    """定时任务有会话队列但无人值守，必须靠 request.unattended 进入无头分支。"""
    module = _parse("engine/execution/loop/preparer.py")
    values = _kwarg_values(module, "headless")
    assert values, "preparer 中找不到 headless 实参——tool_ctx 构造方式变了"
    assert any("request.unattended" in value for value in values), (
        f"headless 未参与无人值守判定：定时任务会重新向模型宣传交互工具。实际实参：{values}"
    )


def test_prompt_contract_only_injected_when_unattended() -> None:
    """行为契约只在无人值守时进入 runtime_strategy_notes。"""
    module = _parse("engine/execution/query/turn_preparation.py")
    values = _kwarg_values(module, "runtime_strategy_notes")
    assert values, "turn_preparation 中找不到 runtime_strategy_notes 组装——提示词结构变了"
    assert any("_UNATTENDED_NOTES" in value and "unattended" in value for value in values), (
        f"行为契约未受 unattended 守卫：有人值守的对话也会收到「不要提问」指令。实际组装：{values}"
    )


def test_contract_notes_cover_the_four_obligations() -> None:
    """契约文案本身要覆盖四项义务，否则模型只会「不问」而不会「交底」。"""
    joined = "".join(_UNATTENDED_NOTES)
    for obligation in ("无人值守", "不要向用户提问", "最优推荐", "假设", "确认"):
        assert obligation in joined, f"契约文案缺少「{obligation}」"


def test_interactive_entry_never_marks_run_unattended() -> None:
    """chat.send 是有人值守入口，不得被置位为无人值守。"""
    module = _parse("app/web/chat/chat_auth.py")
    calls = [
        node
        for node in ast.walk(module)
        if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "_run_chat"
    ]
    assert calls, "chat_auth 中找不到 _run_chat 调用——WS 主链路入口变了"
    for call in calls:
        assert not any(keyword.arg == "unattended" for keyword in call.keywords), (
            "交互式入口给 _run_chat 传了 unattended：会把用户在场的一次对话降级为无人值守。"
        )


def test_http_entry_is_always_unattended() -> None:
    """OpenAI 兼容端点的调用方只能等一个响应体，无法回答澄清。

    该端点不填 conversation_id —— 澄清/确认根本没有可投递的通道。不置位
    ``unattended`` 时，模型一提问就会挂住整个 HTTP 请求直到客户端超时。
    """
    module = _parse("app/web/routers/openai_compat.py")
    calls = [
        node
        for node in ast.walk(module)
        if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "RunRequest"
    ]
    assert calls, "openai_compat 中找不到 RunRequest 构造——HTTP 入口变了"
    for call in calls:
        keywords = {keyword.arg: keyword.value for keyword in call.keywords}
        assert "unattended" in keywords, "HTTP 入口未置位 unattended：模型提问会挂死请求"
        flag = keywords["unattended"]
        assert isinstance(flag, ast.Constant) and flag.value is True


def test_run_request_unattended_defaults_to_false() -> None:
    """字段默认值必须是「有人值守」：任何漏传的路径都不能变成无人值守。"""
    by_name = {field.name: field for field in fields(RunRequest)}
    assert "unattended" in by_name, "RunRequest 缺少 unattended 字段"
    assert by_name["unattended"].default is False


# ---------------------------------------------------------------------------
# 行为断言：真实 RunPreparer 走一遍，锁住「无人值守 / 有人值守」的对称性
# ---------------------------------------------------------------------------


async def _prepare_run(tmp_path, monkeypatch, *, unattended: bool) -> dict:
    """用真实 RunPreparer 准备一次 run，返回可断言的事实。

    ``build_initial_task_spec`` 是**外部决策**，由桩固定——被测的是「出勤如何
    影响工具面与任务状态」，不是预检算法；``_persist_decision_ledger_event``
    只记录调用，断言账本留痕而不落库。

    会话队列用**非 None** 的桩：定时任务的真实形态是「有队列、没人」。
    传 None 会让 ``headless`` 恒为 True，测不出 ``unattended`` 的接线。
    """
    import prismclaw.engine.execution.loop.preparer as preparer_module
    import prismclaw.engine.execution.state.streaming as streaming_module
    from prismclaw.engine.execution.capabilities.catalog import RuntimeCatalog
    from prismclaw.engine.execution.loop.deps import AgentRunnerDeps
    from prismclaw.engine.execution.loop.preparer import RunPreparer
    from prismclaw.engine.toolkit.registry.registry import ToolRegistry
    from prismclaw.schema.agent.task_types import TaskSpec
    from prismclaw.schema.session.types import SessionHeader, SessionTree
    from tests.engine.session_store import FakeRedisSessionStore

    store = FakeRedisSessionStore()
    await store.save_header(
        SessionTree(
            header=SessionHeader(
                id="session-unattended",
                workspace_id="workspace",
                agent_id="main",
            )
        )
    )
    deps = AgentRunnerDeps(
        llm=SimpleNamespace(default_model="stub-model"),
        tools=ToolRegistry(),
        session_store=store,
        capability_catalog=RuntimeCatalog(),
    )
    deps.session_queue = SimpleNamespace()  # 有队列

    async def _fixed_spec(**kwargs) -> TaskSpec:
        return TaskSpec(
            task_id="task-unattended",
            session_id=kwargs["session_id"],
            goal="整理今日AI新闻",
            preflight_probe=PreflightProbeResult(
                probe_id="probe-unattended",
                summary="",
            ),
            attachment_refs=[],
            designated_skills=[],
            review_contract=None,
        )

    recorded: list[Any] = []

    async def _record(_deps, _tree, *, event) -> None:
        recorded.append(event)

    monkeypatch.setattr(streaming_module, "build_initial_task_spec", _fixed_spec)
    monkeypatch.setattr(preparer_module, "_persist_decision_ledger_event", _record)

    request = RunRequest(
        session_id="session-unattended",
        workspace_id="workspace",
        agent_id="main",
        user_message="整理今日AI新闻",
        request_id="run-unattended",
        sandbox_policy=SimpleNamespace(tier="standard"),
        unattended=unattended,
    )
    prepared = await RunPreparer(
        request,
        deps,
        tool_workspace_path=tmp_path,
    ).prepare()

    # EarlyExit 把运行时挂在 .runtime 上，LoopRuntime 就是它自己。
    runtime = getattr(prepared, "runtime", prepared)
    return {
        "outcome": type(prepared).__name__,
        "state": getattr(getattr(runtime, "task_runtime", None), "state", None),
        "headless": getattr(getattr(runtime, "tool_ctx", None), "headless", None),
        "ledger": [event.event_type for event in recorded],
        "events": recorded,
    }


async def test_unattended_run_is_headless_and_executes(tmp_path, monkeypatch) -> None:
    """无人值守：一路走到执行，且交互工具被摘除。

    风险确认门（原「等待态」来源之一）已删除，这里锁住剩下的硬约束：无人值守
    run 不得停在任何等待态，且模型拿不到 AskUserQuestion。
    """
    result = await _prepare_run(tmp_path, monkeypatch, unattended=True)

    assert result["outcome"] == "LoopRuntime", "无人值守跑出了 EarlyExit：链路仍会停下等人"
    assert result["state"] == "executing"
    assert result["headless"] is True, "交互工具未被摘除：模型仍可发起无人应答的提问"


async def test_attended_run_keeps_interactive_surface(tmp_path, monkeypatch) -> None:
    """有人值守是基线：工具面照常，状态直接执行——零回归。"""
    result = await _prepare_run(tmp_path, monkeypatch, unattended=False)

    assert result["outcome"] == "LoopRuntime"
    assert result["state"] == "executing"
    assert result["headless"] is False, "有人在场却摘除了交互工具，用户无法被提问"


@pytest.mark.parametrize(
    ("user_message", "designated_skills"),
    [
        ("review", ["review-skill"]),
        ("/review-skill review", []),
    ],
)
async def test_active_snapshot_is_not_published_before_final_task_spec(
    tmp_path, monkeypatch, user_message: str, designated_skills: list[str]
) -> None:
    import prismclaw.engine.execution.loop.preparer as preparer_module
    import prismclaw.engine.execution.state.streaming as streaming_module
    from prismclaw.engine.execution.capabilities.catalog import RuntimeCatalog, SkillCatalogEntry
    from prismclaw.engine.execution.checkpoint.persistence import (
        load_run_snapshot_from_branch,
    )
    from prismclaw.engine.execution.loop.deps import AgentRunnerDeps
    from prismclaw.engine.execution.loop.ownership import _restore_task_spec_from_tree
    from prismclaw.engine.execution.loop.preparer import RunPreparer
    from prismclaw.engine.execution.skills.runtime import SkillRuntime
    from prismclaw.engine.toolkit.registry.registry import ToolRegistry
    from prismclaw.runtime.skills.parser import parse_skill_file
    from prismclaw.schema.agent.task_types import TaskSpec
    from prismclaw.schema.services.skills import SkillIdentity
    from prismclaw.schema.session.types import SessionHeader, SessionTree
    from tests.engine.session_store import FakeRedisSessionStore

    store = FakeRedisSessionStore()
    sid = "session-spec-commit"
    await store.save_header(
        SessionTree(header=SessionHeader(id=sid, workspace_id="workspace", agent_id="main"))
    )
    skill_dir = tmp_path / "review-skill"
    skill_dir.mkdir()
    skill_file = skill_dir / "SKILL.md"
    skill_file.write_text(
        "---\n"
        "name: review-skill\n"
        "description: review\n"
        "allowed_tools: [submit_document_review]\n"
        "---\n",
        encoding="utf-8",
    )
    (skill_dir / "review_profile.json").write_text(
        json.dumps(
            {
                "schema": "document-review-profile-v1",
                "version": "1.0.0",
                "finding_schema": {
                    "properties": {"severity": {"type": "string", "enum": ["high"]}}
                },
                "report": {
                    "title": "review",
                    "filename_suffix": "_review.md",
                    "source_note": "source",
                    "disclaimer": "disclaimer",
                    "fields": [],
                },
                "annotation": {
                    "badge_field": "severity",
                    "labels": {"high": "high"},
                    "colors": {"high": "ff0000"},
                    "context_fields": [],
                    "footer": "footer",
                },
            }
        ),
        encoding="utf-8",
    )
    manifest = parse_skill_file(skill_file)
    entry = SkillCatalogEntry(
        name="review-skill",
        description="",
        location=str(skill_file),
        instructions="",
        manifest=manifest,
    )
    catalog = RuntimeCatalog(skill_entries=(entry,))
    tools = ToolRegistry()
    from prismclaw.engine.toolkit.document_review.submit_tool import SubmitDocumentReviewTool

    tools.register(SubmitDocumentReviewTool())
    deps = AgentRunnerDeps(
        llm=SimpleNamespace(default_model="stub-model"),
        tools=tools,
        session_store=store,
        capability_catalog=catalog,
        skill_runtime=SkillRuntime(capability_catalog=catalog),
    )
    deps.session_queue = SimpleNamespace()

    async def _fixed_spec(**kwargs) -> TaskSpec:
        return TaskSpec(
            task_id="task-spec-commit",
            session_id=kwargs["session_id"],
            goal="review",
            attachment_refs=[],
            designated_skills=[],
            review_contract=None,
        )

    monkeypatch.setattr(streaming_module, "build_initial_task_spec", _fixed_spec)
    original_persist = preparer_module.persist_snapshot_fn
    observed: list[object] = []

    async def _persist_snapshot(rt) -> None:
        tree = await store.load(sid)
        task_id = rt.initial_task_spec.task_id
        persisted = _restore_task_spec_from_tree(tree, task_id)
        assert persisted is not None
        observed.append(persisted.review_contract)
        await original_persist(rt)

    monkeypatch.setattr(preparer_module, "persist_snapshot_fn", _persist_snapshot)
    request = RunRequest(
        session_id=sid,
        workspace_id="workspace",
        agent_id="main",
        user_message=user_message,
        request_id="run-spec-commit",
        designated_skills=designated_skills,
        sandbox_policy=SimpleNamespace(tier="standard"),
    )

    prepared = await RunPreparer(request, deps, tool_workspace_path=tmp_path).prepare()

    assert type(prepared).__name__ == "LoopRuntime"
    assert len(observed) == 1
    assert observed[0].name == "review-skill"
    tree = await store.load(sid)
    snapshot = load_run_snapshot_from_branch(sid, tree.get_branch())
    spec = _restore_task_spec_from_tree(tree, snapshot.active_context.task_id)
    assert spec is not None
    assert spec.review_contract == observed[0]
    records = snapshot.invoked_skill_state.records
    assert len(records) == 1
    assert records[0].identity == SkillIdentity(name="review-skill")
    assert records[0].skill_path == entry.location
    assert records[0].agent_id == "main"
