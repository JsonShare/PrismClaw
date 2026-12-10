from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from prismclaw.schema.agent.data_types import AttachmentRef
from prismclaw.schema.agent.task_runtime import PreflightProbeResult

"""Task specification types shared across layers.

Moved from kernel/agent.py to contracts so that contracts-level Protocols
can reference these types without TYPE_CHECKING coupling to kernel.
"""


class AttachmentManifestEntry(BaseModel):
    """附件的持久身份与内容指纹；ref_id 不跨 run 保存。"""

    path: str
    sha256: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")

    @field_validator("path")
    @classmethod
    def validate_path(cls, value: str) -> str:
        return AttachmentRef(ref_id="manifest", path=value).path

    @classmethod
    def from_ref(cls, ref: AttachmentRef, sha256: str) -> AttachmentManifestEntry:
        return cls(path=ref.path, sha256=sha256)


class TaskSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: str
    session_id: str
    turn_index: int = 1
    goal: str
    constraints: list[str] = Field(default_factory=list)
    source_message: str = ""
    source_user_entry_id: str = ""
    preflight_probe: PreflightProbeResult | None = None
    attachment_refs: list[AttachmentManifestEntry]
    designated_skills: list[str]
    delivery_contracts: list[str]


TaskCategory = Literal[
    "heartbeat",
    "consumer",
    "archive",
    "nudge",
    "evolution",
    "curator",
    "mcp",
    "dream",
    "generic",
    "subagent",
]
TaskState = Literal["running", "done", "cancelled", "failed"]


@dataclass
class TaskInfo:
    """Snapshot of a managed task's state."""

    task_id: str
    name: str
    category: TaskCategory
    state: TaskState
    created_at: float
    duration_s: float
    exception: str | None
    owner: str | None = None
    result_payload: object | None = None


__all__ = ["TaskSpec", "TaskCategory", "TaskState", "TaskInfo"]
