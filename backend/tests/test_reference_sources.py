from __future__ import annotations

import asyncio
import json
import zipfile
from collections.abc import AsyncIterator, Coroutine
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from docx import Document

from prismclaw.app.web.chat import chat_runner
from prismclaw.app.web.chat.chat_protocol import SessionQueue
from prismclaw.app.web.protocol.messages import (
    SERVER_CHAT_DONE,
    SERVER_ERROR,
    SERVER_OUTBOX,
    ChatSendMessage,
)
from prismclaw.app.web.routers import openai_compat
from prismclaw.infra.workspace_paths import ensure_session_layout
from prismclaw.schema.agent.types import RunRequest
from prismclaw.schema.content.content_types import RuntimeControlArtifact, ToolResult
from prismclaw.schema.content.streaming import Done, TextChunk, ToolCallEnd, ToolCallStart
from prismclaw.schema.shared.reference_block import (
    ReferenceSource,
    normalize_reference_sources,
)


def test_reference_sources_reject_non_http_urls_but_keep_titles() -> None:
    sources = normalize_reference_sources(
        [
            "javascript:alert(1)",
            "https://example.com/guide",
            {"title": "仅展示标题", "url": "javascript:alert(1)"},
            {"title": "对象标题", "url": "data:text/html,hello"},
            {"url": "ftp://example.com/file"},
            ReferenceSource(title="模型对象标题", url="file:///tmp/private"),
        ]
    )

    assert [(source.title, source.url) for source in sources] == [
        ("https://example.com/guide", "https://example.com/guide"),
        ("仅展示标题", None),
        ("对象标题", None),
        ("模型对象标题", None),
    ]


def test_reference_sources_preserve_rag_fields_and_infer_origin() -> None:
    sources = normalize_reference_sources(
        [
            {
                "title": "布鲁氏菌病诊疗方案(2023年版)",
                "publisher": "中国感染控制杂志",
                "year": "2024-01-01",
                "kind": "guideline",
                "authors": "张黎;周梦兰;田晓彤",
                "impact_factor": "2.319",
                "doi": "10.12138/j.issn.1671-9638.20245429",
                "snippet": "（二）病原学检查\n\n1. 细菌培养：……\n\n2. 核酸检测：……",
                "abstract": "布鲁氏菌病是一种人畜共患传染病。",
                "sections": [{"title": "主要成分", "content": "尿肠球菌、枯草杆菌"}],
            },
            {
                "title": "外链来源",
                "url": "https://example.com/guide",
                "snippet": "网页也带了摘要，但 origin 仍为 web",
                "origin": "web",
            },
            {
                "title": "显式 RAG",
                "origin": "rag",
                "impact_factor": 12.5,
            },
        ]
    )

    rag, web, explicit = sources
    assert rag.origin == "rag"
    assert rag.authors == "张黎;周梦兰;田晓彤"
    assert rag.impact_factor == "2.319"
    assert rag.doi == "10.12138/j.issn.1671-9638.20245429"
    assert rag.snippet is not None and "\n\n" in rag.snippet
    assert rag.sections is not None and rag.sections[0].title == "主要成分"
    assert web.origin == "web"
    assert explicit.origin == "rag"
    assert explicit.impact_factor == "12.5"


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


def _request() -> RunRequest:
    return RunRequest(
        session_id="s1",
        workspace_id="default",
        agent_id="default",
        user_message="hi",
        sandbox_policy=None,
    )


def _patch_chat_service(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    events: list[object],
) -> None:
    monkeypatch.setattr(openai_compat, "_chat_service", _FakeChatService(events))


async def test_openai_stream_hides_split_reference_block(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _patch_chat_service(
        monkeypatch,
        tmp_path,
        [
            TextChunk(text="答案\n<!--ref"),
            TextChunk(
                text='erences\n[{"title":"指南","url":"https://example.com"}]\n-->'
            ),
            Done(),
        ],
    )

    frames = [
        frame async for frame in openai_compat._stream_sse(_request(), "m", tmp_path)
    ]
    payloads = [
        json.loads(frame.removeprefix("data: ").strip())
        for frame in frames
        if frame.strip() != "data: [DONE]"
    ]
    content = "".join(
        payload["choices"][0]["delta"].get("content", "")
        for payload in payloads
    )

    assert content == "答案\n"
    assert "references" not in content
    assert "example.com" not in content


async def test_openai_non_stream_hides_reference_block(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _patch_chat_service(
        monkeypatch,
        tmp_path,
        [
            TextChunk(
                text='答案\n<!--references\n[{"title":"指南","url":"https://example.com"}]\n-->'
            ),
            Done(),
        ],
    )

    response = await openai_compat._complete_response(_request(), "m", tmp_path)
    content = response["choices"][0]["message"]["content"]

    assert content == "答案"
    assert "references" not in content
    assert "example.com" not in content


class _FakeRunnerDeps:
    def __init__(self) -> None:
        self.session_store = object()

    def with_request_context(self, **_kwargs: object) -> _FakeRunnerDeps:
        return self


async def test_url_fallback_is_persisted_before_done_and_reused_for_push(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    conversation_id = "web:u1:default:s:abc"
    session_queue = SessionQueue()
    deps = _FakeRunnerDeps()
    chat_service = _FakeChatService(
        [
            TextChunk(text="普通回答，没有结构化来源块"),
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
        ws=SimpleNamespace(
            app=SimpleNamespace(state=SimpleNamespace(web_deps=web_deps))
        ),
    )
    msg = ChatSendMessage(
        conversation_id=conversation_id,
        workspace_id="default",
        content="hi",
    )
    fallback_sources = [ReferenceSource(title="兜底来源", url="https://example.com")]
    calls: list[tuple[str, Any]] = []
    background_tasks: list[asyncio.Task[Any]] = []

    async def fake_resolve_profile(**_kwargs: object) -> None:
        return None

    async def fake_load_tree(*_args: object, **_kwargs: object) -> None:
        return None

    async def fake_workspace_deps(*_args: object, **_kwargs: object) -> _FakeRunnerDeps:
        return deps

    async def fake_noop(*_args: object, **_kwargs: object) -> None:
        return None

    async def fake_questions(*_args: object, **_kwargs: object) -> list[str]:
        return []

    async def fake_fallback(*_args: object, **_kwargs: object) -> list[ReferenceSource]:
        calls.append(("fallback", None))
        return fallback_sources

    async def fake_persist(_store: object, **kwargs: object) -> None:
        calls.append(("persist", kwargs))

    async def fake_push(_state: object, **kwargs: object) -> None:
        calls.append(("push", kwargs))

    async def fake_send_event(
        _state: object,
        event_type: str,
        _conversation_id: str,
        data: dict[str, Any],
    ) -> tuple[int, bool]:
        if event_type == SERVER_CHAT_DONE:
            calls.append(("done", data))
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
    monkeypatch.setattr(chat_runner, "resolve_profile", fake_resolve_profile)
    monkeypatch.setattr(chat_runner, "_get_runner_deps", lambda _state: deps)
    monkeypatch.setattr(chat_runner, "_load_tree_for_write", fake_load_tree)
    monkeypatch.setattr(chat_runner, "_get_workspace_runner_deps", fake_workspace_deps)
    monkeypatch.setattr(chat_runner, "_resolve_tool_workspace_path", lambda **_kwargs: tmp_path)
    monkeypatch.setattr(chat_runner, "_push_task_runtime_event", fake_noop)
    monkeypatch.setattr(chat_runner, "_persist_execution_timeline", fake_noop)
    monkeypatch.setattr(chat_runner, "_generate_followup_questions_for_request", fake_questions)
    monkeypatch.setattr(chat_runner, "_generate_reference_sources", fake_fallback)
    monkeypatch.setattr(chat_runner, "_persist_reference_sources_metadata", fake_persist)
    monkeypatch.setattr(chat_runner, "_push_reference_event", fake_push)
    monkeypatch.setattr(chat_runner, "send_event", fake_send_event)
    monkeypatch.setattr(chat_runner, "send_event_reliable", fake_send_event_reliable)
    monkeypatch.setattr(chat_runner, "_spawn_background", fake_spawn_background)

    await chat_runner._run_chat(state, msg)
    if background_tasks:
        await asyncio.gather(*background_tasks)

    assert [name for name, _payload in calls] == ["fallback", "persist", "done", "push"]
    persist_kwargs = calls[1][1]
    push_kwargs = calls[3][1]
    assert persist_kwargs["message_id"] == "a1"
    assert persist_kwargs["sources"] == [source.model_dump() for source in fallback_sources]
    assert push_kwargs["assistant_message_id"] == "a1"
    assert push_kwargs["sources"] == fallback_sources


async def test_new_agent_docx_is_styled_before_outbox_and_failure_is_nonfatal(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from docx import Document
    from lxml import etree

    from prismclaw.infra.workspace_paths import ensure_session_layout

    conversation_id = "web:u1:default:s:docx-style"
    session_id = conversation_id
    session_queue = SessionQueue()
    deps = _FakeRunnerDeps()
    frames: list[tuple[str, dict[str, Any]]] = []
    persisted: list[dict[str, Any]] = []
    background_tasks: list[asyncio.Task[Any]] = []

    async def fake_noop(*_args: object, **_kwargs: object) -> None:
        return None

    async def fake_workspace_deps(*_args: object, **_kwargs: object) -> _FakeRunnerDeps:
        return deps

    async def fake_questions(*_args: object, **_kwargs: object) -> list[str]:
        return []

    async def fake_persist_outputs(_store: object, **kwargs: object) -> bool:
        persisted.append(kwargs)
        return True

    async def fake_send_event(
        _state: object,
        event_type: str,
        _conversation_id: str,
        data: dict[str, Any],
        **_kwargs: object,
    ) -> tuple[int, bool]:
        frames.append((event_type, data))
        return len(frames), True

    def fake_spawn_background(
        coro: Coroutine[Any, Any, Any], *, label: str, session_queue: SessionQueue,
    ) -> None:
        background_tasks.append(asyncio.create_task(coro))

    monkeypatch.setattr(chat_runner, "_get_session_queue", lambda _state: session_queue)
    monkeypatch.setattr(chat_runner, "resolve_profile", fake_noop)
    monkeypatch.setattr(chat_runner, "_get_runner_deps", lambda _state: deps)
    monkeypatch.setattr(chat_runner, "_load_tree_for_write", fake_noop)
    monkeypatch.setattr(chat_runner, "_get_workspace_runner_deps", fake_workspace_deps)
    monkeypatch.setattr(chat_runner, "_resolve_tool_workspace_path", lambda **_kwargs: tmp_path)
    monkeypatch.setattr(chat_runner, "_push_task_runtime_event", fake_noop)
    monkeypatch.setattr(chat_runner, "_generate_followup_questions_for_request", fake_questions)
    monkeypatch.setattr(chat_runner, "_generate_reference_sources", fake_noop)
    monkeypatch.setattr(chat_runner, "_persist_reference_sources_metadata", fake_noop)
    monkeypatch.setattr(
        chat_runner, "_extract_presented_paths",
        lambda *_args, **_kwargs: [f"sessions/{session_id}/outbox/notes.md"],
    )
    monkeypatch.setattr(chat_runner, "persist_output_files_metadata", fake_persist_outputs)
    monkeypatch.setattr(chat_runner, "persist_document_ref_metadata", fake_noop)
    monkeypatch.setattr(chat_runner, "send_event", fake_send_event)
    monkeypatch.setattr(chat_runner, "send_event_reliable", fake_send_event)
    monkeypatch.setattr(chat_runner, "_spawn_background", fake_spawn_background)

    session_root = ensure_session_layout(tmp_path, session_id)
    good = session_root / "outbox" / "good.docx"
    broken = session_root / "outbox" / "broken.docx"

    class _CreatedChatService:
        async def start_conversation(self, *args: object, **kwargs: object):
            doc = Document()
            doc.add_paragraph("需要统一排版的中文正文")
            doc.save(good)
            broken.write_bytes(b"not a docx zip")
            yield Done(assistant_message_id="a1")

    web_deps = SimpleNamespace(
        redis_client=None,
        sandbox_policy=object(),
        scheduler_context=None,
        run_presence=None,
        chat_service=_CreatedChatService(),
    )
    state = SimpleNamespace(
        user_id="u1",
        ws=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(web_deps=web_deps))),
    )
    msg = ChatSendMessage(
        conversation_id=conversation_id,
        workspace_id="default", content="生成两份 Word",
    )
    await chat_runner._run_chat(state, msg)
    if background_tasks:
        await asyncio.gather(*background_tasks)

    assert not [data for event, data in frames if event == SERVER_ERROR]
    done = [data for event, data in frames if event == SERVER_CHAT_DONE]
    assert len(done) == 1 and done[0]["message_id"] == "a1"
    outbox = [data for event, data in frames if event == SERVER_OUTBOX]
    assert len(outbox) == 1
    assert any("good.docx" in path for path in outbox[0]["files"])
    expected_warnings = [{"code": "docx_style_failed", "format": "docx"}]
    assert outbox[0]["export_warnings"] == expected_warnings
    assert persisted[0]["export_warnings"] == expected_warnings
    assert "broken.docx" not in json.dumps(outbox[0]["export_warnings"])
    assert broken.read_bytes() == b"not a docx zip"

    with zipfile.ZipFile(good) as package:
        root = etree.fromstring(package.read("word/document.xml"))
        fonts = root.find(".//{http://schemas.openxmlformats.org/wordprocessingml/2006/main}rFonts")
        assert fonts is not None
        east_asia = fonts.get(
            "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}eastAsia"
        )
        assert east_asia == "仿宋_GB2312"


@pytest.mark.parametrize("failure_mode", ["startup_stat", "late_swap"])
async def test_root_identity_failure_fails_closed_in_real_chat(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    tmp_path_factory: pytest.TempPathFactory,
    failure_mode: str,
) -> None:
    from docx import Document

    conversation_id = "web:u1:default:s:root-stat-failure"
    session_id = conversation_id
    session_queue = SessionQueue()
    deps = _FakeRunnerDeps()
    frames: list[tuple[str, dict[str, Any]]] = []
    persisted: list[dict[str, Any]] = []

    async def fake_noop(*_args: object, **_kwargs: object) -> None:
        return None

    async def fake_workspace_deps(*_args: object, **_kwargs: object) -> _FakeRunnerDeps:
        return deps

    async def fake_questions(*_args: object, **_kwargs: object) -> list[str]:
        return []

    async def fake_persist_outputs(_store: object, **kwargs: object) -> bool:
        persisted.append(kwargs)
        return True

    async def fake_send_event(
        _state: object,
        event_type: str,
        _conversation_id: str,
        data: dict[str, Any],
        **_kwargs: object,
    ) -> tuple[int, bool]:
        frames.append((event_type, data))
        return len(frames), True

    monkeypatch.setattr(chat_runner, "_get_session_queue", lambda _state: session_queue)
    monkeypatch.setattr(chat_runner, "resolve_profile", fake_noop)
    monkeypatch.setattr(chat_runner, "_get_runner_deps", lambda _state: deps)
    monkeypatch.setattr(chat_runner, "_load_tree_for_write", fake_noop)
    monkeypatch.setattr(chat_runner, "_get_workspace_runner_deps", fake_workspace_deps)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.setattr(chat_runner, "_resolve_tool_workspace_path", lambda **_kwargs: workspace)
    if failure_mode == "startup_stat":
        monkeypatch.setattr(chat_runner, "_trusted_root_identity", lambda _path: None)

    async def fake_anchor(*_args: object, **_kwargs: object) -> str:
        return "a1"

    monkeypatch.setattr(chat_runner, "_last_assistant_message_id", fake_anchor)
    monkeypatch.setattr(chat_runner, "_push_task_runtime_event", fake_noop)
    monkeypatch.setattr(chat_runner, "_push_timeline_event", fake_noop)
    monkeypatch.setattr(chat_runner, "_persist_execution_timeline", fake_noop)
    monkeypatch.setattr(chat_runner, "_push_reference_event", fake_noop)
    monkeypatch.setattr(chat_runner, "_generate_followup_questions_for_request", fake_questions)
    monkeypatch.setattr(chat_runner, "_generate_reference_sources", fake_noop)
    monkeypatch.setattr(chat_runner, "_persist_reference_sources_metadata", fake_noop)
    monkeypatch.setattr(chat_runner, "persist_output_files_metadata", fake_persist_outputs)
    monkeypatch.setattr(chat_runner, "persist_document_ref_metadata", fake_noop)
    monkeypatch.setattr(chat_runner, "send_event", fake_send_event)
    monkeypatch.setattr(chat_runner, "send_event_reliable", fake_send_event)

    session_root = ensure_session_layout(workspace, session_id)
    disk_session_id = session_root.name
    Document().save(session_root / "outbox" / "baseline.docx")
    original_docx = session_root / "outbox" / "external-target.docx"
    external = tmp_path_factory.mktemp("root-swap-external")
    external_outbox = external / "sessions" / disk_session_id / "outbox"
    external_outbox.mkdir(parents=True)
    external_docx = external_outbox / "external-target.docx"
    Document().save(external_docx)
    before = external_docx.read_bytes()

    if failure_mode == "late_swap":
        original_should_style = chat_runner.should_style_new_outbox_docx
        swapped = False

        def swap_on_first_authorization(*args: object, **kwargs: object):
            nonlocal swapped
            if not swapped:
                swapped = True
                workspace.rename(tmp_path / "moved-workspace")
                workspace.symlink_to(external, target_is_directory=True)
            return original_should_style(*args, **kwargs)

        monkeypatch.setattr(
            chat_runner, "should_style_new_outbox_docx", swap_on_first_authorization,
        )

    class _CreatedChatService:
        async def start_conversation(self, *args: object, **kwargs: object):
            Document().save(original_docx)
            if failure_mode == "startup_stat":
                workspace.rename(tmp_path / "moved-workspace")
                workspace.symlink_to(external, target_is_directory=True)
            yield Done(assistant_message_id="a1")

    web_deps = SimpleNamespace(
        redis_client=None,
        sandbox_policy=object(),
        scheduler_context=None,
        run_presence=None,
        chat_service=_CreatedChatService(),
    )
    state = SimpleNamespace(
        user_id="u1",
        ws=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(web_deps=web_deps))),
    )
    msg = ChatSendMessage(
        conversation_id=conversation_id,
        workspace_id="default", content="生成 Word",
    )
    await chat_runner._run_chat(state, msg)

    external_docx = external / "sessions" / disk_session_id / "outbox" / "external-target.docx"
    assert external_docx.read_bytes() == before
    expected_warning = {"code": "docx_style_failed", "format": "docx"}
    outbox_frames = [data for event, data in frames if event == SERVER_OUTBOX]
    assert len(outbox_frames) == 1, frames
    assert outbox_frames[0]["export_warnings"] == [expected_warning]
    assert not outbox_frames[0]["files"]
    assert not persisted[0]["files"]
    assert len([data for event, data in frames if event == SERVER_CHAT_DONE]) == 1


def test_output_delivery_rejects_swapped_outbox_identity(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    session_root = ensure_session_layout(workspace, "s1")
    outbox = session_root / "outbox"
    victim = outbox / "victim.docx"
    victim.write_bytes(b"docx")
    root_stat = workspace.stat()
    session_stat = session_root.stat()
    outbox_stat = outbox.stat()
    common = {
        "workspace_root": workspace,
        "session_root": session_root,
        "expected_root": (root_stat.st_dev, root_stat.st_ino),
        "expected_session": (session_stat.st_dev, session_stat.st_ino),
        "expected_outbox": (outbox_stat.st_dev, outbox_stat.st_ino),
    }
    assert chat_runner._filter_existing_output_files(
        ["outbox/victim.docx"], **common,
    ) == ["sessions/s1/outbox/victim.docx"]

    other_outbox = tmp_path / "other-outbox"
    other_outbox.mkdir()
    (other_outbox / "victim.docx").write_bytes(b"external")
    outbox.rename(session_root / "original-outbox")
    outbox.symlink_to(other_outbox, target_is_directory=True)
    assert chat_runner._filter_existing_output_files(
        ["outbox/victim.docx"], **common,
    ) == []


def test_verified_discussion_sheet_evidence_is_excluded_from_docx_styling() -> None:
    result = ToolResult(
        tool_call_id="t1",
        content=[],
        runtime_control=RuntimeControlArtifact(
            evidence_files=(
                "/workspace/sessions/s1/outbox/discussion_1/病例讨论单.docx",
                "/workspace/sessions/s1/outbox/discussion_1/讨论记录.pdf",
            ),
        ),
    )
    assert chat_runner._verified_business_docx_keys("submit_discussion_sheet", result) == {
        "outbox/discussion_1/病例讨论单.docx",
    }
    result.is_error = True
    assert chat_runner._verified_business_docx_keys("submit_discussion_sheet", result) == {
        "outbox/discussion_1/病例讨论单.docx",
    }
    result.runtime_control = None
    assert chat_runner._verified_business_docx_keys("submit_discussion_sheet", result) == set()
    assert chat_runner._verified_business_docx_keys("bash", result) == set()


@pytest.mark.parametrize("failure_mode", ["outbox", "persist"])
async def test_stale_present_files_and_duplicate_done_keep_single_warning(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    failure_mode: str,
) -> None:
    session_id = "web:u1:default:s:stale-declaration"
    conversation_id = session_id
    session_queue = SessionQueue()
    deps = _FakeRunnerDeps()
    frames: list[tuple[str, dict[str, Any]]] = []
    persisted: list[dict[str, Any]] = []
    background_tasks: list[asyncio.Task[Any]] = []

    async def fake_noop(*_args: object, **_kwargs: object) -> None:
        return None

    async def fake_workspace_deps(*_args: object, **_kwargs: object) -> _FakeRunnerDeps:
        return deps

    async def fake_anchor(*_args: object, **_kwargs: object) -> str:
        return "a1"

    persist_attempts = 0

    async def fake_persist_outputs(_store: object, **kwargs: object) -> bool:
        nonlocal persist_attempts
        persisted.append(kwargs)
        persist_attempts += 1
        return failure_mode == "outbox" and persist_attempts > 1

    outbox_failures = 0
    monkeypatch.setattr(chat_runner, "_OUTPUT_METADATA_RETRY_DELAYS", (0, 0, 0))

    async def fake_send_event(
        _state: object,
        event_type: str,
        _conversation_id: str,
        data: dict[str, Any],
        **_kwargs: object,
    ) -> tuple[int, bool]:
        nonlocal outbox_failures
        frames.append((event_type, data))
        if failure_mode == "outbox" and event_type == SERVER_OUTBOX and outbox_failures == 0:
            outbox_failures += 1
            raise OSError("injected outbox transport failure")
        return len(frames), True

    def fake_spawn_background(
        coro: Coroutine[Any, Any, Any], *, label: str, session_queue: SessionQueue,
    ) -> None:
        background_tasks.append(asyncio.create_task(coro))

    monkeypatch.setattr(chat_runner, "_get_session_queue", lambda _state: session_queue)
    monkeypatch.setattr(chat_runner, "resolve_profile", fake_noop)
    monkeypatch.setattr(chat_runner, "_get_runner_deps", lambda _state: deps)
    monkeypatch.setattr(chat_runner, "_load_tree_for_write", fake_noop)
    monkeypatch.setattr(chat_runner, "_get_workspace_runner_deps", fake_workspace_deps)
    monkeypatch.setattr(chat_runner, "_resolve_tool_workspace_path", lambda **_kwargs: tmp_path)
    monkeypatch.setattr(chat_runner, "_last_assistant_message_id", fake_anchor)
    monkeypatch.setattr(chat_runner, "_push_task_runtime_event", fake_noop)
    monkeypatch.setattr(chat_runner, "_push_timeline_event", fake_noop)
    monkeypatch.setattr(chat_runner, "_persist_execution_timeline", fake_noop)
    monkeypatch.setattr(chat_runner, "_generate_followup_questions_for_request", fake_noop)
    monkeypatch.setattr(chat_runner, "_generate_reference_sources", fake_noop)
    monkeypatch.setattr(chat_runner, "_persist_reference_sources_metadata", fake_noop)
    monkeypatch.setattr(chat_runner, "_push_reference_event", fake_noop)
    monkeypatch.setattr(chat_runner, "persist_output_files_metadata", fake_persist_outputs)
    monkeypatch.setattr(chat_runner, "persist_document_ref_metadata", fake_noop)
    monkeypatch.setattr(chat_runner, "send_event", fake_send_event)
    monkeypatch.setattr(chat_runner, "send_event_reliable", fake_send_event)
    monkeypatch.setattr(chat_runner, "_spawn_background", fake_spawn_background)

    session_root = ensure_session_layout(tmp_path, session_id)
    good = session_root / "outbox" / "good.docx"
    broken = session_root / "outbox" / "broken.docx"
    stale = session_root / "outbox" / "notes.md"
    stale.write_text("temporary declaration", encoding="utf-8")

    class _CreatedChatService:
        async def start_conversation(self, *args: object, **kwargs: object):
            yield ToolCallStart(
                tool_call_id="t1",
                name="present_files",
                arguments={"files": ["outbox/notes.md"]},
            )
            yield ToolCallEnd(
                tool_call_id="t1",
                result=ToolResult(tool_call_id="t1", content=[]),
            )
            stale.unlink()
            doc = Document()
            doc.add_paragraph("需要统一排版的中文正文")
            doc.save(good)
            broken.write_bytes(b"not a docx zip")
            yield Done(assistant_message_id="a1")
            yield Done(assistant_message_id="a1")

    web_deps = SimpleNamespace(
        redis_client=None,
        sandbox_policy=object(),
        scheduler_context=None,
        run_presence=None,
        chat_service=_CreatedChatService(),
    )
    state = SimpleNamespace(
        user_id="u1",
        ws=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(web_deps=web_deps))),
    )
    msg = ChatSendMessage(
        conversation_id=conversation_id,
        workspace_id="default", content="生成两份 Word",
    )
    await chat_runner._run_chat(state, msg)
    if background_tasks:
        await asyncio.gather(*background_tasks)

    expected_warning = {"code": "docx_style_failed", "format": "docx"}
    outbox_frames = [data for event, data in frames if event == SERVER_OUTBOX]
    assert len(outbox_frames) == 1
    assert outbox_frames[0]["export_warnings"] == [expected_warning]
    assert any(
        str(path).endswith("/outbox/good.docx")
        for path in outbox_frames[0]["files"]
    )
    assert len(persisted) >= 2
    assert all(item["export_warnings"] == [expected_warning] for item in persisted)
    assert any(
        str(path).endswith("/outbox/good.docx")
        for path in persisted[0]["files"]
    )
    assert len([data for event, data in frames if event == SERVER_CHAT_DONE]) == 1
    errors = [data for event, data in frames if event == SERVER_ERROR]
    if failure_mode == "outbox":
        assert len(errors) == 1
        assert errors[0]["code"] == "internal_error"
    else:
        assert not errors
    assert broken.read_bytes() == b"not a docx zip"


@pytest.mark.parametrize("failure_stage", ["read_request", "export"])
async def test_auto_export_failure_does_not_break_terminal_finalization(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    failure_stage: str,
) -> None:
    conversation_id = "web:u1:default:s:auto-export"
    session_id = conversation_id
    session_queue = SessionQueue()
    deps = _FakeRunnerDeps()
    chat_service = _FakeChatService([Done(assistant_message_id="a1")])
    web_deps = SimpleNamespace(
        redis_client=None,
        sandbox_policy=object(),
        scheduler_context=None,
        run_presence=None,
        chat_service=chat_service,
    )
    state = SimpleNamespace(
        user_id="u1",
        ws=SimpleNamespace(
            app=SimpleNamespace(state=SimpleNamespace(web_deps=web_deps))
        ),
    )
    msg = ChatSendMessage(
        conversation_id=conversation_id,
        workspace_id="default",
        content="生成文稿",
    )
    frames: list[tuple[str, dict[str, Any]]] = []
    persisted: list[dict[str, Any]] = []
    background_tasks: list[asyncio.Task[Any]] = []

    async def fake_noop(*_args: object, **_kwargs: object) -> None:
        return None

    async def fake_persist_outputs(_store: object, **kwargs: object) -> bool:
        persisted.append(kwargs)
        return True

    async def fake_workspace_deps(*_args: object, **_kwargs: object) -> _FakeRunnerDeps:
        return deps

    async def fake_questions(*_args: object, **_kwargs: object) -> list[str]:
        return []

    async def fake_send_event(
        _state: object,
        event_type: str,
        _conversation_id: str,
        data: dict[str, Any],
        **_kwargs: object,
    ) -> tuple[int, bool]:
        frames.append((event_type, data))
        return len(frames), True

    def fake_spawn_background(
        coro: Coroutine[Any, Any, Any],
        *,
        label: str,
        session_queue: SessionQueue,
    ) -> None:
        background_tasks.append(asyncio.create_task(coro))

    def fail_read(**_kwargs: object) -> None:
        raise RuntimeError("request file unreadable")

    def fail_export(**_kwargs: object) -> None:
        raise RuntimeError("converter crashed")

    def fake_materialize(**_kwargs: object) -> tuple[object, ...]:
        store = SimpleNamespace(read_content=lambda: {"type": "doc", "content": []})
        meta = SimpleNamespace(
            id="doc1", headRevision=1, title="文稿", schemaVersion=1
        )
        envelope = {"schemaVersion": 1}
        batch = SimpleNamespace(id="batch1")
        return store, meta, envelope, batch

    monkeypatch.setattr(chat_runner, "_get_session_queue", lambda _state: session_queue)
    monkeypatch.setattr(chat_runner, "resolve_profile", fake_noop)
    monkeypatch.setattr(chat_runner, "_get_runner_deps", lambda _state: deps)
    monkeypatch.setattr(chat_runner, "_load_tree_for_write", fake_noop)
    monkeypatch.setattr(chat_runner, "_get_workspace_runner_deps", fake_workspace_deps)
    monkeypatch.setattr(chat_runner, "_resolve_tool_workspace_path", lambda **_kwargs: tmp_path)
    monkeypatch.setattr(chat_runner, "_push_task_runtime_event", fake_noop)
    monkeypatch.setattr(chat_runner, "_generate_followup_questions_for_request", fake_questions)
    monkeypatch.setattr(chat_runner, "_generate_reference_sources", fake_noop)
    monkeypatch.setattr(chat_runner, "_persist_reference_sources_metadata", fake_noop)
    monkeypatch.setattr(chat_runner, "persist_output_files_metadata", fake_persist_outputs)
    monkeypatch.setattr(chat_runner, "persist_document_ref_metadata", fake_noop)
    monkeypatch.setattr(chat_runner, "send_event", fake_send_event)
    monkeypatch.setattr(chat_runner, "send_event_reliable", fake_send_event)
    monkeypatch.setattr(chat_runner, "_spawn_background", fake_spawn_background)
    monkeypatch.setattr(chat_runner, "materialize_prismdoc", fake_materialize)
    monkeypatch.setattr(
        chat_runner,
        "read_export_request",
        fail_read if failure_stage == "read_request" else lambda **_kw: "pdf",
    )
    monkeypatch.setattr(
        chat_runner,
        "export_prismdoc",
        fail_export if failure_stage == "export" else lambda **_kw: None,
    )

    from prismclaw.infra.workspace_paths import ensure_session_layout

    session_root = ensure_session_layout(tmp_path, session_id)
    source = session_root / "outbox" / "文稿.pdoc"

    class _CreatedChatService:
        async def start_conversation(self, *args: object, **kwargs: object):
            source.write_text("# 文稿", encoding="utf-8")
            async for event in chat_service.start_conversation(*args, **kwargs):
                yield event

    web_deps.chat_service = _CreatedChatService()
    await chat_runner._run_chat(state, msg)
    if background_tasks:
        await asyncio.gather(*background_tasks)

    done = [data for event, data in frames if event == SERVER_CHAT_DONE]
    outbox = [data for event, data in frames if event == SERVER_OUTBOX]
    errors = [data for event, data in frames if event == SERVER_ERROR]
    assert len(done) == 1
    assert done[0]["message_id"] == "a1"
    assert errors == []
    assert len(outbox) == 1
    assert outbox[0]["message_id"] == "a1"
    expected = [] if failure_stage == "read_request" else [
        {"code": "auto_export_failed", "format": "pdf"}
    ]
    assert outbox[0]["export_warnings"] == expected
    assert persisted[0]["export_warnings"] == expected
