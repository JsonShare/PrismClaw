"""Typed metadata for one bash skill scope crossing the runtime transport."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator

from prismclaw.schema.services.skills import PythonRequirement


class BashSkillSpec(BaseModel):
    """A currently active skill visible to the app-side catalog.

    ``path`` points to ``SKILL.md``. Assets paths are relative to the runtime
    read-only assets root; workspace paths are relative to the request root.
    Absolute paths and parent traversal are rejected so a catalog path from
    another host cannot become a runtime escape.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    ref: str = Field(min_length=1, max_length=160)
    slug: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_.-]+$")
    source: Literal["assets", "workspace"]
    path: str = Field(min_length=1)
    python: tuple[PythonRequirement, ...] = ()

    @field_validator("slug")
    @classmethod
    def _validate_slug(cls, value: str) -> str:
        if value in {".", ".."}:
            raise ValueError("slug 不能是 . 或 ..")
        return value

    @field_validator("path")
    @classmethod
    def _validate_path(cls, value: str, info: ValidationInfo) -> str:
        from pathlib import PurePosixPath

        path = PurePosixPath(value)
        source = info.data.get("source")
        if (
            path.is_absolute()
            or "\\" in value
            or ".." in path.parts
            or len(path.parts) < 3
            or path.name != "SKILL.md"
        ):
            raise ValueError("path 必须是当前可见根下、以 SKILL.md 结尾的相对路径")
        if source == "assets" and path.parts[0] not in {"skills", "experts"}:
            raise ValueError("assets 技能路径必须以 skills/ 或 experts/ 开头")
        return path.as_posix()

    def to_payload(self) -> dict[str, object]:
        return self.model_dump(mode="json")

    @classmethod
    def from_payload(cls, value: object) -> BashSkillSpec | None:
        if value is None:
            return None
        if isinstance(value, cls):
            return value
        if not isinstance(value, dict):
            raise ValueError("skill 必须是映射")
        return cls.model_validate(value)
