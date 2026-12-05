"""soffice 无头转换的单一实现（方案 §9 / P4-03）。

``/files/office_preview`` 与 PrismDoc 导出共用这里，不再各自拼 cmd、
各自写临时目录、各自处理 60s 超时与输出查找。返回生成文件的字节，
临时目录在 ``finally`` 清理；缓存策略留给调用方。

PDF 转换保留 soffice 而非 officecli：本机 ``officecli plugins list`` 为空，
``officecli view <docx> pdf`` 明确返回 ``exporter_not_found``。docx 的**生成**
已全部改走 officecli；只有 .docx → .pdf 这一步借用 LibreOffice 渲染器。
**部署前置条件**：app 容器镜像需安装 LibreOffice（提供 ``soffice``）
与 CJK 字体，否则 PDF 分支按 ConvertError.kind 返回 501 / 500 并
fallback 到 .docx。每次调用使用独立 ``-env:UserInstallation``（落在临时
目录内），避免并发导出争抢默认 profile 锁；``--norestore`` 防止崩溃恢复
对话框在 headless 下挂起。
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Literal

__all__ = ["ConvertError", "soffice_path", "convert", "convert_bytes"]

Format = Literal["pdf"]


class ConvertError(Exception):
    """转换失败；``kind`` 供 REST 层映射 501 / 504 / 500。"""

    def __init__(
        self,
        message: str,
        *,
        kind: Literal["missing", "timeout", "failed"] = "failed",
    ) -> None:
        super().__init__(message)
        self.kind = kind


def soffice_path() -> str | None:
    return shutil.which("soffice") or shutil.which("libreoffice")


def convert(source: Path, fmt: Format = "pdf", *, timeout: int = 60) -> bytes:
    """同步纯函数：把已有文件转成 ``fmt``，返回产物字节。"""
    exe = soffice_path()
    if not exe:
        raise ConvertError(
            "LibreOffice is not installed (soffice not found)", kind="missing"
        )
    with tempfile.TemporaryDirectory(prefix="prismdoc_convert_") as tmp:
        outdir = Path(tmp)
        # 每次转换独立 UserInstallation：并发导出若共享默认 profile，会碰撞
        # LibreOffice 锁，轻则阻塞、重则 exit 0 但无产物（生产静默失败）。
        # profile 落在本次临时目录内，随 finally 一并清理，零额外资源管理。
        cmd = [
            exe,
            f"-env:UserInstallation={(outdir / 'lo_profile').as_uri()}",
            "--headless",
            "--nologo",
            "--nofirststartwizard",
            "--norestore",
            "--convert-to",
            fmt,
            "--outdir",
            str(outdir),
            str(source),
        ]
        try:
            proc = subprocess.run(
                cmd, capture_output=True, text=True, timeout=timeout, check=False
            )
        except subprocess.TimeoutExpired as e:
            raise ConvertError("Office conversion timed out", kind="timeout") from e
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip()
            raise ConvertError(detail or "Office conversion failed")
        generated = outdir / f"{source.stem}.{fmt}"
        if not generated.is_file():
            alt = next(outdir.glob(f"*.{fmt}"), None)
            if alt is None:
                raise ConvertError("Office conversion output not found")
            generated = alt
        return generated.read_bytes()


def convert_bytes(
    payload: bytes, filename: str, fmt: Format = "pdf", *, timeout: int = 60
) -> bytes:
    """把内存中的 Office 字节转成 ``fmt``（PrismDoc 导出用）。"""
    with tempfile.TemporaryDirectory(prefix="prismdoc_convert_") as tmp:
        source = Path(tmp) / filename
        source.write_bytes(payload)
        return convert(source, fmt, timeout=timeout)
