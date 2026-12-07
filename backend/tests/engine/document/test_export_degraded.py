"""导出降级契约：手动响应头、自动日志与未知内容失败边界。"""

from __future__ import annotations

import logging
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from prismclaw.engine.document.export.auto import export_prismdoc
from prismclaw.engine.document.export.model import UnsupportedContentError, parse_document


def test_cors_exposes_degradation_header():
    source = Path(__file__).resolve().parents[3] / "src/prismclaw/app/__init__.py"
    text = source.read_text(encoding="utf-8")
    assert 'expose_headers=["X-PrismDoc-Export-Degraded"]' in text


def test_unknown_node_fails_instead_of_becoming_degradation():
    with pytest.raises(UnsupportedContentError, match="unsupported block"):
        parse_document({"type": "doc", "content": [{"type": "video"}]})


def test_image_has_visible_placeholder_and_single_stable_code():
    document = parse_document({"type": "doc", "content": [
        {"type": "image", "attrs": {"alt": "证据截图"}},
    ]})
    assert document.degraded == ("image",)
    assert "证据截图" in document.blocks[0].text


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
