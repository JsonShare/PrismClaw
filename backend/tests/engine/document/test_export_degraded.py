"""导出降级契约：手动响应头、自动日志与未知内容失败边界。"""

from __future__ import annotations

import logging
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from prismclaw.engine.document.export.auto import export_prismdoc
from prismclaw.engine.document.export.model import Run, parse_document
from prismclaw.engine.document.export.theme import get_theme
from prismclaw.schema.shared.exceptions import UnsupportedContentError


def test_cors_exposes_degradation_header():
    from fastapi.testclient import TestClient

    from prismclaw.app import create_app

    client = TestClient(create_app())
    response = client.get("/api/health", headers={"Origin": "http://localhost:5173"})
    assert response.headers["access-control-expose-headers"] == "X-PrismDoc-Export-Degraded"


def test_unknown_theme_fails_instead_of_silently_using_light():
    with pytest.raises(ValueError, match="unknown print theme"):
        get_theme("neon")


def test_unknown_node_fails_instead_of_becoming_degradation():
    with pytest.raises(UnsupportedContentError, match="unsupported block"):
        parse_document({"type": "doc", "content": [{"type": "video"}]})


def test_image_has_visible_placeholder_and_single_stable_code():
    document = parse_document(
        {
            "type": "doc",
            "content": [
                {"type": "image", "attrs": {"alt": "证据截图"}},
            ],
        }
    )
    assert document.degraded == ("image",)
    paragraph = document.blocks[0]
    assert "证据截图" in "".join(part.text for part in paragraph.parts if isinstance(part, Run))


def test_auto_export_logs_same_degradation_codes(tmp_path: Path, caplog: pytest.LogCaptureFixture):
    store = Mock()
    store.read_content.return_value = {"type": "doc", "content": []}
    outbox = tmp_path / "outbox"
    outbox.mkdir()
    source = outbox / "诉状.pdoc"
    source.write_text("{}", encoding="utf-8")

    with (
        patch("prismclaw.engine.document.export.auto.to_docx", return_value=(b"docx", ["image"])),
        caplog.at_level(logging.WARNING, logger="prismclaw.engine.document.export.auto"),
    ):
        result = export_prismdoc(
            session_root=tmp_path,
            outbox_rel="诉状.pdoc",
            store=store,
            fmt="docx",
        )

    assert result is not None and result.endswith("/outbox/诉状.docx")
    assert "codes=image" in caplog.text
    assert (outbox / "诉状.docx").read_bytes() == b"docx"
