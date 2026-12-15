"""Typed metadata for one bash skill scope crossing the runtime transport."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator

from prismclaw.schema.services.skills import PythonRequirement


class BashSkillSpec(BaseModel):
    """A currently active skill whose assets the runtime may expose to bash.

    ``assets_rel`` is relative to the runtime's read-only assets root and ends
    in ``SKILL.md``. Absolute paths and parent traversal are rejected so an
    app-side path from another host can never become a runtime escalation.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    ref: str = Field(min_length=1, max_length=160)
    slug: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_.-]+$")
    assets_rel: str = Field(min_length=1)
    python: tuple[PythonRequirement, ...] = ()

    @field_validator("assets_rel")
    @classmethod
    def _validate_assets_rel(cls, value: str) -> str:
        from pathlib import PurePosixPath

        path = PurePosixPath(value)
        if (
            path.is_absolute()
            or ".." in path.parts
            or len(path.parts) < 3
            or path.parts[0] not in {"skills", "experts"}
            or path.name != "SKILL.md"
        ):
            raise ValueError("assets_rel 必须是 skills/ 或 experts/ 下的 SKILL.md 相对路径")
        return path.as_posix()

    def to_payload(self) -> dict[str, object]:
        return self.model_dump(mode="json")

    @classmethod
    def from_payload(cls, value: object) -> BashSkillSpec | None:
        if value is None:
            return None
        if not isinstance(value, dict):
            raise ValueError("skill 必须是映射")
        return cls.model_validate(value)
