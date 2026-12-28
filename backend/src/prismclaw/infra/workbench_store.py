"""工作台元数据信封的读写/锁/扫描（infra 层）。

唯一实现：核心受控写入通道（``PUT /api/workspaces/{id}/workbench-meta``）与
有后端域（legal）共用同一套锁与原子写，禁止各自再写一份。

依赖方向：infra → schema（c8 允许），不依赖 app。
"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel

from prismclaw.infra.workspace_paths import WORKBENCH_META_FILENAME, iter_workspace_dirs
from prismclaw.schema.content.workbench import (
    ENVELOPE_CORRUPT_JSON,
    ENVELOPE_INVALID,
    EnvelopeValidationError,
    WorkbenchEnvelope,
    is_future_envelope,
    migrate_envelope,
    validate_envelope,
)

LoadStatus = Literal["ok", "missing", "corrupt", "future"]


@dataclass(frozen=True)
class EnvelopeLoadResult:
    """``load_envelope`` 的四态结果（不抛异常、不崩溃）。"""

    status: LoadStatus
    envelope: WorkbenchEnvelope | None = None
    raw: dict[str, Any] | None = None
    error: str | None = None
    error_code: str | None = None


@dataclass(frozen=True)
class ScannedEnvelope:
    """``scan_envelopes`` 的单条结果（``status`` 为加载态，``missing`` 不返回）。"""

    id: str
    status: LoadStatus
    envelope: WorkbenchEnvelope | None
    raw: dict[str, Any] | None
    error: str | None
    error_code: str | None


def envelope_path(ws_dir: Path) -> Path:
    return ws_dir / WORKBENCH_META_FILENAME


# 进程内写锁：key = ws_dir.resolve()。单锁无嵌套（受控写入只持这一把锁）。
_LOCKS_GUARD = threading.Lock()
_LOCKS: dict[Path, threading.Lock] = {}


@contextlib.contextmanager
def workbench_write_lock(ws_dir: Path) -> Iterator[None]:
    key = ws_dir.resolve()
    with _LOCKS_GUARD:
        lock = _LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _LOCKS[key] = lock
    with lock:
        yield


def load_envelope(ws_dir: Path) -> EnvelopeLoadResult:
    """读取信封：``missing`` / ``corrupt`` / ``future`` / ``ok``（迁移后）。"""
    path = envelope_path(ws_dir)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return EnvelopeLoadResult(status="missing")
    except UnicodeDecodeError as exc:
        # 非法 UTF-8 字节：属 ValueError 而非 OSError，必须显式兜底为 corrupt。
        return EnvelopeLoadResult(
            status="corrupt", error=str(exc), error_code=ENVELOPE_CORRUPT_JSON
        )
    except OSError as exc:
        return EnvelopeLoadResult(status="corrupt", error=str(exc), error_code=ENVELOPE_INVALID)
    try:
        raw = json.loads(text)
    except ValueError as exc:
        return EnvelopeLoadResult(
            status="corrupt", error=str(exc), error_code=ENVELOPE_CORRUPT_JSON
        )
    if not isinstance(raw, dict):
        return EnvelopeLoadResult(
            status="corrupt",
            error="envelope must be a JSON object",
            error_code=ENVELOPE_INVALID,
        )
    if is_future_envelope(raw):
        # 更高版本：保留原始内容供只读展示，不迁移、不覆盖。
        return EnvelopeLoadResult(status="future", raw=raw)
    try:
        migrated = dict(migrate_envelope(raw))
        env = validate_envelope(migrated)
    except EnvelopeValidationError as exc:
        return EnvelopeLoadResult(status="corrupt", raw=raw, error=exc.message, error_code=exc.code)
    return EnvelopeLoadResult(status="ok", envelope=env, raw=migrated)


def write_envelope_atomic(ws_dir: Path, env: BaseModel) -> None:
    """原子写信封：同目录临时文件 + ``os.replace``（``model_dump()`` 保留未知字段）。

    形参放宽到 ``BaseModel``：核心 ``WorkbenchEnvelope`` 与有后端域的独立同构模型
    （如 legal ``CaseEnvelope``，组合复用而非继承）都可落盘，函数只依赖 ``model_dump()``。
    """
    path = envelope_path(ws_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=".workbench.", suffix=".tmp")
    try:
        try:
            handle = os.fdopen(fd, "w", encoding="utf-8")
        except BaseException:
            os.close(fd)
            raise
        with handle:
            handle.write(json.dumps(env.model_dump(), ensure_ascii=False, indent=2))
        os.replace(tmp_name, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise


def scan_envelopes(user_root: Path, *, domain: str | None = None) -> list[ScannedEnvelope]:
    """扫描 user_root 下所有自定义工作区的信封（跳过系统目录/保留名/非法名）。

    ``domain`` 非空时按信封 ``domain`` 过滤；``corrupt`` 条目若原始 JSON 可解析
    出 ``domain`` 也参与过滤（无法归属的损坏条目只在无过滤时返回）。
    """
    results: list[ScannedEnvelope] = []
    for wid, ws_dir in iter_workspace_dirs(user_root):
        result = load_envelope(ws_dir)
        if result.status == "missing":
            continue
        if domain:
            entry_domain = (
                result.envelope.domain
                if result.envelope is not None
                else (result.raw or {}).get("domain")
            )
            if entry_domain != domain:
                continue
        results.append(
            ScannedEnvelope(
                id=wid,
                status=result.status,
                envelope=result.envelope,
                raw=result.raw,
                error=result.error,
                error_code=result.error_code,
            )
        )
    return results
