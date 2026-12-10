from __future__ import annotations

import re

from pydantic import BaseModel, ConfigDict, Field, field_validator

_NAME_PATTERN = re.compile(r"^[a-z][a-z0-9-]{0,63}$")


class AgentManifest(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    name: str = Field(..., min_length=1, max_length=64)
    description: str = Field(..., min_length=1, max_length=1024)

    model: str | None = None
    max_turns: int | None = Field(default=None, alias="maxTurns", ge=1)
    timeout_seconds: float | None = Field(default=None, ge=0)

    preload_skills: list[str] = Field(default_factory=list, alias="skills")

    # 灰度开关：成员使用 submit_handoff 提交阶段结果；不开启时沿用旧最终 envelope。
    handoff_submission_enabled: bool = Field(default=False, alias="handoffSubmission")

    system_prompt: str = ""

    @field_validator("name")
    @classmethod
    def _validate_name_format(cls, value: str) -> str:
        if not _NAME_PATTERN.match(value):
            raise ValueError(
                f"name must be lowercase letters/digits/hyphens, "
                f"start with a letter, 1-64 chars (got {value!r})"
            )
        return value
