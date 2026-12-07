"""PrismDoc JSONContent → 原生 Word OOXML 的唯一导出入口。

内容映射见 :mod:`model`，命令规划见 :mod:`compile`，进程生命周期见
:mod:`office`。本模块只负责编排：解析 → 编译 → 分批写入 → 关闭 → 回读校验。
导出端点与自动导出共用此入口，不经过 Markdown 或任何文档后处理。
"""

from __future__ import annotations

import contextlib
import tempfile
from pathlib import Path

from prismclaw.schema.document import JSONNode

from .compile import compile_document
from .model import parse_document
from .office import ExportError, OfficeCLI, officecli, run_batches
from .theme import get_theme
from .verify import verify_docx

__all__ = ["ExportError", "to_docx"]


def to_docx(content: JSONNode, *, theme: str = "light") -> tuple[bytes, list[str]]:
    """返回 ``(docx 字节, 显式降级代码)``；内容不一致时拒绝返回文件。"""
    document = parse_document(content)
    print_theme = get_theme(theme)
    compiled = compile_document(document, print_theme)
    exe, env = officecli()

    with tempfile.TemporaryDirectory(prefix="prismdoc_export_") as tmp:
        root = Path(tmp)
        docx_path = root / "document.docx"
        cli = OfficeCLI(exe, env, docx_path, root / "batch.json")
        closed = False
        try:
            cli.create()
            run_batches(cli, compiled.commands)
            cli.close()
            closed = True
            cli.validate()
            verify_docx(docx_path, document)
            if not docx_path.is_file() or docx_path.stat().st_size == 0:
                raise ExportError("officecli 未生成非空 docx")
            return docx_path.read_bytes(), list(compiled.degraded)
        finally:
            if not closed:
                with contextlib.suppress(ExportError):
                    cli.close()
