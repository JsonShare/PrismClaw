from __future__ import annotations

import json
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from prismclaw.engine.toolkit.file import read_image
from prismclaw.schema.config.config import VisionConfig
from prismclaw.schema.llm.provider_types import ModelEntry, ProviderConfig


class _FakeResponse:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload

    def read(self) -> bytes:
        return json.dumps(self._payload).encode("utf-8")

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None


@pytest.fixture
def vision_config() -> VisionConfig:
    return VisionConfig(
        model="deepseek_v41_flash",
        api_key="test-key",
        base_url="http://vision.test/v1",
    )


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ({"enable_thinking": False}, False),
        ({"enable_thinking": True}, True),
        ({}, None),
        ({"disable_thinking": True}, False),
    ],
)
def test_vision_request_sends_configured_enable_thinking(
    monkeypatch: pytest.MonkeyPatch,
    vision_config: VisionConfig,
    raw: dict[str, Any],
    expected: bool | None,
) -> None:
    monkeypatch.setattr(read_image, "_vision_config", vision_config)
    monkeypatch.setattr(
        read_image,
        "compress_for_vision_bytes",
        lambda _data, ext: (b"compressed", "image/jpeg"),
    )
    provider = ProviderConfig(
        base_url=vision_config.base_url,
        models={vision_config.model: ModelEntry.model_validate(raw)},
    )
    settings = SimpleNamespace(models=SimpleNamespace(providers={"vision": provider}))
    monkeypatch.setattr(read_image, "load_settings", lambda: settings)
    captured: dict[str, Any] = {}

    def fake_urlopen(req: urllib.request.Request, timeout: float) -> _FakeResponse:
        captured["payload"] = json.loads(req.data.decode("utf-8"))
        captured["timeout"] = timeout
        return _FakeResponse(
            {
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"content": "转录正文"},
                    }
                ]
            }
        )

    monkeypatch.setattr(read_image.urllib.request, "urlopen", fake_urlopen)

    text, error = read_image._vision_chat(
        "转录",
        b"original",
        ext="jpg",
        timeout=30,
        label="page.jpg",
    )

    assert error is None
    assert text == "转录正文"
    if expected is None:
        assert "chat_template_kwargs" not in captured["payload"]
    else:
        assert captured["payload"]["chat_template_kwargs"] == {"enable_thinking": expected}


def test_truncated_vision_output_keeps_partial_text(
    monkeypatch: pytest.MonkeyPatch, vision_config: VisionConfig
) -> None:
    monkeypatch.setattr(read_image, "_vision_config", vision_config)
    monkeypatch.setattr(
        read_image,
        "compress_for_vision_bytes",
        lambda _data, ext: (b"compressed", "image/jpeg"),
    )
    monkeypatch.setattr(read_image, "_resolve_enable_thinking", lambda **_kwargs: False)
    monkeypatch.setattr(
        read_image,
        "_post_vision",
        lambda *_args, **_kwargs: {
            "choices": [
                {
                    "finish_reason": "length",
                    "message": {"content": "已识别的前半页"},
                }
            ]
        },
    )

    text, error = read_image._vision_chat(
        "转录",
        b"original",
        ext="jpg",
        timeout=30,
        label="page.jpg",
    )

    assert text == "已识别的前半页"
    assert error is not None
    assert "截断" in error


def test_office_ocr_failure_block_keeps_partial_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from prismclaw.engine.toolkit.file import read_office

    monkeypatch.setattr(read_office, "record_vision_attempt", lambda *_args: None)
    monkeypatch.setattr(
        read_office,
        "ocr_image",
        lambda *_args, **_kwargs: ("已识别的前半页", "输出被截断"),
    )

    blocks = read_office._ocr_from_jpeg(
        1,
        b"jpeg",
        target=tmp_path / "page.json",
        workspace_path=tmp_path,
        source_rel="sessions/s1/inbox/a.pdf",
        deadline=0,
    )

    assert len(blocks) == 1
    assert blocks[0].kind == "unsupported"
    assert "输出被截断" in blocks[0].text
    assert "已识别的前半页" in blocks[0].text
    assert "不得当作完整页面" in blocks[0].text
