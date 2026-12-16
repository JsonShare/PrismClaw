from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from prismclaw.app.web.chat.chat_runner import auto_export_failure_warning
from prismclaw.schema.session.output_files_metadata import (
    normalize_export_warnings,
    persist_output_files_metadata,
)
from prismclaw.schema.session.types import OUTPUT_FILES_CUSTOM_TYPE, CustomEntry


class _Store:
    def __init__(self) -> None:
        self.committed: list[object] = []

    async def load(self, session_id: str) -> SimpleNamespace:
        assert session_id == "s1"
        return SimpleNamespace(
            entries={"m1": object()},
            leaf_id="leaf",
            all_entry_ids=lambda: {"m1"},
        )

    async def commit_events(self, events: list[object]) -> None:
        self.committed.extend(events)


@pytest.mark.asyncio
async def test_auto_export_warnings_persist_with_output_files() -> None:
    store = _Store()

    await persist_output_files_metadata(
        store,  # type: ignore[arg-type]
        session_id="s1",
        message_id="m1",
        files=["sessions/s1/outbox/a.pdoc"],
        export_warnings=[
            {"code": "auto_export_failed", "format": "pdf"},
            {"code": "ignored", "format": "docx"},
            {"code": "auto_export_failed", "format": "exe"},
        ],
    )

    assert len(store.committed) == 1
    entry = store.committed[0].data["entry"]
    assert entry["custom_type"] == OUTPUT_FILES_CUSTOM_TYPE
    assert entry["data"] == {
        "message_id": "m1",
        "files": ["sessions/s1/outbox/a.pdoc"],
        "export_warnings": [{"code": "auto_export_failed", "format": "pdf"}],
    }


def test_docx_style_warning_normalizes_to_fixed_public_shape() -> None:
    assert normalize_export_warnings(
        [
            {"code": "docx_style_failed", "format": "docx"},
            {"code": "docx_style_failed", "format": "../../secret", "detail": "/tmp/private"},
            {"code": "docx_style_failed", "format": ["unhashable"]},
            {"code": "unknown", "format": "docx"},
        ]
    ) == [{"code": "docx_style_failed", "format": "docx"}]


@pytest.mark.parametrize("fmt", ["docx", "pdf"])
def test_auto_export_failure_warning_has_only_public_format(fmt: str) -> None:
    assert auto_export_failure_warning(fmt) == {
        "code": "auto_export_failed",
        "format": fmt,
    }
    assert auto_export_failure_warning("invalid") is None


@pytest.mark.asyncio
async def test_repeated_output_metadata_appends_new_tree_entry() -> None:
    existing = CustomEntry(
        id="output-existing",
        parent_id="leaf-old",
        seq=7,
        custom_type=OUTPUT_FILES_CUSTOM_TYPE,
        data={
            "message_id": "m1",
            "files": ["old.pdoc"],
            "export_warnings": [{"code": "auto_export_failed", "format": "pdf"}],
        },
    )
    older = CustomEntry(
        id="output-older",
        parent_id="leaf-older",
        seq=3,
        custom_type=OUTPUT_FILES_CUSTOM_TYPE,
        data={"message_id": "m1", "files": ["older.pdoc"]},
    )
    store = _Store()
    store.load = AsyncMock(
        return_value=SimpleNamespace(
            entries={
                "m1": object(),
                "output-existing": existing,
                "output-older": older,
            },
            leaf_id="leaf-new",
            all_entry_ids=lambda: {"m1", "output-existing", "output-older"},
        )
    )

    await persist_output_files_metadata(
        store,  # type: ignore[arg-type]
        session_id="s1",
        message_id="m1",
        files=["new.pdoc"],
        export_warnings=[],
    )

    assert len(store.committed) == 1
    entry = store.committed[0].data["entry"]
    assert entry["id"] not in {"output-existing", "output-older"}
    assert entry["parent_id"] == "leaf-new"
    assert entry["data"] == {
        "message_id": "m1",
        "files": ["new.pdoc"],
        "export_warnings": [],
    }


@pytest.mark.asyncio
async def test_warning_only_metadata_is_not_dropped() -> None:
    store = _Store()

    await persist_output_files_metadata(
        store,  # type: ignore[arg-type]
        session_id="s1",
        message_id="m1",
        files=[],
        export_warnings=[{"code": "auto_export_failed", "format": "docx"}],
    )

    assert len(store.committed) == 1
    data = store.committed[0].data["entry"]["data"]
    assert data["files"] == []
    assert data["export_warnings"] == [{"code": "auto_export_failed", "format": "docx"}]


@pytest.mark.asyncio
async def test_commit_failure_returns_false_for_terminal_retry() -> None:
    store = _Store()

    async def fail_commit(_events: list[object]) -> None:
        raise RuntimeError("store unavailable")

    store.commit_events = fail_commit  # type: ignore[method-assign]
    persisted = await persist_output_files_metadata(
        store,  # type: ignore[arg-type]
        session_id="s1",
        message_id="m1",
        files=["outbox/a.docx"],
    )
    assert persisted is False


@pytest.mark.asyncio
async def test_empty_output_without_files_or_warnings_is_not_appended() -> None:
    store = _Store()
    store.load = AsyncMock()

    await persist_output_files_metadata(
        store,  # type: ignore[arg-type]
        session_id="s1",
        message_id="m1",
        files=[" "],
        export_warnings=[{"code": "unknown", "format": "pdf"}],
    )

    store.load.assert_not_awaited()
    assert store.committed == []
