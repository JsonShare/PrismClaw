"""通用文档审阅协议与专家 profile 的边界测试。"""

from __future__ import annotations

from typing import Any

import pytest

from prismclaw.engine.toolkit.document_review.contract import (
    FindingsValidationError,
    compile_findings,
    finding_json_schema,
)


def profile(**overrides: object) -> dict[str, Any]:
    value = {
        "finding_schema": {
            "properties": {
                "severity": {"type": "string", "enum": ["high", "medium", "low"]},
                "clause": {"type": "string", "minLength": 1},
                "basis": {"type": "string", "minLength": 1},
            },
            "required": ["severity", "clause", "basis"],
        },
        "hints": {"basis": "填写合同依据；无外部依据时明确说明未核验。"},
    }
    value.update(overrides)
    return value


def finding(**changes: object) -> dict[str, Any]:
    value = {
        "id": "F1",
        "severity": "high",
        "clause": "1",
        "anchor": {"quote": "甲方应在三十日内付款。"},
        "issue": "付款期限不明",
        "basis": "合同原文",
        "action": "comment",
        "comment": "建议明确付款期限。",
        "verified": True,
    }
    value.update(changes)
    return value


def test_business_fields_come_from_profile_and_are_preserved() -> None:
    compiled = compile_findings([finding()], profile())

    assert compiled[0]["severity"] == "high"
    assert compiled[0]["basis"] == "合同原文"
    assert compiled[0]["original_text"] == ""
    assert compiled[0]["recommended_text"] == ""
    assert compiled[0]["verification_note"] == ""


def test_core_requires_common_fields_even_if_profile_does_not() -> None:
    raw = finding()
    raw.pop("issue")

    with pytest.raises(FindingsValidationError) as caught:
        compile_findings([raw], profile())

    assert any(issue.path.endswith(".issue") for issue in caught.value.issues)


def test_profile_schema_drives_dynamic_json_schema() -> None:
    schema = finding_json_schema(profile())

    assert schema["properties"]["severity"]["enum"] == ["high", "medium", "low"]
    assert set(schema["required"]) == {
        "id",
        "anchor",
        "issue",
        "action",
        "verified",
        "severity",
        "clause",
        "basis",
    }
    assert schema["additionalProperties"] is False


def test_composed_business_constraints_are_projected_and_enforced() -> None:
    value = profile(
        finding_schema={
            "properties": {"severity": {"type": "string"}},
            "required": ["severity"],
            "allOf": [
                {
                    "if": {
                        "properties": {"severity": {"const": "high"}},
                        "required": ["severity"],
                    },
                    "then": {"properties": {"basis": {"minLength": 20}}},
                }
            ],
        }
    )

    schema = finding_json_schema(value)
    assert schema["allOf"] == value["finding_schema"]["allOf"]

    raw = finding(severity="high", basis="短")
    with pytest.raises(FindingsValidationError) as caught:
        compile_findings([raw], value)
    assert any(item.code == "business_schema" for item in caught.value.issues)


def test_composed_constraint_on_common_field_is_not_skipped() -> None:
    value = profile(
        finding_schema={
            "properties": {"severity": {"type": "string"}},
            "allOf": [
                {
                    "if": {"properties": {"action": {"const": "comment"}}},
                    "then": {"properties": {"issue": {"minLength": 100}}},
                }
            ],
        }
    )

    with pytest.raises(FindingsValidationError) as caught:
        compile_findings([finding()], value)

    assert any(
        item.code == "business_schema" and item.path.endswith(".issue")
        for item in caught.value.issues
    )


def test_business_schema_errors_include_path_and_hint() -> None:
    raw = finding(basis="")

    with pytest.raises(FindingsValidationError) as caught:
        compile_findings([raw], profile())

    issue = next(item for item in caught.value.issues if item.path.endswith(".basis"))
    assert "填写合同依据" in issue.hint


def test_unknown_business_field_is_rejected() -> None:
    with pytest.raises(FindingsValidationError) as caught:
        compile_findings([finding(legal_reason="x")], profile())

    assert any(item.code == "unknown_field" for item in caught.value.issues)


def test_action_rules_still_belong_to_core() -> None:
    with pytest.raises(FindingsValidationError) as caught:
        compile_findings([finding(action="replace")], profile())

    assert any(item.code == "required_nonempty" for item in caught.value.issues)


def test_replace_original_text_defaults_to_quote() -> None:
    raw = finding(
        action="replace",
        recommended_text="甲方应在十四日内付款。",
    )

    compiled = compile_findings([raw], profile())

    assert compiled[0]["original_text"] == "甲方应在三十日内付款。"


def test_null_optional_text_is_not_an_undocumented_alias() -> None:
    with pytest.raises(FindingsValidationError):
        compile_findings([finding(comment=None)], profile())


def test_duplicate_and_reserved_ids_are_rejected() -> None:
    with pytest.raises(FindingsValidationError) as caught:
        compile_findings([finding(), finding()], profile())

    assert any(item.code == "duplicate_id" for item in caught.value.issues)

    with pytest.raises(FindingsValidationError):
        compile_findings([finding(id="__reserved")], profile())
