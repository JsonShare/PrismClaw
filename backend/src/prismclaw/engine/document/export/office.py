"""OfficeCLI 进程边界：创建、分批写入、关闭与 OOXML schema 校验。"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

__all__ = ["ExportError", "OfficeCLI", "officecli"]

_TIMEOUT_SECONDS = 60
_BATCH_SIZE = 200


class ExportError(RuntimeError):
    """OfficeCLI 调用失败、超时或未产出有效文件。"""


def officecli() -> tuple[str, dict[str, str]]:
    exe = shutil.which("officecli")
    if not exe:
        raise ExportError("officecli 未安装：$PATH 上找不到 officecli")
    return exe, {**os.environ, "OFFICECLI_RESIDENT_FLUSH": "each"}


def _payload(output: str) -> dict[str, Any] | None:
    start = output.find("{")
    if start < 0:
        return None
    try:
        value = json.loads(output[start:])
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def _failure_detail(payload: dict[str, Any] | None) -> str:
    if not payload:
        return ""
    data = payload.get("data")
    if not isinstance(data, dict):
        return str(payload.get("error") or "")
    results = data.get("results")
    if not isinstance(results, list):
        return str(payload.get("error") or "")
    for index, result in enumerate(results):
        if not isinstance(result, dict) or result.get("success") is not False:
            continue
        # 先落到局部变量再收窄：mypy 无法把 result.get(...) 两次调用的结果
        # 当成同一个值来证明非 None，写成一行会让它报 union-attr。
        raw_item = result.get("item")
        item: dict[str, Any] = raw_item if isinstance(raw_item, dict) else {}
        target = item.get("path") or item.get("parent") or ""
        command = item.get("command") or ""
        return (
            f"item {index} {command} {target}: "
            f"{result.get('error') or payload.get('error') or 'unknown error'}"
        )
    return str(payload.get("error") or "")


class OfficeCLI:
    def __init__(
        self,
        exe: str,
        env: dict[str, str],
        docx_path: Path,
        batch_path: Path,
    ) -> None:
        self._exe = exe
        self._env = env
        self._docx_path = docx_path
        self._batch_path = batch_path

    def _run(self, args: list[str], context: str) -> str:
        try:
            proc = subprocess.run(
                [self._exe, *args],
                capture_output=True,
                text=True,
                timeout=_TIMEOUT_SECONDS,
                check=False,
                env=self._env,
            )
        except subprocess.TimeoutExpired as exc:
            raise ExportError(f"officecli {context} timed out after {_TIMEOUT_SECONDS}s") from exc
        output = (proc.stdout or "") + (proc.stderr or "")
        payload = _payload(output)
        if proc.returncode != 0 or (payload and payload.get("success") is False):
            detail = _failure_detail(payload) or output.strip()[-2000:]
            raise ExportError(f"officecli {context} failed: {detail}")
        return output

    def create(self) -> None:
        self._run(["create", str(self._docx_path), "--json"], "create")

    def batch(self, batch_number: int, commands: list[dict[str, Any]]) -> None:
        self._batch_path.write_text(
            json.dumps(commands, ensure_ascii=False),
            encoding="utf-8",
        )
        self._run(
            [
                "batch",
                str(self._docx_path),
                "--input",
                str(self._batch_path),
                "--json",
                "--stop-on-error",
            ],
            f"batch {batch_number} ({len(commands)} commands)",
        )

    def close(self) -> None:
        self._run(["close", str(self._docx_path), "--json"], "close")

    def validate(self) -> None:
        self._run(["validate", str(self._docx_path), "--json"], "validate")


def run_batches(cli: OfficeCLI, commands: tuple[dict[str, Any], ...]) -> None:
    for offset in range(0, len(commands), _BATCH_SIZE):
        batch_number = offset // _BATCH_SIZE + 1
        cli.batch(batch_number, list(commands[offset : offset + _BATCH_SIZE]))
