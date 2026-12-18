"""Unified upload pipeline + UploadSink strategies.

``upload_files`` orchestrates the upload of a batch of files through a sink:
  1. pre-check each file against the blocklist / noise filter (single source
     of truth in ``upload_paths``);
  2. stream the file to the sink in fixed-size chunks;
  3. on any per-file failure, abort that file and record it as ``skipped`` —
     never abort the whole batch.

``LocalSink`` writes directly to a workspace directory (no tmp staging: a
failed write simply unlinks the partial destination).

Framework-free: the pipeline depends only on a duck-typed ``UploadInput``
(``filename`` / ``content_type`` / async ``read`` / async ``close``), which
FastAPI's ``UploadFile`` satisfies without the pipeline importing FastAPI.
"""

from __future__ import annotations

import contextlib
import logging
import os
import shutil
import uuid
from pathlib import Path
from typing import IO, Any, Protocol, runtime_checkable

from prismclaw.engine.toolkit.file.upload_paths import (
    DiskFullError,
    InvalidPathError,
    TransferFailedError,
    is_blocked_type,
    is_noise_file,
    split_rel_path,
)

logger = logging.getLogger(__name__)

# Chunk size for streaming. 4 MiB bounds per-chunk memory; the local sink
# streams straight to disk so this only caps how much of a file is held in
# memory at a time.
CHUNK_SIZE = 4 * 1024 * 1024


@runtime_checkable
class UploadInput(Protocol):
    """Duck-typed upload source. FastAPI's ``UploadFile`` conforms."""

    filename: str | None
    content_type: str | None

    async def read(self, size: int = -1) -> bytes: ...

    async def close(self) -> None: ...


class UploadSink(Protocol):
    """Strategy for placing uploaded bytes. ``begin`` → ``write_chunk``* →
    ``commit``/``abort``. ``upload_id`` is opaque to the sink (used as a
    session key)."""

    async def begin(self, upload_id: str, rel: str, total_size: int | None) -> None: ...

    async def write_chunk(self, upload_id: str, seq: int, data: bytes) -> None: ...

    async def commit(self, upload_id: str) -> dict[str, Any]: ...

    async def abort(self, upload_id: str) -> None: ...


def _new_upload_id() -> str:
    return uuid.uuid4().hex


def _claim_unique_dest(dest: Path) -> tuple[Path, IO[bytes]]:
    """原子占位落点并打开写句柄，返回 ``(落点, 句柄)``；同名则追加 `` <n>`` 序号。

    命名规则与旧 ``_unique_dest`` 一致（序号加在扩展名前：`image (1).png`），
    但"是否可用"的判定从 check-then-open 换成 ``O_CREAT|O_EXCL`` **原子占位**：
    exists 判定后 ``dest.open("wb")`` 在并发同名上传下会互相覆盖（两个请求
    同时看到"不存在"、同时打开同一落点），O_EXCL 让占位成为原子判定——
    ``FileExistsError`` 即换下一个候选，两个并发上传必然落到不同文件。
    域包的 ``save_upload_bytes`` 已有同名加序号先例。序号达上限（理论不可达）
    退回原名覆盖打开，宁可覆盖也不崩溃。
    """
    parent = dest.parent
    stem = dest.stem
    suffix = dest.suffix
    for n in range(0, 10_000):
        candidate = dest if n == 0 else parent / f"{stem} ({n}){suffix}"
        try:
            fd = os.open(candidate, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o666)
        except FileExistsError:
            continue
        return candidate, os.fdopen(fd, "wb")
    # 同目录同名文件数达上限（理论不可达），退回原名，宁可覆盖也不崩溃。
    return dest, dest.open("wb")


def _skip_code(exc: Exception) -> str:
    if isinstance(exc, DiskFullError):
        return "disk_full"
    if isinstance(exc, InvalidPathError):
        return "invalid_path"
    if isinstance(exc, TransferFailedError):
        return "transfer_failed"
    return "transfer_failed"


async def _close(uf: UploadInput) -> None:
    with contextlib.suppress(Exception):
        await uf.close()


async def _safe_abort(sink: UploadSink, upload_id: str) -> None:
    with contextlib.suppress(Exception):
        await sink.abort(upload_id)


async def upload_files(
    files: list[UploadInput],
    sink: UploadSink,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Upload ``files`` through ``sink``.

    Returns ``(uploaded, skipped)``:
      - ``uploaded``: list of ``{path, size, original_name, mime_type}``
      - ``skipped``: list of ``{name, code}`` where code is one of
        ``blocked_type`` / ``noise`` / ``disk_full`` / ``invalid_path`` /
        ``transfer_failed``.

    A per-file failure (including unexpected errors) is recorded as skipped and
    does not abort the batch. Each file's ``UploadInput`` is closed regardless
    of outcome.
    """
    uploaded: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []

    for uf in files:
        rel = (uf.filename or "file").replace("\x00", "")
        try:
            # 判定基准是 split_rel_path 清洗后**将要落盘**的 basename，而不是原始
            # 文件名：`evil.exe.` / `evil.exe ` 清洗后才是落盘的 `evil.exe`，只查
            # 原始名会被尾缀绕过扩展名黑名单。原始名判定保留为并集：清洗会剥首尾
            # 点、截断超长名（极端输入下可能丢扩展名，或把 `.DS_Store` 洗成
            # `DS_Store`），两侧取并集保证旧的拦截不回退、新的绕过被补上。
            _safe_parts, safe_basename = split_rel_path(rel)
            if is_blocked_type(rel) or is_blocked_type(safe_basename):
                skipped.append({"name": rel, "code": "blocked_type"})
                continue
            cleaned_rel = "/".join([*_safe_parts, safe_basename])
            if is_noise_file(rel) or is_noise_file(cleaned_rel):
                skipped.append({"name": rel, "code": "noise"})
                continue

            upload_id = _new_upload_id()
            try:
                await sink.begin(upload_id, rel, getattr(uf, "size", None))
                seq = 0
                while True:
                    chunk = await uf.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    await sink.write_chunk(upload_id, seq, chunk)
                    seq += 1
                result = await sink.commit(upload_id)
                result.setdefault("original_name", rel)
                result.setdefault("mime_type", uf.content_type)
                uploaded.append(result)
            except (DiskFullError, InvalidPathError, TransferFailedError) as exc:
                await _safe_abort(sink, upload_id)
                skipped.append({"name": rel, "code": _skip_code(exc)})
            except Exception as exc:
                # Unknown per-file failure: isolate it, do not crash the batch.
                await _safe_abort(sink, upload_id)
                logger.warning("upload failed unexpectedly: name=%s err=%r", rel, exc)
                skipped.append({"name": rel, "code": "transfer_failed"})
        finally:
            await _close(uf)

    return uploaded, skipped


class LocalSink:
    """``UploadSink`` that streams directly into a workspace directory.

    ``workspace_root`` 同时承担两个职责，且必须是同一个已 resolve 的根：

      * **安全边界** —— 所有落点必须在其内（symlink escape 会抛 ``InvalidPath``）；
      * **返回值基准** —— ``commit()`` 返回相对它的路径，供前端与附件解析拼接。

    落点可以在 workspace 根下任意子目录（如 ``sessions/<sid>/inbox/``）。
    ``biz_domain/`` 为已废弃布局的残留名；落点黑名单（含 ``biz_domain``）
    在 ``upload_project`` 路由侧判定，本 sink 不重复拦截。

    Path safety: ``split_rel_path`` neutralizes lexical traversal (``..`` /
    ``\\`` / control chars); an additional ``resolve().relative_to()`` check
    guards against symlink escape. Violations raise ``InvalidPath``.

    No size cap: disk pressure is enforced only via the ``DiskFull`` pre-check
    when ``total_size`` is known upfront.
    """

    def __init__(self, workspace_root: Path, dest_root: Path | None = None) -> None:
        self._workspace_root = workspace_root.expanduser().resolve()
        self._dest_root = (dest_root or workspace_root).expanduser().resolve()
        # dest_root 是落点基准，必须就在 workspace 根内——否则 begin() 通过、
        # commit() 必然在取相对路径时失败，属于构造期就能发现的配置错误。
        try:
            self._dest_root.relative_to(self._workspace_root)
        except ValueError as exc:
            raise InvalidPathError(
                f"上传落点 {self._dest_root} 不在工作区 {self._workspace_root} 内"
            ) from exc
        self._open: dict[str, dict[str, Any]] = {}

    async def begin(self, upload_id: str, rel: str, total_size: int | None) -> None:
        parts, basename = split_rel_path(rel)
        target = self._dest_root
        for part in parts:
            target = target / part
        target.mkdir(parents=True, exist_ok=True)
        dest = target / basename

        # Symlink / escape defense (split_rel_path already blocked "..").
        # 对去重前的 dest 判定即可：同名候选共用同一个已校验父目录，且
        # O_EXCL 只新建、不覆盖既有 symlink，占位后的落点必然同在安全侧。
        try:
            dest.resolve().relative_to(self._dest_root.resolve())
        except ValueError as exc:
            raise InvalidPathError(f"路径越出上传目录：{rel}") from exc

        # Disk pre-check when size is known.
        if total_size is not None and total_size > 0:
            free = shutil.disk_usage(self._dest_root).free
            if free < total_size:
                raise DiskFullError(f"磁盘空间不足：需要 {total_size} 字节，可用 {free} 字节")

        # 同名去重 + 原子占位（见 _claim_unique_dest）：并发同名上传互不覆盖。
        dest, fh = _claim_unique_dest(dest)
        self._open[upload_id] = {"fh": fh, "dest": dest, "size": 0}

    async def write_chunk(self, upload_id: str, seq: int, data: bytes) -> None:
        del seq  # ordering is enforced in-order by the pipeline; local writes need no seq check
        session = self._open.get(upload_id)
        if session is None:
            return  # already aborted; ignore
        session["fh"].write(data)
        session["size"] += len(data)

    async def commit(self, upload_id: str) -> dict[str, Any]:
        session = self._open.pop(upload_id, None)
        if session is None:
            raise InvalidPathError("上传会话不存在")
        session["fh"].close()
        dest: Path = session["dest"]
        # 返回值是 workspace 根相对路径（前端 + 附件解析都按它拼接）。
        # dest 在 begin() 已 resolve 过，因此这里也必须在**已 resolve 的**
        # workspace 根上取相对路径，否则 macOS 的 /var→/private/var 之类
        # 符号链接会让 relative_to 抛 ValueError（裸路径不匹配前缀）。
        try:
            rel_path = dest.relative_to(self._workspace_root)
        except ValueError as exc:
            raise InvalidPathError(
                f"上传落点越出工作区：{dest} 不在 {self._workspace_root} 内"
            ) from exc
        return {"path": str(rel_path), "size": session["size"]}

    async def abort(self, upload_id: str) -> None:
        session = self._open.pop(upload_id, None)
        if session is None:
            return
        with contextlib.suppress(Exception):
            session["fh"].close()
        with contextlib.suppress(Exception):
            session["dest"].unlink(missing_ok=True)
