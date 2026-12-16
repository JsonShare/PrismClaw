"""DocumentStore：append-only 事件日志 + 派生缓存 + 批次 / 引用快照（§3.6）。

真相源只有 ``events.jsonl``；``meta.json`` 是身份与 HEAD 指针，
``head.cache.json`` 是可随时由 :func:`replay` 重建的派生缓存。

并发：同一 docId 的写入由进程内 RLock 串行化（CAS 的前提）；跨进程由
``meta.headRevision`` 的 CAS + 原子替换兜底。
"""

from __future__ import annotations

import json
import os
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, cast

from prismclaw.schema.document import DocQuote, JSONNode, PrismDoc, ReviewBatch

from .apply import replay
from .errors import DocumentError

DOC_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

__all__ = [
    "DOC_ID_RE",
    "DocumentStore",
    "utc_now",
    "new_doc_id",
    "new_batch_id",
    "new_quote_id",
]

_LOCKS: dict[str, threading.RLock] = {}
_LOCKS_GUARD = threading.Lock()


def _lock_for(path: Path) -> threading.RLock:
    key = str(path)
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(key, threading.RLock())


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def new_doc_id() -> str:
    return "doc_" + uuid.uuid4().hex[:12]


def new_batch_id() -> str:
    return "b_" + uuid.uuid4().hex[:12]


def new_quote_id() -> str:
    return "q_" + uuid.uuid4().hex[:12]


class DocumentStore:
    """一个 docId 目录的读写门面；不持有鉴权与会话概念（归属在 meta 里）。"""

    def __init__(self, doc_dir: Path) -> None:
        self.doc_dir = doc_dir
        self.meta_path = doc_dir / "meta.json"
        self.events_path = doc_dir / "events.jsonl"
        self.head_path = doc_dir / "head.cache.json"
        self.review_dir = doc_dir / "review"
        self.quotes_dir = doc_dir / "quotes"
        self.lock = _lock_for(doc_dir.resolve())

    @staticmethod
    def _atomic_write(path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)

    def exists(self) -> bool:
        return self.meta_path.is_file()

    # ── meta ──────────────────────────────────────────────────────────
    def read_meta(self) -> PrismDoc:
        if not self.meta_path.is_file():
            raise DocumentError("DOC_NOT_FOUND", 404, docId=self.doc_dir.name)
        return PrismDoc.model_validate_json(self.meta_path.read_text(encoding="utf-8"))

    def write_meta(self, doc: PrismDoc) -> None:
        self._atomic_write(self.meta_path, doc.model_dump_json(indent=2))

    # ── events（唯一真相源） ──────────────────────────────────────────
    def _read_all_events(self) -> list[dict[str, Any]]:
        if not self.events_path.is_file():
            return []
        out: list[dict[str, Any]] = []
        for line in self.events_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                out.append(json.loads(line))
        return out

    def read_events(self, since: int = 0) -> list[dict[str, Any]]:
        return [e for e in self._read_all_events() if int(e.get("seq", 0)) > since]

    def append_event(self, event: dict[str, Any]) -> None:
        self.doc_dir.mkdir(parents=True, exist_ok=True)
        with self.events_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(event, ensure_ascii=False) + "\n")

    # ── 派生缓存 ──────────────────────────────────────────────────────
    def read_head(self) -> JSONNode | None:
        if not self.head_path.is_file():
            return None
        return cast("JSONNode | None", json.loads(self.head_path.read_text(encoding="utf-8")))

    def write_head(self, content: JSONNode) -> None:
        self._atomic_write(
            self.head_path,
            json.dumps(content, ensure_ascii=False, separators=(",", ":")),
        )

    def invalidate_head(self) -> None:
        self.head_path.unlink(missing_ok=True)

    def read_content(self) -> JSONNode:
        """缓存优先；缓存缺失则从事件日志重放（head.cache 永远不是真相源）。"""
        cached = self.read_head()
        if cached is not None:
            return cached
        return replay(self._read_all_events())

    # ── ReviewBatch ───────────────────────────────────────────────────
    def write_batch(self, batch: ReviewBatch) -> None:
        self._atomic_write(
            self.review_dir / f"{batch.id}.json", batch.model_dump_json(indent=2)
        )

    def read_batch(self, batch_id: str) -> ReviewBatch | None:
        path = self.review_dir / f"{batch_id}.json"
        if not path.is_file():
            return None
        return ReviewBatch.model_validate_json(path.read_text(encoding="utf-8"))

    def pending_batch(self) -> ReviewBatch | None:
        if not self.review_dir.is_dir():
            return None
        for path in sorted(self.review_dir.glob("*.json")):
            batch = ReviewBatch.model_validate_json(path.read_text(encoding="utf-8"))
            if batch.status == "pending":
                return batch
        return None

    # ── DocQuote 独立只读快照（§16.3，抗 compaction） ─────────────────
    def write_quote(self, quote: DocQuote, snapshot: JSONNode) -> None:
        payload = {"quote": quote.model_dump(by_alias=True), "snapshot": snapshot}
        self._atomic_write(
            self.quotes_dir / f"{quote.quoteId}.json",
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        )

    def read_quote(self, quote_id: str) -> tuple[DocQuote, JSONNode] | None:
        path = self.quotes_dir / f"{quote_id}.json"
        if not path.is_file():
            return None
        raw = json.loads(path.read_text(encoding="utf-8"))
        return DocQuote.model_validate(raw["quote"]), raw["snapshot"]

    # ── snapshot compaction（§15 / P1-07） ────────────────────────────
    def compact(
        self,
        *,
        max_events: int = 50,
        max_bytes: int = 200 * 1024,
        keep: int = 10,
    ) -> bool:
        """把前缀事件折叠成一条 ``kind=snapshot`` 事件。

        关键点：折叠不新增提交、不改 ``headRevision``、不动 meta 与
        head.cache。折叠后 ``snapshot.resultHash`` 等于被折叠区间最后一条
        事件的 ``resultHash``，所以后续事件的 ``parentHash`` 链仍然成立；
        ``quotes/`` 下的独立快照不参与折叠（§16.3）。
        """
        with self.lock:
            if not self.events_path.is_file():
                return False
            raw = self._read_all_events()
            size = self.events_path.stat().st_size
            if len(raw) <= max_events and size <= max_bytes:
                return False
            if len(raw) <= keep + 1:
                return False
            fold, tail = raw[:-keep], raw[-keep:]
            content = replay(fold)
            last = fold[-1]
            snapshot = {
                "seq": last["seq"],
                "docId": last["docId"],
                "sessionId": last["sessionId"],
                "messageId": last["messageId"],
                "actor": "system",
                "baseRevision": 0,
                "patches": [{"op": "create_doc", "content": content}],
                "batchId": None,
                "parentHash": fold[0].get("parentHash", ""),
                "resultHash": last["resultHash"],
                "ts": last["ts"],
                "kind": "snapshot",
            }
            payload = "\n".join(
                json.dumps(e, ensure_ascii=False) for e in [snapshot, *tail]
            )
            self._atomic_write(self.events_path, payload + "\n")
            return True
