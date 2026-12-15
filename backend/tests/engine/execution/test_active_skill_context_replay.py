from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from prismclaw.engine.execution.checkpoint.models import InvokedSkillRecord, InvokedSkillState
from prismclaw.engine.execution.query import context_helpers
from prismclaw.schema.agent.session import SystemReminderProjection
from prismclaw.schema.services.skills import SkillIdentity, SkillInvocationState


class _FakeMessages:
    def build_runtime_messages(self) -> list[Any]:
        return []

    def build_runtime_meta_messages(self) -> list[Any]:
        return []


class _FakeProjectionEngine:
    def __init__(self, _tree: object) -> None:
        self.messages = _FakeMessages()


def _build_source_messages(
    monkeypatch: pytest.MonkeyPatch,
    *,
    invoked_state: InvokedSkillState,
    pending_meta: list[Any] | None = None,
) -> object:
    captured: dict[str, Any] = {}

    def fake_build_query_loop_state(**kwargs: object) -> object:
        captured.update(kwargs)
        return object()

    monkeypatch.setattr(context_helpers, "SessionProjectionEngine", _FakeProjectionEngine)
    monkeypatch.setattr(
        context_helpers,
        "_trajectory_capture_projector",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(context_helpers, "_build_query_runtime_context", lambda **_kwargs: {})
    import prismclaw.engine.execution.query.builder as builder_module

    monkeypatch.setattr(builder_module, "build_query_loop_state", fake_build_query_loop_state)

    tool_ctx = SimpleNamespace(
        invoked_skill_state=invoked_state.model_dump(mode="json"),
    )
    context_helpers._build_source_query_loop_state(
        tree=object(),
        request=SimpleNamespace(session_id="s"),
        deps=SimpleNamespace(),
        tool_ctx=tool_ctx,
        effective_model="test-model",
        attachment_guidance=None,
        tool_loop_state=None,
        pending_meta_messages=pending_meta,
        appended_messages_override=None,
    )
    return captured["source_messages"]


def test_active_skill_instruction_is_replayed_on_later_iterations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    identity = SkillIdentity(name="record-skill", expert_name="record-med")
    instruction = "技能目录：/tmp/record-skill\n必须使用绝对路径运行官方构建器。"
    invoked_state = InvokedSkillState(
        active_invocation=SkillInvocationState(
            skill_name="record-skill",
            identities=[identity],
            is_active=True,
        ),
        records=[
            InvokedSkillRecord(
                identity=identity,
                rendered_prompt_fragment=instruction,
            )
        ],
    )

    source_messages = _build_source_messages(monkeypatch, invoked_state=invoked_state)

    rendered = [
        message.text
        for message in source_messages.meta_messages
        if isinstance(message, SystemReminderProjection)
    ]
    assert instruction in rendered


def test_replay_uses_only_current_skill_after_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    old_identity = SkillIdentity(name="old-skill", expert_name="record-med")
    new_identity = SkillIdentity(name="new-skill", expert_name="record-med")
    invoked_state = InvokedSkillState(
        active_invocation=SkillInvocationState(
            skill_name="new-skill",
            identities=[new_identity],
            is_active=True,
        ),
        records=[
            InvokedSkillRecord(identity=old_identity, rendered_prompt_fragment="OLD INSTRUCTION"),
            InvokedSkillRecord(identity=new_identity, rendered_prompt_fragment="NEW INSTRUCTION"),
        ],
    )

    source_messages = _build_source_messages(monkeypatch, invoked_state=invoked_state)
    rendered = [
        message.text
        for message in source_messages.meta_messages
        if isinstance(message, SystemReminderProjection)
    ]

    assert "NEW INSTRUCTION" in rendered
    assert "OLD INSTRUCTION" not in rendered


def test_active_skill_replay_does_not_duplicate_existing_meta_instruction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    identity = SkillIdentity(name="record-skill", expert_name="record-med")
    instruction = "技能目录：/tmp/record-skill"
    invoked_state = InvokedSkillState(
        active_invocation=SkillInvocationState(
            skill_name="record-skill",
            identities=[identity],
            is_active=True,
        ),
        records=[InvokedSkillRecord(identity=identity, rendered_prompt_fragment=instruction)],
    )
    existing = [SystemReminderProjection.text_reminder(instruction)]

    source_messages = _build_source_messages(
        monkeypatch,
        invoked_state=invoked_state,
        pending_meta=existing,
    )

    matching = [
        message
        for message in source_messages.meta_messages
        if isinstance(message, SystemReminderProjection) and message.text == instruction
    ]
    assert len(matching) == 1
