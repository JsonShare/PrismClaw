"""当前技能 review_profile.json 的读取、校验与契约生成。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

from prismclaw.schema.agent.review_profile import (
    SUBMIT_TOOL,
    validate_persisted_profile,
)
from prismclaw.schema.agent.task_types import (
    DeliveryContract,
    canonical_profile_json,
)

PROFILE_FILENAME = "review_profile.json"


class ReviewProfileError(ValueError):
    """技能 profile 缺失、损坏或声明不一致。"""


class ReviewBindingError(ValueError):
    """同一 task 试图绑定多个或不同版本的审阅技能。"""

    def __init__(self, message: str, *, code: str = "review_engine_identity_ambiguous") -> None:
        self.code = code
        super().__init__(message)


def profile_path(skill_file: str | Path) -> Path:
    return Path(skill_file).resolve().parent / PROFILE_FILENAME


def load_profile(skill_file: str | Path) -> dict[str, Any]:
    path = profile_path(skill_file)
    try:
        raw = path.read_text(encoding="utf-8")
        profile = json.loads(raw)
    except FileNotFoundError as exc:
        raise ReviewProfileError(f"技能缺少 {PROFILE_FILENAME}") from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise ReviewProfileError(f"无法读取 {PROFILE_FILENAME}: {exc}") from exc
    validate_profile(profile)
    # 校验已保证是 profile 对象；cast 仅收窄 json.loads 的 Any，不改返回值
    return cast(dict[str, Any], profile)


def validate_profile(profile: object) -> None:
    try:
        validate_persisted_profile(profile)
    except ValueError as exc:
        raise ReviewProfileError(str(exc)) from exc


def contract_for_skill(manifest: object, *, skill_ref: str) -> DeliveryContract:
    allowed_tools = getattr(manifest, "allowed_tools", None)
    if not isinstance(allowed_tools, list) or SUBMIT_TOOL not in allowed_tools:
        raise ReviewProfileError(f"{skill_ref} 的 allowed_tools 必须显式包含 {SUBMIT_TOOL}")
    execution_mode = getattr(manifest, "execution_mode", "inline")
    if getattr(execution_mode, "value", execution_mode) != "inline":
        raise ReviewProfileError(
            f"{skill_ref} 声明了审阅交付，execution_mode 必须为 inline；"
            "子代理不能替代 root 主会话提交"
        )
    # manifest 形参是 object（鸭子类型边界）；cast(Any, ...) 仅放开本行属性访问，
    # file_path 缺失时仍与原实现一样抛 AttributeError，不改行为
    profile = load_profile(str(cast(Any, manifest).file_path))
    return DeliveryContract(
        name=skill_ref,
        profile_json=canonical_profile_json(profile),
    )


def required_artifacts(contract: DeliveryContract) -> tuple[str, ...]:
    return (f"outbox/*/*{contract.report_suffix}",)


__all__ = [
    "PROFILE_FILENAME",
    "ReviewBindingError",
    "ReviewProfileError",
    "load_profile",
    "profile_path",
    "validate_profile",
    "contract_for_skill",
    "required_artifacts",
]
