from __future__ import annotations

from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Literal

from pydantic import BaseModel
from typing_extensions import TypedDict

"""Cache strategy and content block types shared across layers.

Consolidates CacheStrategySnapshot (formerly cache_types.py) and
TextBlock/ImageBlock/FileBlock/ContentBlock (formerly content_types.py)
into a single module to reduce file fragmentation in contracts/agent/.
"""


# ── Cache strategy ──────────────────────────────────────────────────────


class CacheStrategySnapshot(TypedDict, total=False):
    strategy_kind: str
    provider_adapter: str
    static_digest: str
    static_segment_count: int
    cacheable_segment_count: int
    # 断点观测：真实打点数（静态上限 2，与会话尾断点共享请求级 4 硬限），
    # 各断点的自上一断点累计 token 与前缀总长。
    cache_breakpoint_count: int
    breakpoint_increment_tokens: tuple[int, ...]
    breakpoint_prefix_tokens: tuple[int, ...]
    trailing_part_count: int
    model_supports_cache_blocks: bool
    replacement_state_digest: str | None
    replacement_decision_count: int


# ── Content blocks ──────────────────────────────────────────────────────


class TextBlock(BaseModel):
    type: Literal["text"] = "text"
    text: str


class ImageBlock(BaseModel):
    type: Literal["image"] = "image"
    data: str
    mime_type: str
    source_path: str | None = None
    text: str = ""  # OCR 识别结果


class FileBlock(BaseModel):
    type: Literal["file"] = "file"
    path: str
    name: str = ""
    mime_type: str | None = None
    size_bytes: int | None = None
    # 标记「这是被分解展示的源文档本身」（如上传的 Word 经抽取后内联了图片+文字，
    # 但仍保留此文件卡作为「来源记录」）。前端据此把源文档卡渲染在内容之前作为表头，
    # 而非混在普通附件里。
    is_source_document: bool = False


ContentBlock = TextBlock | ImageBlock | FileBlock


@dataclass(frozen=True, slots=True)
class AttachmentRef:
    """当前消息可选择的工作区文件；ref_id 不承诺跨消息或恢复稳定。"""

    ref_id: str
    path: str

    def __post_init__(self) -> None:
        path = PurePosixPath(self.path)
        if (
            not self.path
            or "\\" in self.path
            or path.is_absolute()
            or ".." in path.parts
            or self.path != path.as_posix()
        ):
            raise ValueError("AttachmentRef.path 必须是规范的工作区相对 POSIX 路径")

    @property
    def name(self) -> str:
        return PurePosixPath(self.path).name


__all__ = [
    "AttachmentRef",
    "CacheStrategySnapshot",
    "TextBlock",
    "ImageBlock",
    "FileBlock",
    "ContentBlock",
]
