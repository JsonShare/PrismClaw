"""PrismDoc → 真 OOXML（.docx）由项目内置的 **officecli** 生成（P4-01 / C11）。

链路：JSONContent --doc_to_markdown(I5 只读派生)--> Markdown
     --officecli add --type markdown--> 原生 Word 元素
     --officecli batch set /styles/* + /body/sectPr--> 服务端打印令牌
     --officecli batch set /body/p[*] + /body/tbl[*]--> 段落缩进 / 表格样式。

不使用 python-docx 逐节点拼 OOXML：复用 officecli 的 markdown 展开与
样式 API，不再维护第二套映射表。导出端点运行在 **app 容器**
（``deploy/app/Dockerfile``），该镜像已内置 officecli —— 与
``deploy/runtime/Dockerfile`` 共用 ``deploy/scripts/install-officecli.sh``
（构建上下文同为仓库根，版本与架构哈希单一维护）。
``shutil.which`` 找不到时抛 ``ExportError``。

审阅 mark 天然不进导出：``doc_to_markdown`` 只产出文本与排版语法，
insertion / deletion 是编辑器审阅态，不是交付文档内容。
officecli 的已知限制（link / image / highlight / underline / textAlign 降级）
显式回报 ``EXPORT_DEGRADED``；交给他之前先剥掉不认的 ==高亮== 语法，
避免把字面等号写进 Word。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from prismclaw.engine.document.markdown import doc_to_markdown
from prismclaw.schema.document import JSONNode

from .theme import PrintTheme, get_theme

__all__ = ["ExportError", "to_docx"]

_TIMEOUT = 60
_ROW_RE = re.compile(r"/tr\[(\d+)\]/")


class ExportError(RuntimeError):
    """officecli 调用失败（缺二进制 / 命令失败 / 未产出文件）。"""


def _run(cmd: list[str], env: dict[str, str]) -> str:
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=_TIMEOUT,
        check=False,
        env=env,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise ExportError(f"officecli {cmd[1]} failed: {detail}")
    out = proc.stdout or ""
    try:
        payload = json.loads(out)
    except (ValueError, TypeError):
        return out
    if isinstance(payload, dict) and payload.get("success") is False:
        raise ExportError(f"officecli {cmd[1]} failed: {payload.get('error')}")
    return out


def _query(exe: str, docx: Path, selector: str, env: dict[str, str]) -> list[dict[str, Any]]:
    """读回 officecli 元素列表；warning 行可能先于 JSON，从首个 ``{`` 起解析。"""
    out = _run([exe, "query", str(docx), selector, "--json"], env)
    start = out.find("{")
    if start < 0:
        return []
    payload = json.loads(out[start:])
    results = (payload.get("data") or {}).get("results") or []
    return [r for r in results if isinstance(r, dict) and r.get("type") == selector]


_UNSUPPORTED_INLINE_RE = re.compile(r"==([^=]+)==")


def _strip_unsupported_inline(markdown: str) -> str:
    """剥离 officecli 不渲染的 ==高亮== 语法，只留正文。

    doc_to_markdown 同时供 <document-context> 使用，语义上必须保留高亮标记；
    只有导出链降级为纯文本，否则 Word 里会出现字面等号。
    """
    return _UNSUPPORTED_INLINE_RE.sub(r"\1", markdown)


def _detect_degraded(content: JSONNode) -> list[str]:
    """遍历 mark / attrs，记账导出会丢失的格式。

    link / image 降级为可见文本；textAlign 无 Markdown 语法；underline 无语法；
    highlight 的 ==标记== 不被 officecli 渲染、导出链会剥成纯文本。
    这四类都不静默丢弃，由响应头 X-PrismDoc-Export-Degraded 回报。
    """
    found: set[str] = set()

    def walk(node: dict[str, Any]) -> None:
        if node.get("type") == "image":
            found.add("image")
        align = (node.get("attrs") or {}).get("textAlign")
        if isinstance(align, str) and align not in ("", "left"):
            found.add("textAlign")
        for mark in node.get("marks") or []:
            if not isinstance(mark, dict):
                continue
            mark_type = mark.get("type")
            if mark_type == "link":
                found.add("link")
            elif mark_type in ("underline", "highlight"):
                found.add(mark_type)
        for child in node.get("content") or []:
            if isinstance(child, dict):
                walk(child)

    for block in content.get("content") or []:
        if isinstance(block, dict):
            walk(block)
    return sorted(found)


def _style_commands(th: PrintTheme, md_path: Path) -> list[dict[str, Any]]:
    """页面 / 样式 → 正文。三个标题样式必须显式建，否则 set 会触发 batch 回滚。"""
    heading_fonts = {
        "Heading1": (th.title_font_name, th.title_cjk_font_name, th.heading_size),
        "Heading2": (th.heading_font_name, th.heading_cjk_font_name, th.heading2_size),
        "Heading3": (th.heading_font_name, th.heading_cjk_font_name, th.heading3_size),
    }
    commands: list[dict[str, Any]] = [
        {
            "command": "set",
            "path": "/body/sectPr[1]",
            "props": {
                "pageWidth": th.page_width,
                "pageHeight": th.page_height,
                "marginTop": th.page_margin,
                "marginBottom": th.page_margin,
                "marginLeft": th.page_margin,
                "marginRight": th.page_margin,
            },
        }
    ]
    commands.extend(
        {
            "command": "add",
            "parent": "/styles",
            "type": "style",
            "props": {
                "id": style_id,
                "name": f"heading {i}",
                "type": "paragraph",
                "basedOn": "Normal",
            },
        }
        for i, style_id in enumerate(heading_fonts, 1)
    )
    commands.append(
        {
            "command": "set",
            "path": "/styles/Normal",
            "props": {
                "font": th.font_name,
                "font.ea": th.cjk_font_name,
                "size": th.body_size,
                "color": th.text,
                "lineSpacing": th.line_spacing,
                "spaceAfter": th.body_space_after,
                "align": th.body_align,
            },
        }
    )
    for style_id, (font, cjk_font, size) in heading_fonts.items():
        commands.append(
            {
                "command": "set",
                "path": f"/styles/{style_id}",
                "props": {
                    "font": font,
                    "font.ea": cjk_font,
                    "color": th.heading,
                    "bold": "true",
                    "size": size,
                    "spaceBefore": th.heading_space_before,
                    "spaceAfter": th.heading_space_after,
                    "firstLineIndent": th.heading_first_line_indent,
                    "align": th.title_align if style_id == "Heading1" else th.heading_align,
                    "keepNext": th.heading_keep_next,
                },
            }
        )
    commands.append(
        {
            "command": "add",
            "parent": "/body",
            "type": "markdown",
            "props": {"src": str(md_path)},
        }
    )
    return commands


def _layout_commands(
    th: PrintTheme,
    paragraphs: list[dict[str, Any]],
    tables: list[dict[str, Any]],
    cells: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Markdown 展开后补排版：标题直接字号覆盖、正文首行缩进、表格底纹。

    Markdown 导入会给标题写死直接字号（如 H2=16pt），只改样式不生效，
    因此这里按读回的样式 id 显式覆盖段落属性。
    """
    heading_specs = {
        "Heading1": (th.title_font_name, th.title_cjk_font_name, th.heading_size),
        "Heading2": (th.heading_font_name, th.heading_cjk_font_name, th.heading2_size),
        "Heading3": (th.heading_font_name, th.heading_cjk_font_name, th.heading3_size),
    }
    commands: list[dict[str, Any]] = []
    for para in paragraphs:
        path = para.get("path")
        if not isinstance(path, str):
            continue
        fmt = para.get("format") or {}
        style_id = fmt.get("styleId") or fmt.get("style") or ""
        if style_id in heading_specs:
            font, cjk_font, size = heading_specs[style_id]
            commands.append(
                {
                    "command": "set",
                    "path": path,
                    "props": {
                        "font": font,
                        "font.ea": cjk_font,
                        "size": size,
                        "color": th.heading,
                        "bold": "true",
                        "align": th.title_align if style_id == "Heading1" else th.heading_align,
                        "firstLineIndent": th.heading_first_line_indent,
                    },
                }
            )
        elif path.startswith("/body/p[") and style_id in ("", "Normal", "Normal (Web)"):
            commands.append(
                {
                    "command": "set",
                    "path": path,
                    "props": {
                        "firstLineIndent": th.first_line_indent,
                        "align": th.body_align,
                    },
                }
            )
    for table in tables:
        path = table.get("path")
        if isinstance(path, str):
            commands.append(
                {
                    "command": "set",
                    "path": path,
                    "props": {
                        "style": th.table_style,
                        "border.all": th.table_border,
                        "padding": th.table_padding,
                    },
                }
            )
    for cell in cells:
        path = cell.get("path")
        if not isinstance(path, str):
            continue
        match = _ROW_RE.search(path)
        row_no = int(match.group(1)) if match else 1
        fill = (
            th.table_header_fill if row_no == 1
            else th.table_row_fill if row_no % 2 == 0
            else th.table_alt_fill
        )
        commands.append({"command": "set", "path": path, "props": {"fill": fill}})
    return commands


def to_docx(content: JSONNode, *, theme: str = "light") -> tuple[bytes, list[str]]:
    """返回 ``(docx 字节, 降级项列表)``。"""
    exe = shutil.which("officecli")
    if not exe:
        raise ExportError("officecli 未安装：$PATH 上找不到 officecli")
    th = get_theme(theme)
    markdown = _strip_unsupported_inline(doc_to_markdown(content))
    degraded = _detect_degraded(content)
    env = {**os.environ, "OFFICECLI_RESIDENT_FLUSH": "each"}

    with tempfile.TemporaryDirectory(prefix="prismdoc_export_") as tmp:
        root = Path(tmp)
        md_path = root / "source.md"
        md_path.write_text(markdown, encoding="utf-8")
        docx_path = root / "document.docx"
        batch_path = root / "batch.json"

        def run_batch(commands: list[dict[str, Any]]) -> None:
            batch_path.write_text(
                json.dumps(commands, ensure_ascii=False), encoding="utf-8"
            )
            _run(
                [exe, "batch", str(docx_path), "--input", str(batch_path), "--json"],
                env,
            )

        _run([exe, "create", str(docx_path), "--json"], env)
        try:
            run_batch(_style_commands(th, md_path))
            paragraphs = _query(exe, docx_path, "paragraph", env)
            tables = _query(exe, docx_path, "table", env)
            cells = _query(exe, docx_path, "cell", env)
            layout = _layout_commands(th, paragraphs, tables, cells)
            if layout:
                run_batch(layout)
        finally:
            # resident 必须释放，否则临时目录清理后仍持有已删文件。
            try:
                _run([exe, "close", str(docx_path), "--json"], env)
            except ExportError:
                pass
        if not docx_path.is_file() or docx_path.stat().st_size == 0:
            raise ExportError("officecli 未生成 docx")
        return docx_path.read_bytes(), degraded
