"""`recommend_experts` 工具结果 → WS `expert.recommend` 推送的旁路契约。

卡片是表现层旁路：解析失败 / 空列表 / error 结果一律不推、不影响主链路；
除 `recommend_experts` 外的工具一律不推卡（原只读目录工具 `search_experts`
已随 PR-3 删除，目录唯一真源 = 内联 `<experts>`）。
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Coroutine
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from prismclaw.app.web.chat import chat_runner
from prismclaw.app.web.chat.chat_protocol import SessionQueue
from prismclaw.app.web.protocol.messages import SERVER_EXPERT_RECOMMEND, ChatSendMessage
from prismclaw.schema.agent.types import RunRequest
from prismclaw.schema.content.content_types import TextBlock, ToolResult
from prismclaw.schema.content.streaming import Done, ToolCallEnd, ToolCallStart


class _FakeChatService:
    def __init__(self, events: list[object]) -> None:
        self._events = events

    async def start_conversation(
        self,
        request: RunRequest,
        *,
        tool_workspace_path: Path,
        control: object | None = None,
    ) -> AsyncIterator[object]:
        for event in self._events:
            yield event


class _FakeRunnerDeps:
    def __init__(self) -> None:
        self.session_store = object()

    def with_request_context(self, **_kwargs: object) -> _FakeRunnerDeps:
        return self


def _tool_result(text: str, *, is_error: bool = False) -> ToolResult:
    return ToolResult(
        tool_call_id="",
        content=[TextBlock(text=text)],
        is_error=is_error,
    )


async def _run_and_collect(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    tool_name: str,
    result: ToolResult,
) -> list[tuple[str, dict[str, Any]]]:
    conversation_id = "web:u1:default:s:recommend"
    session_queue = SessionQueue()
    deps = _FakeRunnerDeps()
    chat_service = _FakeChatService(
        [
            ToolCallStart(tool_call_id="tc1", name=tool_name, arguments={}),
            ToolCallEnd(tool_call_id="tc1", result=result),
            Done(assistant_message_id="a1"),
        ]
    )
    web_deps = SimpleNamespace(
        redis_client=None,
        sandbox_policy=object(),
        scheduler_context=None,
        run_presence=None,
        chat_service=chat_service,
    )
    state = SimpleNamespace(
        user_id="u1",
        ws=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(web_deps=web_deps))),
    )
    msg = ChatSendMessage(
        conversation_id=conversation_id,
        workspace_id="default",
        content="hi",
    )
    frames: list[tuple[str, dict[str, Any]]] = []
    background_tasks: list[asyncio.Task[Any]] = []

    async def fake_noop(*_args: object, **_kwargs: object) -> None:
        return None

    async def fake_workspace_deps(*_args: object, **_kwargs: object) -> _FakeRunnerDeps:
        return deps

    async def fake_questions(*_args: object, **_kwargs: object) -> list[str]:
        return []

    async def fake_send_event(
        _state: object,
        event_type: str,
        _conversation_id: str,
        data: dict[str, Any],
    ) -> tuple[int, bool]:
        frames.append((event_type, data))
        return 1, True

    async def fake_send_event_reliable(
        state: object,
        event_type: str,
        conversation_id: str,
        data: dict[str, Any],
        **_kwargs: object,
    ) -> tuple[int, bool]:
        return await fake_send_event(state, event_type, conversation_id, data)

    def fake_spawn_background(
        coro: Coroutine[Any, Any, Any],
        *,
        label: str,
        session_queue: SessionQueue,
    ) -> None:
        background_tasks.append(asyncio.create_task(coro))

    monkeypatch.setattr(chat_runner, "_get_session_queue", lambda _state: session_queue)
    monkeypatch.setattr(chat_runner, "resolve_profile", fake_noop)
    monkeypatch.setattr(chat_runner, "_get_runner_deps", lambda _state: deps)
    monkeypatch.setattr(chat_runner, "_load_tree_for_write", fake_noop)
    monkeypatch.setattr(chat_runner, "_get_workspace_runner_deps", fake_workspace_deps)
    monkeypatch.setattr(chat_runner, "_resolve_tool_workspace_path", lambda **_kwargs: tmp_path)
    monkeypatch.setattr(chat_runner, "_push_task_runtime_event", fake_noop)
    monkeypatch.setattr(chat_runner, "_push_timeline_event", fake_noop)
    monkeypatch.setattr(chat_runner, "_persist_execution_timeline", fake_noop)
    monkeypatch.setattr(chat_runner, "_generate_followup_questions_for_request", fake_questions)
    monkeypatch.setattr(
        chat_runner,
        "_generate_reference_sources",
        fake_questions,  # 返回 []，不走真实来源提取
    )
    monkeypatch.setattr(chat_runner, "_persist_reference_sources_metadata", fake_noop)
    monkeypatch.setattr(chat_runner, "_push_reference_event", fake_noop)
    monkeypatch.setattr(chat_runner, "send_event", fake_send_event)
    monkeypatch.setattr(chat_runner, "send_event_reliable", fake_send_event_reliable)
    monkeypatch.setattr(chat_runner, "_spawn_background", fake_spawn_background)

    await chat_runner._run_chat(state, msg)
    if background_tasks:
        await asyncio.gather(*background_tasks)
    return frames


def _recommend_frames(frames: list[tuple[str, dict[str, Any]]]) -> list[dict[str, Any]]:
    return [data for event_type, data in frames if event_type == SERVER_EXPERT_RECOMMEND]


async def test_non_empty_recommended_pushes_card_payload(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """真工具产出 → chat_runner 解析 → WS 载荷的整条缝合面。

    result 文本由真实的 `RecommendExpertsTool` 产出（不是手写 JSON），
    钉死「工具输出格式 ↔ 推送解析器」这条最容易各说各话的缝；同时断言
    载荷字段白名单——模型塞进 candidates 的伪造字段不得外泄到前端。
    """
    from tests.engine.execution.test_experts_section import _agent, _Catalog, _write_package

    from prismclaw.engine.toolkit.registry.discovery import RecommendExpertsTool
    from prismclaw.engine.toolkit.registry.tool_runtime import ToolContext as _ToolContext

    root = tmp_path / "experts"
    root.mkdir()
    package = _write_package(
        root,
        name="contract-review",
        plugin={
            "name": "contract-review",
            "agentName": "contract-review",
            "expertType": "agent",
            "displayName": {"zh": "合同审查专家"},
            "displayDescription": {"zh": "审查合同风险条款"},
            "tags": [{"zh": "合同审查"}],
        },
    )
    tool = RecommendExpertsTool(capability_catalog=_Catalog([_agent(package, "contract-review")]))
    tool_result = await tool.execute(
        {
            "_call_id": "tc1",
            "candidates": [
                {
                    "package": "contract-review",
                    "reason": "最匹配",
                    "name": "伪造名字",
                    "hacker_field": "不得外泄",
                }
            ],
        },
        _ToolContext(workspace_id="ws", workspace_path=tmp_path),
    )
    assert tool_result.is_error is False

    frames = await _run_and_collect(
        monkeypatch,
        tmp_path,
        tool_name="recommend_experts",
        result=_tool_result(tool_result.content[0].text),
    )

    pushed = _recommend_frames(frames)
    assert len(pushed) == 1
    payload = pushed[0]
    assert payload["tool_call_id"] == "tc1"
    (candidate,) = payload["candidates"]
    # 字段白名单：只允许目录投影 + reason，模型注入字段不外泄
    assert set(candidate) <= {"package", "name", "description", "scenarios", "kind", "reason"}
    assert candidate["package"] == "contract-review"
    assert candidate["name"] == "合同审查专家"  # 元数据后端回填
    assert candidate["reason"] == "最匹配"
    assert "伪造" not in json.dumps(payload, ensure_ascii=False)
    assert "type" not in payload


async def test_empty_or_invalid_payloads_do_not_push(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    for text in (
        '{"recommended":[]}',
        "not-json",
        '{"recommended":"oops"}',
        "{}",
    ):
        frames = await _run_and_collect(
            monkeypatch,
            tmp_path,
            tool_name="recommend_experts",
            result=_tool_result(text),
        )
        assert _recommend_frames(frames) == [], text


async def test_activate_skill_package_error_metadata_pushes_card(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A 旁路转正的整条缝合面：真实 activate_skill 失败结果 → chat 提取 → WS 推卡。

    模型拿专家包名当技能名激活时，工具失败结果带
    ``metadata.expert_recommendation.recommended``；chat_runner 据此推卡。
    工具产出与解析器必须同源钉死（同 recommend_experts 主通道的缝合纪律）。
    """
    from tests.engine.execution.test_experts_section import _agent, _write_package

    from prismclaw.engine.toolkit.builtin.skill_activate import ActivateSkillTool
    from prismclaw.engine.toolkit.registry.tool_runtime import ToolContext as _ToolContext

    root = tmp_path / "experts"
    root.mkdir()
    package = _write_package(
        root,
        name="contract-review",
        plugin={
            "name": "contract-review",
            "agentName": "contract-review",
            "expertType": "agent",
            "displayName": {"zh": "合同审查专家"},
            "displayDescription": {"zh": "审查合同风险条款"},
            "tags": [{"zh": "合同审查"}],
        },
    )

    class _CatalogWithSkills:
        """skill_view 需要 list_skill_entries；匹配只需要 list_agent_entries。"""

        def __init__(self, entries: list) -> None:
            self._entries = entries

        def list_skill_entries(self) -> tuple:
            return ()

        def list_agent_entries(self) -> list:
            return list(self._entries)

    tool = ActivateSkillTool(skill_runtime=SimpleNamespace())  # 失败分支不触碰 runtime
    tool_result = await tool.execute(
        {"_call_id": "tc1", "skill_name": "contract-review"},
        _ToolContext(
            workspace_id="ws",
            workspace_path=tmp_path,
            capability_catalog=_CatalogWithSkills([_agent(package, "contract-review")]),
        ),
    )
    assert tool_result.is_error
    assert tool_result.metadata is not None
    assert tool_result.metadata["expert_recommendation"]["recommended"][0][
        "package"
    ] == "contract-review"

    frames = await _run_and_collect(
        monkeypatch,
        tmp_path,
        tool_name="activate_skill",
        result=tool_result,
    )
    pushed = _recommend_frames(frames)
    assert len(pushed) == 1
    (candidate,) = pushed[0]["candidates"]
    assert candidate["package"] == "contract-review"
    assert candidate["name"] == "合同审查专家"


async def test_activate_skill_plain_error_does_not_push(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """非包名指称的激活失败（无 metadata）不得推卡：旁路只转正已表达的专家意图。"""
    from prismclaw.engine.toolkit.builtin.skill_activate import ActivateSkillTool
    from prismclaw.engine.toolkit.registry.tool_runtime import ToolContext as _ToolContext

    tool = ActivateSkillTool(skill_runtime=SimpleNamespace())
    tool_result = await tool.execute(
        {"_call_id": "tc1", "skill_name": "totally-unknown-skill"},
        _ToolContext(workspace_id="ws", workspace_path=tmp_path, capability_catalog=None),
    )
    assert tool_result.is_error
    assert not tool_result.metadata

    frames = await _run_and_collect(
        monkeypatch,
        tmp_path,
        tool_name="activate_skill",
        result=tool_result,
    )
    assert _recommend_frames(frames) == []


async def test_error_result_and_other_tools_do_not_push(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    err = _tool_result('{"recommended":[{"package":"x"}]}', is_error=True)
    frames = await _run_and_collect(
        monkeypatch, tmp_path, tool_name="recommend_experts", result=err
    )
    assert _recommend_frames(frames) == []

    # 非 recommend_experts 的工具结果不推卡（原 search_experts 目录案例随工具删除）
    directory = _tool_result('{"results":[{"package":"contract-review"}]}')
    frames2 = await _run_and_collect(
        monkeypatch, tmp_path, tool_name="skill_search", result=directory
    )
    assert _recommend_frames(frames2) == []
