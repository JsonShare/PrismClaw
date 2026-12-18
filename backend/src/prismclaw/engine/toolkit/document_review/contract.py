"""通用文档审阅 finding 协议；业务字段与 JSON Schema 来自专家 profile。"""

from __future__ import annotations

import copy
import difflib
from collections.abc import Callable
from typing import Any

import jsonschema

from prismclaw.schema.agent.review_profile import COMMON_FIELDS

from .errors import FindingIssue, FindingsValidationError, raise_issues

ACTIONS = ("replace", "delete", "insert", "comment")
COMMON_REQUIRED = ("id", "anchor", "issue", "action", "verified")
TEXT_FIELDS = (
    "id",
    "issue",
    "original_text",
    "recommended_text",
    "comment",
    "verification_note",
)
ACTION_RULES: dict[str, dict[str, tuple[str, ...]]] = {
    "replace": {"required_nonempty": ("recommended_text",), "must_be_empty": ()},
    "insert": {
        "required_nonempty": ("original_text", "recommended_text"),
        "must_be_empty": (),
    },
    "delete": {"required_nonempty": (), "must_be_empty": ("recommended_text",)},
    "comment": {
        "required_nonempty": ("comment",),
        "must_be_empty": ("original_text", "recommended_text"),
    },
}
ACTION_HINTS = {
    "replace": "replace 必须提供非空 recommended_text；若只删除原文用 delete，"
    "若只披露风险用 comment，不要用重复原文或占位符绕过。",
    "insert": "insert 必须同时提供 original_text 和非空 recommended_text；"
    "插入内容固定放在 original_text 之前。",
    "delete": "delete 只删除 original_text，省略 recommended_text；需要替换时改用 replace。",
    "comment": "comment 不修改正文：只填写非空 comment，"
    "original_text 和 recommended_text 必须省略或为空字符串。",
}


def business_schema(profile: dict[str, Any]) -> dict[str, Any]:
    raw = profile.get("finding_schema")
    if not isinstance(raw, dict):
        raise ValueError("review_profile.finding_schema 必须是对象")
    return raw


def allowed_fields(profile: dict[str, Any]) -> frozenset[str]:
    properties = business_schema(profile).get("properties")
    if not isinstance(properties, dict):
        raise ValueError("review_profile.finding_schema.properties 必须是对象")
    return COMMON_FIELDS | frozenset(properties)


def finding_json_schema(profile: dict[str, Any]) -> dict[str, Any]:
    """合并完整业务约束和通用字段，模型投影与执行校验共用同一结果。"""
    business = business_schema(profile)
    schema = copy.deepcopy(business)
    properties = dict(schema["properties"])
    properties.update(
        {
            "id": {"type": "string", "minLength": 1},
            "anchor": {
                "type": "object",
                "properties": {
                    "quote": {"type": "string", "minLength": 1},
                    "quote_context": {"type": "string"},
                },
                "required": ["quote"],
                "additionalProperties": False,
            },
            "issue": {"type": "string", "minLength": 1},
            "action": {"type": "string", "enum": list(ACTIONS)},
            "original_text": {"type": "string"},
            "recommended_text": {"type": "string"},
            "comment": {"type": "string"},
            "verified": {"type": "boolean"},
            "verification_note": {"type": "string"},
        }
    )
    required = set(COMMON_REQUIRED) | set(schema.get("required", ()))
    schema.update(
        {
            "type": "object",
            "properties": properties,
            "required": sorted(required),
            "additionalProperties": False,
        }
    )
    return schema


def _label(index: int, finding: object) -> str:
    finding_id = finding.get("id", "<missing>") if isinstance(finding, dict) else "<missing>"
    shown = finding_id if isinstance(finding_id, str) and finding_id else "<missing>"
    return f"findings[{index}](id={shown!r})"


def _unknown_hint(field: str, allowed: frozenset[str] | set[str]) -> str:
    matches = difflib.get_close_matches(field, sorted(allowed), n=1, cutoff=0.55)
    if matches:
        return f"未知字段 {field!r}；是否想写 {matches[0]!r}？"
    return f"未知字段 {field!r}；请使用当前专家 profile 声明的字段。"


def _validate_business(
    finding: dict[str, Any],
    profile: dict[str, Any],
    label: str,
    add: Callable[..., None],
) -> None:
    """执行合并后的全部 Schema 约束；核心随后补充通用 action/anchor 规则。"""
    schema = finding_json_schema(profile)
    validator = jsonschema.Draft202012Validator(schema)
    hints = profile.get("hints", {})
    for error in sorted(validator.iter_errors(finding), key=lambda item: list(item.path)):
        path_parts = [str(part) for part in error.absolute_path]
        schema_parts = [str(part) for part in error.schema_path]
        field = path_parts[-1] if path_parts else ""
        if (
            len(schema_parts) >= 2
            and schema_parts[:2] == ["properties", field]
            and field in COMMON_FIELDS
        ):
            # 直接属性声明的类型/枚举由核心给出更准确的中文错误；
            # allOf/if/then 等组合约束的 schema_path 不同，仍完整执行。
            continue
        path = f"{label}.{'.'.join(path_parts)}" if path_parts else label
        hint = hints.get(field, "") if isinstance(hints, dict) else ""
        add(
            "business_schema",
            path,
            f"{path} 不符合业务契约：{error.message}",
            hint if isinstance(hint, str) else "",
        )


def compile_findings(raw_findings: object, profile: dict[str, Any]) -> list[dict[str, Any]]:
    """校验通用协议与当前 profile，返回完整 canonical findings。"""
    if not isinstance(raw_findings, list):
        raise FindingsValidationError("findings 必须是数组")

    issues: list[FindingIssue] = []
    seen: set[str] = set()
    compiled: list[dict[str, Any]] = []
    fields = allowed_fields(profile)

    for index, finding in enumerate(raw_findings):
        label = _label(index, finding)
        if not isinstance(finding, dict):
            issues.append(
                FindingIssue(
                    "invalid_type",
                    f"findings[{index}]",
                    f"findings[{index}] 必须是对象",
                )
            )
            continue

        action = finding.get("action")

        def add(code: str, path: str, message: str, hint: str = "") -> None:
            issues.append(FindingIssue(code, path, message, hint))

        for field in sorted(set(finding) - fields):
            add("unknown_field", f"{label}.{field}", f"{label} {_unknown_hint(field, fields)}")

        _validate_business(finding, profile, label, add)

        for field in COMMON_REQUIRED:
            if field not in finding:
                add("missing_field", f"{label}.{field}", f"{label} 缺少必填字段: {field}")

        for field in TEXT_FIELDS:
            if field in finding and not isinstance(finding[field], str):
                add("invalid_type", f"{label}.{field}", f"{label}.{field} 必须是字符串")
        if (
            "issue" in finding
            and isinstance(finding["issue"], str)
            and not finding["issue"].strip()
        ):
            add("required_nonempty", f"{label}.issue", f"{label}.issue 必须是非空字符串")

        finding_id = finding.get("id")
        if isinstance(finding_id, str):
            if not finding_id:
                add("invalid_id", f"{label}.id", f"{label}.id 不能为空")
            elif finding_id.startswith("__"):
                add("invalid_id", f"{label}.id", f"{label}.id 使用保留前缀 '__'")
            if finding_id in seen:
                add("duplicate_id", f"{label}.id", f"{label}.id 重复: {finding_id!r}")
            if finding_id:
                seen.add(finding_id)

        if "action" in finding:
            if not isinstance(action, str):
                add("invalid_type", f"{label}.action", f"{label}.action 必须是字符串")
            elif action not in ACTION_RULES:
                add(
                    "invalid_enum",
                    f"{label}.action",
                    f"{label}.action 必须是 replace|delete|insert|comment",
                )

        if "verified" in finding and not isinstance(finding["verified"], bool):
            add("invalid_type", f"{label}.verified", f"{label}.verified 必须是布尔值")

        anchor = finding.get("anchor")
        if "anchor" in finding:
            if not isinstance(anchor, dict) or not isinstance(anchor.get("quote"), str):
                add(
                    "anchor_invalid",
                    f"{label}.anchor",
                    f"{label}.anchor 必须是含字符串 quote 的对象",
                )
            else:
                if not anchor["quote"].strip():
                    add("anchor_invalid", f"{label}.anchor.quote", f"{label}.anchor.quote 不能为空")
                for field in sorted(set(anchor) - {"quote", "quote_context"}):
                    add(
                        "unknown_field",
                        f"{label}.anchor.{field}",
                        f"{label}.anchor 未知字段 {field!r}",
                    )
                if "quote_context" in anchor and not isinstance(anchor["quote_context"], str):
                    add(
                        "invalid_type",
                        f"{label}.anchor.quote_context",
                        f"{label}.anchor.quote_context 必须是字符串",
                    )

        if finding.get("verified") is False:
            note = finding.get("verification_note")
            if "verification_note" not in finding or (isinstance(note, str) and not note.strip()):
                add(
                    "verification_note_required",
                    f"{label}.verification_note",
                    f"{label} 未核验时必须提供非空 verification_note",
                )

        # action 来自未校验输入（Any|None）；先收窄成可索引的 str 键，取表逻辑不变
        action_name = action if isinstance(action, str) else None
        rules = ACTION_RULES.get(action_name) if action_name is not None else None
        if rules and action_name is not None:
            for field in rules["required_nonempty"]:
                value = finding.get(field)
                if field not in finding or (isinstance(value, str) and not value.strip()):
                    add(
                        "required_nonempty",
                        f"{label}.{field}",
                        f"{label}.{action} 动作必须提供非空的 {field}",
                        ACTION_HINTS[action_name],
                    )
            for field in rules["must_be_empty"]:
                value = finding.get(field)
                if isinstance(value, str) and value.strip():
                    add(
                        "must_be_empty",
                        f"{label}.{field}",
                        f"{label}：{action} 动作的 {field} 必须留空",
                        ACTION_HINTS[action_name],
                    )

        canonical = dict(finding)
        for field in ("original_text", "recommended_text", "comment", "verification_note"):
            value = canonical.get(field)
            canonical[field] = value if isinstance(value, str) else ""
        if isinstance(anchor, dict):
            canonical["anchor"] = dict(anchor)
        if (
            action in {"replace", "delete"}
            and not canonical["original_text"].strip()
            and isinstance(anchor, dict)
            and isinstance(anchor.get("quote"), str)
        ):
            canonical["original_text"] = anchor["quote"].strip()
        compiled.append(canonical)

    raise_issues(issues)
    return compiled


__all__ = [
    "ACTIONS",
    "ACTION_RULES",
    "FindingsValidationError",
    "finding_json_schema",
    "compile_findings",
]
