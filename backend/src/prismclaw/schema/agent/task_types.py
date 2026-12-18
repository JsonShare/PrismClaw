from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Literal, cast

from pydantic import BaseModel, ConfigDict, Field, field_validator

from prismclaw.schema.agent.data_types import AttachmentRef
from prismclaw.schema.agent.review_profile import validate_persisted_profile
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


class DeliveryContract(BaseModel):
    """一个审阅技能的不可变 profile 快照；也是该任务唯一的审阅引擎绑定。"""

    model_config = ConfigDict(frozen=True)

    name: str = Field(min_length=1)
    profile_json: str = Field(min_length=2)

    @field_validator("profile_json")
    @classmethod
    def _valid_profile_json(cls, value: str) -> str:
        try:
            profile = json.loads(value)
        except json.JSONDecodeError as exc:
            raise ValueError("profile_json 必须是合法 JSON") from exc
        validate_persisted_profile(profile)
        return canonical_profile_json(profile)

    @property
    def profile(self) -> dict[str, Any]:
        # profile_json 已过 JSON 解析与 profile 校验，cast 仅收窄 json.loads 的 Any
        return cast(dict[str, Any], json.loads(self.profile_json))

    @property
    def profile_fingerprint(self) -> str:
        return hashlib.sha256(self.profile_json.encode("utf-8")).hexdigest()[:16]

    @property
    def report_suffix(self) -> str:
        # 持久化校验保证 report.filename_suffix 是字符串，cast 仅收窄 dict 索引的 Any
        return cast(str, self.profile["report"]["filename_suffix"])


def canonical_profile_json(profile: dict[str, Any]) -> str:
    return json.dumps(profile, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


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
    review_contract: DeliveryContract | None = None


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


__all__ = [
    "DeliveryContract",
    "TaskSpec",
    "TaskCategory",
    "TaskState",
    "TaskInfo",
    "canonical_profile_json",
]
