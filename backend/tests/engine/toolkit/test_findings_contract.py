"""合同 findings 输入协议：条件必填、canonical 编译与可执行错误。"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest

from prismclaw.engine.toolkit.office import review_delivery
from prismclaw.engine.toolkit.office.submit_review_findings import (
    SubmitReviewFindingsTool,
)

FindingsValidationError = review_delivery.FindingsValidationError
FINDING_FIELDS = {
    "id",
    "severity",
    "clause",
    "anchor",
    "issue",
    "basis",
    "action",
    "original_text",
    "recommended_text",
    "comment",
    "verified",
    "verification_note",
}

QUOTE = "买方应于收到发票后三十日内付款。"


def compile_findings(items: object) -> list[dict[str, Any]]:
    return review_delivery.validate_findings(_envelope(items))["findings"]


def finding_json_schema() -> dict[str, Any]:
    return SubmitReviewFindingsTool.parameters["properties"]["findings"]["items"]


def _minimal(action: str = "replace", **changes: object) -> dict[str, Any]:
    value = {
        "id": "f001",
        "severity": "medium",
        "clause": "第 4.2 条",
        "anchor": {"quote": QUOTE},
        "issue": "付款期限需要明确",
        "basis": "合同条款审查",
        "action": action,
        "verified": True,
    }
    value.update(changes)
    return value


def _envelope(items: object) -> dict[str, Any]:
    return {
        "schema_version": "2",
        "source": {"name": "contract.docx"},
        "review": {},
        "findings": items,
        "summary": {},
    }


@pytest.mark.parametrize(
    ("action", "fields"),
    [
        ("delete", {}),
        ("comment", {"comment": "建议明确付款节点"}),
        ("replace", {"recommended_text": "买方应于收到发票后十四日内付款。"}),
        (
            "insert",
            {
                "original_text": "买方",
                "recommended_text": "（以书面发票为前提）",
            },
        ),
    ],
)
def test_minimal_action_input_compiles_to_complete_v2_finding(
    action: str, fields: dict[str, str]
) -> None:
    raw = _minimal(action, **fields)
    original = copy.deepcopy(raw)

    compiled = compile_findings([raw])

    assert raw == original, "编译器不得修改模型输入"
    assert len(compiled) == 1
    item = compiled[0]
    assert set(item) == FINDING_FIELDS
    assert item["recommended_text"] == fields.get("recommended_text", "")
    assert item["comment"] == fields.get("comment", "")
    assert item["verification_note"] == ""
    expected_original = fields.get("original_text", "")
    if action in {"replace", "delete"} and not expected_original:
        expected_original = QUOTE
    assert item["original_text"] == expected_original


def test_replace_without_recommended_text_has_action_choice_guidance() -> None:
    with pytest.raises(FindingsValidationError) as caught:
        compile_findings([_minimal("replace")])

    issue = caught.value.issues[0]
    assert issue.code == "required_nonempty"
    assert issue.path == "findings[0](id='f001').recommended_text"
    text = str(caught.value)
    assert "[required_nonempty]" in text
    assert "改 `delete`" in text
    assert "改 `comment`" in text
    assert "不要用重复原文" in text


def test_unknown_field_is_rejected_but_quote_context_is_allowed() -> None:
    typo = _minimal(recomended_text="新文本")
    with pytest.raises(FindingsValidationError) as caught:
        compile_findings([typo])
    assert caught.value.issues[0].code == "unknown_field"
    assert "recommended_text" in str(caught.value)

    contextual = _minimal(
        "delete",
        anchor={"quote": QUOTE, "quote_context": "第 4.2 条"},
    )
    assert compile_findings([contextual])[0]["anchor"]["quote_context"] == "第 4.2 条"


def test_non_string_required_field_reports_only_type_error() -> None:
    with pytest.raises(FindingsValidationError) as caught:
        compile_findings([_minimal("replace", recommended_text=123)])
    assert [issue.code for issue in caught.value.issues] == ["invalid_type"]


@pytest.mark.parametrize("action", [[], {}, 1, True, None])
def test_non_string_action_is_validation_error_not_type_error(action: object) -> None:
    with pytest.raises(FindingsValidationError) as caught:
        compile_findings([_minimal(action=action)])

    action_issues = [
        issue for issue in caught.value.issues if issue.path.endswith(".action")
    ]
    assert len(action_issues) == 1
    assert action_issues[0].code == "invalid_type"
    assert action_issues[0].action is None
    assert action_issues[0].field == "action"


@pytest.mark.parametrize(
    ("field", "value", "valid"),
    [
        ("original_text", None, True),
        ("recommended_text", None, False),
        ("comment", None, False),
        ("verification_note", None, False),
    ],
)
def test_null_contract_is_explicit(
    field: str, value: None, valid: bool
) -> None:
    item = _minimal("delete", **{field: value})
    if valid:
        expected = QUOTE if field == "original_text" else ""
        assert compile_findings([item])[0][field] == expected
        return

    with pytest.raises(FindingsValidationError) as caught:
        compile_findings([item])
    assert any(
        issue.code == "invalid_type" and issue.field == field
        for issue in caught.value.issues
    )


def test_repeated_action_hint_is_rendered_once() -> None:
    items = [
        _minimal("replace", id=f"f{i:03d}")
        for i in range(3)
    ]
    with pytest.raises(FindingsValidationError) as caught:
        compile_findings(items)

    assert len(caught.value.issues) == 3
    text = str(caught.value)
    assert text.count("若本意是删除原文") == 1
    assert text.count("[required_nonempty]") == 3
    assert all(issue.action == "replace" for issue in caught.value.issues)
    assert all(issue.field == "recommended_text" for issue in caught.value.issues)


def test_synthetic_legacy_batch_replays_four_two_zero_failures() -> None:
    """脱敏复刻事故批次：4 错 → 修两处后 2 错 → 改 delete 后通过。"""

    def batch(*, second: bool = False, third: bool = False) -> list[dict[str, Any]]:
        items = []
        for index in range(1, 13):
            fid = f"f{index:03d}"
            action = "delete" if third and index in {6, 7, 8} else "replace"
            recommended = f"替换文本 {index}"
            if index in {4, 6, 7, 8} and not second and not third:
                recommended = ""
            if index in {7, 8} and second and not third:
                recommended = ""
            if action == "delete" or (second and index == 6):
                action = "delete"
                recommended = ""
            items.append({
                **_minimal(action, id=fid),
                "original_text": "",
                "recommended_text": recommended,
                "comment": "合成审查意见",
                "verification_note": "",
            })
        return items

    with pytest.raises(FindingsValidationError) as first:
        compile_findings(batch())
    assert len(first.value.issues) == 4

    with pytest.raises(FindingsValidationError) as second_result:
        compile_findings(batch(second=True))
    assert len(second_result.value.issues) == 2
    assert {issue.finding_id for issue in second_result.value.issues} == {"f007", "f008"}

    final = batch(second=True, third=True)
    original = copy.deepcopy(final)
    compiled = compile_findings(final)
    assert final == original
    assert len(compiled) == 12
    assert [item["action"] for item in compiled[5:8]] == ["delete"] * 3


def test_verified_false_still_requires_note_but_true_may_omit_it() -> None:
    assert compile_findings([_minimal("delete")])[0]["verification_note"] == ""

    with pytest.raises(FindingsValidationError) as caught:
        compile_findings([_minimal("delete", verified=False)])
    assert any(issue.code == "verification_note_required" for issue in caught.value.issues)


@pytest.mark.parametrize(
    "expert",
    ["contract-law", "corporate-law", "ma-transaction-law"],
)
def test_direct_review_skill_matches_conditional_field_contract(expert: str) -> None:
    root = Path(__file__).resolve().parents[3] / ".prismclaw/experts"
    text = (root / expert / "skills/commercial-review-workflow/SKILL.md").read_text(
        encoding="utf-8"
    )
    assert "delivery_contract: contract-review" in text
    assert "公共必填字段只有" in text
    assert "不适用的字段直接省略" in text
    assert "`delete` |" in text and "省略；若显式传入则必须为空字符串" in text
    assert "`comment` |" in text
    assert "`replace` |" in text and "`insert` |" in text
    assert "空 `replace` 不会被自动改成 `delete`" in text
    assert "每条 finding 必填：" not in text


def test_legal_team_skill_keeps_handoff_boundary() -> None:
    path = (
        Path(__file__).resolve().parents[3]
        / ".prismclaw/experts/legal-team/skills/commercial-review-workflow/SKILL.md"
    )
    text = path.read_text(encoding="utf-8")
    flat = " ".join(text.replace("**", "").split())
    assert "submit_handoff" in text
    assert "不要在成员 session 调用 `submit_review_findings`" in text
    assert "不是 `submit_review_findings` 的合同 DTO" in flat
    assert "所有最终输出严格分四段" not in text
    assert "delivery_contract: contract-review" not in text

    workflow = (
        path.parents[2] / "skills/legal-workflows/SKILL.md"
    ).read_text(encoding="utf-8")
    assert "不是 `submit_review_findings` 的合同 DTO" in workflow

    playbook = (
        path.parents[2]
        / "skills/contract-law-playbook/references/commands/review.md"
    ).read_text(encoding="utf-8")
    assert "submit_handoff" in playbook
    assert "confirm_routing" not in playbook
    assert "调用 `submit_review_findings`" not in playbook


def test_tool_schema_does_not_globally_require_action_specific_fields() -> None:
    schema = finding_json_schema()
    assert schema["required"] == [
        "id",
        "severity",
        "clause",
        "anchor",
        "issue",
        "basis",
        "action",
        "verified",
    ]
    assert "recommended_text" not in schema["required"]
    assert "comment" not in schema["required"]
    assert "verification_note" not in schema["required"]
    assert schema["additionalProperties"] is False
    assert schema["properties"]["anchor"]["additionalProperties"] is False


def test_validate_envelope_returns_canonical_payload_without_mutating_input() -> None:
    payload = _envelope([_minimal("delete")])
    original = copy.deepcopy(payload)

    loaded = review_delivery.validate_findings(payload)

    assert payload == original
    assert loaded is not payload
    assert loaded["findings"][0]["original_text"] == QUOTE
    assert loaded["findings"][0]["recommended_text"] == ""
    assert loaded["findings"][0]["comment"] == ""
