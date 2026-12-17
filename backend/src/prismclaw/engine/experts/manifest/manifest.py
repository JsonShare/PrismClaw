"""专家包 Manifest 的不透明解析模型。

本模型只负责把 ``.plugin/plugin.json`` 解析成对象，字段是否存在由包级校验
``validate_expert_package`` 决定：``hooks``、``commands``、``mcp`` 等禁项在该层
显式拒绝，不在此处做语义解释。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from prismclaw.engine.experts.registry.identity import is_valid_expert_name


class ExpertManifest(BaseModel):
    """专家包 manifest。"""

    name: str
    version: str | None = None
    description: str | None = None
    expert_type: Literal["agent", "team"] | None = Field(default=None, alias="expertType")
    agent_name: str | None = Field(default=None, alias="agentName")
    category_id: str | None = Field(default=None, alias="categoryId")
    category_name: str | None = Field(default=None, alias="categoryName")

    agents: str | list[str] | None = None
    skills: str | list[str] | None = None
    member_disabled_tools: list[str] = Field(
        default_factory=list,
        alias="memberDisabledTools",
    )

    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    @model_validator(mode="after")
    def _validate(self) -> ExpertManifest:
        if not is_valid_expert_name(self.name):
            raise ValueError(f"Invalid expert name: {self.name!r}")
        return self


def parse_manifest(raw: dict[str, Any]) -> ExpertManifest:
    """从原始字典解析 manifest；raw 在加载入口立即转为模型。"""
    return ExpertManifest.model_validate(raw)


def expert_kind(manifest: ExpertManifest | None) -> Literal["expert", "team"]:
    """包级 kind：``expertType`` 缺省视为单体专家。

    专家发现、团队注册、作用域与工具投影都按这份口径判定，避免各处自己写
    ``manifest.expert_type == "team"`` 而把缺省值的含义解释成别的。
    """
    return "team" if manifest is not None and manifest.expert_type == "team" else "expert"


def read_package_manifest(root: Path | None) -> ExpertManifest | None:
    """读包根 ``.plugin/plugin.json``；缺失或不合 schema 时返回 None。

    调用方用 ``expert_kind`` 解释返回值：None 即「按单体专家处理」，不抛异常——
    派发路径不能因为某个包的清单坏了就整体失败，那属于加载期校验的职责。
    """
    if root is None:
        return None
    try:
        raw = json.loads((Path(root) / ".plugin" / "plugin.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    try:
        return ExpertManifest.model_validate(raw)
    except ValueError:
        return None
