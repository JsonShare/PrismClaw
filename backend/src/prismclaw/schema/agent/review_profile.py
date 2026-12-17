"""持久审阅 profile 的完整结构与 JSON Schema 约束；不读取专家目录。"""

from __future__ import annotations

from typing import Any

import jsonschema

PROFILE_SCHEMA = "document-review-profile-v1"
SUBMIT_TOOL = "submit_document_review"
RECEIPT_VERIFIER = "document-review-receipt-v1"

COMMON_FIELDS = frozenset(
    {
        "id",
        "anchor",
        "issue",
        "action",
        "verified",
        "original_text",
        "recommended_text",
        "comment",
        "verification_note",
    }
)

PROFILE_KEYS = frozenset(
    {"schema", "version", "finding_schema", "hints", "report", "annotation"}
)
REPORT_KEYS = frozenset({"title", "filename_suffix", "source_note", "disclaimer", "fields"})
ANNOTATION_KEYS = frozenset({"badge_field", "labels", "colors", "context_fields", "footer"})


def _unknown_keys(value: dict[str, Any], allowed: frozenset[str], label: str) -> None:
    unknown = sorted(set(value) - allowed)
    if unknown:
        raise ValueError(f"{label} 含未支持字段: {', '.join(unknown)}")


def _required_string(value: dict[str, Any], key: str, label: str) -> str:
    raw = value.get(key)
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"{label} 必须是非空字符串")
    return raw


def _assert_self_contained_schema(value: object, path: str = "finding_schema") -> None:
    if isinstance(value, dict):
        reference_keys = {"$ref", "$dynamicRef", "$recursiveRef"} & set(value)
        if reference_keys:
            raise ValueError(
                f"{path} 不得使用 {', '.join(sorted(reference_keys))}；profile 必须自包含"
            )
        for key, child in value.items():
            _assert_self_contained_schema(child, f"{path}.{key}")
    elif isinstance(value, list):
        for index, child in enumerate(value):
            _assert_self_contained_schema(child, f"{path}[{index}]")


def validate_persisted_profile(profile: object) -> dict[str, Any]:
    """激活与恢复共用的完整校验；错误以 ValueError 抛出，供 Pydantic 包装。"""
    if not isinstance(profile, dict):
        raise ValueError("profile_json 必须是 JSON 对象")
    _unknown_keys(profile, PROFILE_KEYS, "profile")
    if profile.get("schema") != PROFILE_SCHEMA:
        raise ValueError(f"profile.schema 必须为 {PROFILE_SCHEMA}")
    _required_string(profile, "version", "profile.version")

    finding_schema = profile.get("finding_schema")
    if not isinstance(finding_schema, dict) or not isinstance(
        finding_schema.get("properties"), dict
    ):
        raise ValueError("finding_schema.properties 必须是对象")
    properties = finding_schema["properties"]
    if any(not isinstance(schema, dict) for schema in properties.values()):
        raise ValueError("finding_schema.properties 的每个字段必须以对象声明")
    required = finding_schema.get("required", [])
    if not isinstance(required, list) or not all(isinstance(item, str) for item in required):
        raise ValueError("finding_schema.required 必须是字符串数组")
    if set(required) - set(properties):
        raise ValueError("finding_schema.required 引用了未声明字段")
    overlap = set(properties) & COMMON_FIELDS
    if overlap:
        raise ValueError("业务字段不得覆盖核心字段: " + ", ".join(sorted(overlap)))
    _assert_self_contained_schema(finding_schema)
    try:
        jsonschema.Draft202012Validator.check_schema(finding_schema)
    except jsonschema.SchemaError as exc:
        raise ValueError(f"finding_schema 不是合法 JSON Schema: {exc.message}") from exc

    hints = profile.get("hints", {})
    if not isinstance(hints, dict) or not all(
        isinstance(key, str) and isinstance(value, str) for key, value in hints.items()
    ):
        raise ValueError("hints 必须是字符串到字符串的对象")
    _unknown_keys(hints, frozenset({"findings", "review", *properties}), "hints")

    report = profile.get("report")
    if not isinstance(report, dict):
        raise ValueError("report 必须是对象")
    _unknown_keys(report, REPORT_KEYS, "report")
    _required_string(report, "title", "report.title")
    suffix = _required_string(report, "filename_suffix", "report.filename_suffix")
    if (
        not suffix.endswith(".md")
        or "/" in suffix
        or "\\" in suffix
        or ".." in suffix
        or any(ord(char) < 32 for char in suffix)
    ):
        raise ValueError("report.filename_suffix 必须是安全的 .md 文件名后缀")
    _required_string(report, "source_note", "report.source_note")
    _required_string(report, "disclaimer", "report.disclaimer")
    fields = report.get("fields")
    if not isinstance(fields, list):
        raise ValueError("report.fields 必须是数组")
    seen_fields: set[str] = set()
    for index, field in enumerate(fields):
        if not isinstance(field, dict):
            raise ValueError(f"report.fields[{index}] 必须是对象")
        _unknown_keys(field, frozenset({"key", "label"}), f"report.fields[{index}]")
        key = _required_string(field, "key", f"report.fields[{index}].key")
        _required_string(field, "label", f"report.fields[{index}].label")
        if key not in properties:
            raise ValueError(f"report.fields[{index}] 引用了未声明字段 {key!r}")
        if key in seen_fields:
            raise ValueError(f"report.fields 重复声明字段 {key!r}")
        seen_fields.add(key)

    annotation = profile.get("annotation")
    if not isinstance(annotation, dict):
        raise ValueError("annotation 必须是对象")
    _unknown_keys(annotation, ANNOTATION_KEYS, "annotation")
    badge_field = _required_string(annotation, "badge_field", "annotation.badge_field")
    if badge_field not in properties:
        raise ValueError("annotation.badge_field 必须是已声明的业务字段")
    for key in ("labels", "colors"):
        values = annotation.get(key)
        if not isinstance(values, dict) or not values:
            raise ValueError(f"annotation.{key} 必须是非空对象")
        if not all(
            isinstance(name, str) and isinstance(value, str) for name, value in values.items()
        ):
            raise ValueError(f"annotation.{key} 的键和值必须是字符串")
    colors = annotation["colors"]
    if any(
        len(value) != 6 or any(char not in "0123456789abcdefABCDEF" for char in value)
        for value in colors.values()
    ):
        raise ValueError("annotation.colors 必须使用 6 位十六进制 RGB")
    enum = properties[badge_field].get("enum")
    if (
        not isinstance(enum, list)
        or not enum
        or not all(isinstance(value, str) and value for value in enum)
    ):
        raise ValueError("annotation.badge_field 必须声明非空字符串 enum")
    missing = [
        value for value in enum if value not in annotation["labels"] or value not in colors
    ]
    if missing:
        raise ValueError(f"annotation 缺少枚举值的标签或颜色: {', '.join(sorted(missing))}")
    context_fields = annotation.get("context_fields", [])
    if not isinstance(context_fields, list) or not all(
        isinstance(field, str) and field in properties for field in context_fields
    ):
        raise ValueError("annotation.context_fields 必须引用已声明业务字段")
    _required_string(annotation, "footer", "annotation.footer")
    return profile


__all__ = [
    "COMMON_FIELDS",
    "PROFILE_SCHEMA",
    "RECEIPT_VERIFIER",
    "SUBMIT_TOOL",
    "validate_persisted_profile",
]
