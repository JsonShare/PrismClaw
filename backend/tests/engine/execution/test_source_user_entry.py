from __future__ import annotations

from types import SimpleNamespace

from prismclaw.engine.execution.loop.preparer import _bind_source_user_entry
from prismclaw.schema.agent.session import MessageEntry
from prismclaw.schema.agent.types import RunRequest


def _user(entry_id: str, client_message_id: str | None = None) -> MessageEntry:
    return MessageEntry(
        id=entry_id,
        parent_id=None,
        role="user",
        content="继续",
        client_message_id=client_message_id,
    )


def _request(**overrides: object) -> RunRequest:
    values = {
        "session_id": "s1",
        "workspace_id": "default",
        "agent_id": "main",
        "user_message": "继续",
        "sandbox_policy": SimpleNamespace(tier="standard"),
    }
    values.update(overrides)
    return RunRequest(**values)


def test_bind_uses_the_entry_written_for_this_run() -> None:
    request = _request()

    _bind_source_user_entry(request, _user("user-this-run"))

    assert request.source_user_entry_id == "user-this-run"


def test_bind_preserves_recovered_source_entry() -> None:
    request = _request(source_user_entry_id="user-recovered")

    _bind_source_user_entry(request, _user("user-new"))

    assert request.source_user_entry_id == "user-recovered"


def test_bind_without_written_entry_marks_missing_without_guessing() -> None:
    request = _request()

    _bind_source_user_entry(request, None)

    assert request.source_user_entry_id == "source_user_entry_missing"
