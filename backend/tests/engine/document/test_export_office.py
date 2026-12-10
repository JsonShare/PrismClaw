"""OfficeCLI 生命周期、分批与失败闭环测试。"""

from __future__ import annotations

import math
import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from prismclaw.engine.document.export.compile import compile_document
from prismclaw.engine.document.export.model import parse_document
from prismclaw.engine.document.export.office import ExportError, OfficeCLI, run_batches
from prismclaw.engine.document.export.theme import LIGHT
from prismclaw.engine.document.export import ooxml


def _p(text: str) -> dict[str, Any]:
    return {"type": "paragraph", "content": [{"type": "text", "text": text}]}


def _large_document() -> dict[str, Any]:
    rows = [
        {
            "type": "tableRow",
            "content": [
                {"type": "tableCell", "content": [_p(f"单元格 {row}-{col}")]}
                for col in range(10)
            ],
        }
        for row in range(10)
    ]
    return {
        "type": "doc",
        "content": [
            *[_p(f"段落 {index}") for index in range(500)],
            {"type": "table", "content": rows},
        ],
    }


def test_large_document_uses_fixed_batches_not_one_process_per_paragraph(tmp_path: Path):
    commands = compile_document(parse_document(_large_document()), LIGHT)
    calls: list[list[str]] = []

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, '{"success":true}', "")

    cli = OfficeCLI("officecli", {}, tmp_path / "d.docx", tmp_path / "batch.json")
    with patch("prismclaw.engine.document.export.office.subprocess.run", side_effect=fake_run):
        cli.create()
        run_batches(cli, commands)
        cli.close()
        cli.validate()

    expected_batches = math.ceil(len(commands) / 200)
    assert len([cmd for cmd in calls if "batch" in cmd]) == expected_batches
    assert len(calls) == expected_batches + 3  # create + N batch + close + validate
    assert len(calls) < 15
    assert len(calls) < 500
    assert all(
        len(__import__("json").loads(Path(cmd[cmd.index("--input") + 1]).read_text())) <= 200
        for cmd in calls if "batch" in cmd
    )


def test_batch_failure_has_batch_item_and_path(tmp_path: Path):
    cli = OfficeCLI("officecli", {}, tmp_path / "d.docx", tmp_path / "batch.json")
    failure = (
        '{"success":false,"data":{"results":[{"index":4,"success":false,'
        '"error":"Path not found: /body/p[9]",'
        '"item":{"command":"set","path":"/body/p[9]"}}]}}'
    )
    result = subprocess.CompletedProcess([], 1, failure, "")
    with patch("prismclaw.engine.document.export.office.subprocess.run", return_value=result):
        with pytest.raises(ExportError) as exc:
            cli.batch(2, [{"command": "set", "path": "/body/p[9]"}])
    message = str(exc.value)
    assert "batch 2" in message
    assert "item 0" in message
    assert "/body/p[9]" in message
    assert "Path not found" in message


def test_to_docx_failure_closes_and_cleans_temporary_docx():
    captured: dict[str, Any] = {}

    class FakeCLI:
        def __init__(self, exe: str, env: dict[str, str], path: Path, batch_path: Path):
            captured["path"] = path
            captured["closes"] = 0

        def create(self) -> None:
            captured["path"].write_bytes(b"partial")

        def close(self) -> None:
            captured["closes"] += 1

    with (
        patch.object(ooxml, "OfficeCLI", FakeCLI),
        patch.object(ooxml, "officecli", return_value=("officecli", {})),
        patch.object(ooxml, "run_batches", side_effect=ExportError("batch 1 failed")),
        pytest.raises(ExportError, match="batch 1 failed"),
    ):
        ooxml.to_docx({"type": "doc", "content": [_p("正文")]})

    assert captured["closes"] == 1
    assert not captured["path"].exists()
    assert not captured["path"].parent.exists()
