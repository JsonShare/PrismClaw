"""P4-05：按产出侧显式声明把 PrismDoc 自动导出一次（方案 §9）。

导出结果是 outbox 里的交付物附件，**不是第二种可编辑源**：不登记
document_ref、不进 PrismDoc 内核、不影响 revision 与 ReviewBatch。
PDF 仍走 soffice；转换失败由调用方记录并 fail-open 到手动导出。
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from prismclaw.lib.office.convert import convert_bytes
from prismclaw.schema.document import PRISMDOC_EXTENSION

from .ooxml import to_docx

if TYPE_CHECKING:
    from prismclaw.engine.document.store import DocumentStore

__all__ = ["export_prismdoc"]
logger = logging.getLogger(__name__)


def export_prismdoc(
    *,
    session_root: Path,
    outbox_rel: str,
    store: DocumentStore,
    fmt: Literal["docx", "pdf"],
    before_write: Callable[[], None] | None = None,
) -> str | None:
    """返回交付物相对键 ``sessions/<sid>/outbox/<标题>.<fmt>``。

    所有 IO（读派生 content、officecli、soffice、写 outbox）都在这个同步函数
    内完成，由 delivery 层放进 ``asyncio.to_thread``，不阻塞事件循环。
    """
    rel = Path(outbox_rel)
    if rel.is_absolute() or ".." in rel.parts or rel.suffix != PRISMDOC_EXTENSION:
        return None
    target_rel = rel.with_suffix(f".{fmt}")

    docx_bytes, degraded = to_docx(store.read_content(), theme="light")
    if degraded:
        logger.warning(
            "PrismDoc auto-export degraded session=%s source=%s format=%s codes=%s",
            session_root.name,
            outbox_rel,
            fmt,
            ",".join(degraded),
        )
    if fmt == "pdf":
        payload = convert_bytes(docx_bytes, target_rel.with_suffix(".docx").name, "pdf")
    else:
        payload = docx_bytes

    outbox_root = session_root / "outbox"
    out = outbox_root / target_rel

    def _check_parent_links() -> None:
        current = outbox_root
        for part in target_rel.parts[:-1]:
            current = current / part
            if current.is_symlink():
                raise ValueError("export_parent_symlink")

    _check_parent_links()
    out.parent.mkdir(parents=True, exist_ok=True)
    _check_parent_links()
    if before_write is not None:
        before_write()
    out.write_bytes(payload)
    return f"sessions/{session_root.name}/outbox/{target_rel.as_posix()}"
