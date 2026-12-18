"""`upload_files` 过滤判定：基准是 `split_rel_path` 清洗后的落盘名，不是原始文件名。

绕过回归：`evil.exe.` / `evil.exe ` 清洗后才是将要落盘的 `evil.exe`，只查原始名
会被尾缀绕过扩展名黑名单。非回退回归：`.DS_Store` 清洗后会变 `DS_Store`
（`split_rel_path` 剥首尾点），判定必须同时保留原始名，否则 OS 噪点文件会从
「跳过」退化成「落盘」。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from prismclaw.engine.toolkit.file.upload_pipeline import LocalSink, upload_files


class _FakeUpload:
    """duck-typed UploadInput（upload_files 只依赖 filename/content_type/read/close）。"""

    def __init__(self, filename: str, data: bytes = b"data") -> None:
        self.filename = filename
        self.content_type = "application/octet-stream"
        self._data = data
        self._pos = 0

    async def read(self, size: int = -1) -> bytes:
        if size is None or size < 0:
            chunk = self._data[self._pos :]
            self._pos = len(self._data)
            return chunk
        chunk = self._data[self._pos : self._pos + size]
        self._pos += len(chunk)
        return chunk

    async def close(self) -> None:
        return None


async def _run(tmp_path: Path, names: list[str]) -> tuple[list[dict], list[dict]]:
    dest = tmp_path / "inbox"
    dest.mkdir()
    sink = LocalSink(tmp_path, dest)
    return await upload_files([_FakeUpload(n) for n in names], sink)


@pytest.mark.parametrize(
    "name",
    ["evil.exe.", "evil.exe ", "evil.exe", "dir/evil.exe", "EVIL.EXE", "evil.EXE."],
)
async def test_blocked_ext_judged_on_cleaned_basename(tmp_path: Path, name: str) -> None:
    uploaded, skipped = await _run(tmp_path, [name])
    assert uploaded == []
    assert skipped == [{"name": name, "code": "blocked_type"}]
    assert list((tmp_path / "inbox").iterdir()) == []  # 不留半截文件


@pytest.mark.parametrize("name", [".DS_Store", "dir/.DS_Store", "__MACOSX/a.txt"])
async def test_noise_files_still_skipped(tmp_path: Path, name: str) -> None:
    """非回退回归：原始名判定不得因清洗后判定而丢失。"""
    uploaded, skipped = await _run(tmp_path, [name])
    assert uploaded == []
    assert skipped == [{"name": name, "code": "noise"}]
    assert list((tmp_path / "inbox").iterdir()) == []


async def test_normal_file_uploaded(tmp_path: Path) -> None:
    uploaded, skipped = await _run(tmp_path, ["ok.txt"])
    assert skipped == []
    assert uploaded[0]["path"] == "inbox/ok.txt"
    assert (tmp_path / "inbox" / "ok.txt").read_bytes() == b"data"
