"""默认文稿产出落地（§5.2 / P3-02）：outbox 里的 .pdoc → PrismDoc 实体。

AI 按 workspace 段的规则把默认文稿写成 ``outbox/<标题>.pdoc``（正文 Markdown）；
这里只做「读 Markdown → create_doc 提交 → 开 pending 批次」，不堵不删 outbox
原文件。落库与发帧属 delivery 层，留在 chat_runner。

P4-05 的格式声明同样在产出侧：AI 在用户明确要 Word / PDF 时另写一份纯文本
``<标题>.pdoc.export``，由 :func:`read_export_request` 只读解析；意图判定交给
LLM 的显式产出，不用正则猜用户消息。
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from prismclaw.infra.workspace_paths import DOCUMENTS_DIR_NAME
from prismclaw.schema.document import PRISMDOC_EXTENSION, PrismDoc, ReviewBatch

from .commit import create_document, open_batch
from .markdown import markdown_to_nodes
from .store import DocumentStore

EXPORT_REQUEST_SUFFIX = PRISMDOC_EXTENSION + ".export"

__all__ = [
    "EXPORT_REQUEST_SUFFIX",
    "materialize_prismdoc",
    "read_export_request",
    "split_prismdoc_keys",
]


def split_prismdoc_keys(
    final_output_files: list[str],
    outbox_baseline: dict[str, Any],
) -> tuple[list[str], list[str]]:
    """返回 ``(本轮新建的 .pdoc, 同名重写的 .pdoc)``。

    系统只登记新建标题：同一标题若在本轮基线里已存在，说明是整篇重写，
    应走 ``document.patch``；再 materialize 一份会另起 docId，右栏用户已
    确认的手改不再跟随。换标题写第二份文稿仍合法（新文件名不在基线里）。
    """
    baseline_names = {Path(k).name for k in outbox_baseline}
    created: list[str] = []
    rewritten: list[str] = []
    for f in final_output_files:
        if not f.endswith(PRISMDOC_EXTENSION):
            continue
        (rewritten if Path(f).name in baseline_names else created).append(f)
    return created, rewritten


def read_export_request(
    *, session_root: Path, outbox_rel: str
) -> Literal["docx", "pdf"] | None:
    """读 AI 产出侧的格式声明（§9 / P4-05）；缺失 / 非法一律返回 None。

    fail-open 到手动导出：AI 漏写声明时不影响 PrismDoc 本身，用户仍可在右栏
    点导出。声明文件不作为交付物展示，由 delivery 层按后缀过滤。
    """
    rel = Path(outbox_rel)
    if rel.is_absolute() or ".." in rel.parts or rel.suffix != PRISMDOC_EXTENSION:
        return None
    source = session_root / "outbox" / rel.with_suffix(EXPORT_REQUEST_SUFFIX)
    try:
        raw = source.read_text(encoding="utf-8").strip().lower()
    except OSError:
        return None
    if raw == "docx":
        return "docx"
    if raw == "pdf":
        return "pdf"
    return None


def materialize_prismdoc(
    *,
    session_root: Path,
    session_id: str,
    user_id: str,
    workspace_id: str,
    message_id: str,
    outbox_rel: str,
    before_create: Callable[[], None] | None = None,
) -> tuple[DocumentStore, PrismDoc, dict[str, Any], ReviewBatch] | None:
    """返回 ``(store, meta, envelope, batch)``；非法 / 空 / 读取失败返回 ``None``。

    ``outbox_rel`` 是 outbox 目录内的相对路径，必须收敛在其中，禁止路径穿越。
    """
    rel = Path(outbox_rel)
    if rel.is_absolute() or ".." in rel.parts or rel.suffix != PRISMDOC_EXTENSION:
        return None
    source = session_root / "outbox" / rel
    try:
        if not source.is_file():
            return None
        markdown = source.read_text(encoding="utf-8")
    except OSError:
        return None
    if not markdown.strip():
        return None

    if before_create is not None:
        before_create()
    content, _ = markdown_to_nodes(markdown)
    store, meta, _result, envelope = create_document(
        session_root / DOCUMENTS_DIR_NAME,
        session_id=session_id,
        owner_user_id=user_id,
        workspace_id=workspace_id,
        title=rel.stem,
        message_id=message_id,
        content=content,
        source_path=rel.as_posix(),
    )
    batch = open_batch(
        store, message_id=message_id, base_revision=0, event_seqs=[1]
    )
    return store, meta, envelope, batch
