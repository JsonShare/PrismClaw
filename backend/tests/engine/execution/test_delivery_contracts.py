"""审阅 profile、唯一持久绑定与完成准则测试。"""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from pathlib import Path

import pytest
from pydantic import ValidationError

from prismclaw.engine.execution.delivery.contracts import completion_criteria
from prismclaw.engine.toolkit.document_review.profile import (
    ReviewProfileError,
    contract_for_skill,
)
from prismclaw.runtime.skills.parser import parse_skill_file
from prismclaw.schema.agent.task_types import DeliveryContract, TaskSpec
from prismclaw.schema.agent.types import RunRequest


def profile_payload() -> dict:
    return {
        "schema": "document-review-profile-v1",
        "version": "1.0.0",
        "finding_schema": {
            "properties": {"severity": {"type": "string", "enum": ["high", "low"]}},
            "required": ["severity"],
        },
        "hints": {"severity": "选择风险等级"},
        "report": {
            "title": "审阅报告",
            "filename_suffix": "_审阅报告.md",
            "source_note": "原文与核验说明来自 findings。",
            "disclaimer": "由当前专家配置的说明。",
            "fields": [{"key": "severity", "label": "等级"}],
        },
        "annotation": {
            "badge_field": "severity",
            "labels": {"high": "高", "low": "低"},
            "colors": {"high": "ff0000", "low": "00ff00"},
            "context_fields": [],
            "footer": "AI 辅助审阅",
        },
    }


def _write_skill(tmp_path: Path) -> str:
    path = tmp_path / "SKILL.md"
    path.write_text(
        "---\n"
        "name: demo\n"
        "description: demo\n"
        "allowed_tools: [submit_document_review]\n"
        "---\n\n正文\n",
        encoding="utf-8",
    )
    return str(path)


def _write_profile(tmp_path: Path, payload: dict | None = None) -> None:
    (tmp_path / "review_profile.json").write_text(
        json.dumps(payload or profile_payload(), ensure_ascii=False), encoding="utf-8"
    )


def _contract() -> DeliveryContract:
    return DeliveryContract(
        name="expert:review", profile_json=json.dumps(profile_payload(), ensure_ascii=False)
    )


def test_contract_is_immutable_canonical_and_round_trips() -> None:
    raw = profile_payload()
    raw["version"] = "1.0.0"
    contract = DeliveryContract(name="expert:review", profile_json=json.dumps(raw))

    with pytest.raises(ValidationError):
        contract.name = "changed"  # type: ignore[misc]

    restored = DeliveryContract.model_validate_json(contract.model_dump_json())
    assert restored == contract
    assert restored.profile == raw
    assert len(restored.profile_fingerprint) == 16
    assert restored.report_suffix == "_审阅报告.md"


def test_completion_criteria_require_report_and_receipt() -> None:
    criteria = completion_criteria(_contract())
    assert [criterion.kind for criterion in criteria] == [
        "file_exists",
        "template_verified",
    ]
    assert all(criterion.target == "outbox/*/*_审阅报告.md" for criterion in criteria)
    assert all(criterion.scope == "artifact_set" for criterion in criteria)
    assert criteria[1].verifier == "document-review-receipt-v1"


def test_profile_builds_qualified_contract(tmp_path: Path) -> None:
    _write_profile(tmp_path)
    manifest = parse_skill_file(_write_skill(tmp_path))

    contract = contract_for_skill(manifest, skill_ref="expert:review")

    assert contract.name == "expert:review"
    assert contract.profile["report"]["title"] == "审阅报告"
    assert contract.profile_fingerprint


@pytest.mark.parametrize("expert", ["contract-law", "corporate-law", "ma-transaction-law"])
def test_expert_profile_builds_without_other_package_files(
    tmp_path: Path, expert: str
) -> None:
    root = Path(__file__).resolve().parents[3] / ".prismclaw/experts"
    source = root / expert / "skills/commercial-review-workflow"
    isolated = tmp_path / expert
    isolated.mkdir()
    for name in ("SKILL.md", "review_profile.json"):
        shutil.copyfile(source / name, isolated / name)

    manifest = parse_skill_file(isolated / "SKILL.md")
    contract = contract_for_skill(manifest, skill_ref=f"{expert}:commercial-review-workflow")

    assert contract.name == f"{expert}:commercial-review-workflow"
    assert contract.profile["report"]["title"]


def test_missing_profile_fails(tmp_path: Path) -> None:
    manifest = parse_skill_file(_write_skill(tmp_path))
    with pytest.raises(ReviewProfileError, match="缺少"):
        contract_for_skill(manifest, skill_ref="e:r")


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (
            lambda p: p["finding_schema"]["properties"].update({"issue": {"type": "string"}}),
            "不得覆盖",
        ),
        (
            lambda p: p["finding_schema"]["properties"].update(
                {"anchor": {"type": "object"}}
            ),
            "不得覆盖",
        ),
        (
            lambda p: p["finding_schema"].update({"$ref": "https://example.invalid/schema"}),
            "不得使用 \\$ref",
        ),
        (
            lambda p: p["finding_schema"].update(
                {"$dynamicRef": "https://example.invalid/schema"}
            ),
            "不得使用 \\$dynamicRef",
        ),
        (
            lambda p: p["finding_schema"].update({"minProperties": "many"}),
            "不是合法 JSON Schema",
        ),
        (lambda p: p["report"]["fields"].append({"key": "missing", "label": "缺失"}), "未声明"),
        (lambda p: p["annotation"]["labels"].pop("high"), "标签或颜色"),
        (
            lambda p: p["finding_schema"]["properties"]["severity"].pop("enum"),
            "必须声明非空字符串 enum",
        ),
        (lambda p: p["report"].update({"filename_suffix": "../x.md"}), "后缀"),
        (
            lambda p: p.update({
                "delivery": {
                    "required_artifacts": ["outbox/*/*.md"],
                    "tool_exclusive_outbox": True,
                    "submit_tool": "submit_document_review",
                }
            }),
            "profile 含未支持字段: delivery",
        ),
        (lambda p: p["report"].update({"required_artifacts": []}), "report 含未支持字段"),
        (lambda p: p["hints"].update({"obsolete": "..."}), "hints 含未支持字段"),
    ],
)
def test_invalid_profile_declarations_fail(
    tmp_path: Path, change: Callable[[dict], None], message: str
) -> None:
    payload = profile_payload()
    change(payload)
    _write_profile(tmp_path, payload)
    manifest = parse_skill_file(_write_skill(tmp_path))
    with pytest.raises(ReviewProfileError, match=message):
        contract_for_skill(manifest, skill_ref="e:r")


def test_delivery_contract_frontmatter_is_ignored(tmp_path: Path) -> None:
    path = tmp_path / "SKILL.md"
    path.write_text(
        "---\nname: demo\ndescription: demo\nobsolete_contract_name: contract-review\n---\n",
        encoding="utf-8",
    )
    manifest = parse_skill_file(str(path))
    assert not hasattr(manifest, "delivery_contract")


@pytest.mark.parametrize(
    ("profile_json", "message"),
    [
        ("{}", "profile.schema"),
        (
            json.dumps({"schema": "document-review-profile-v1", "version": "1"}),
            "finding_schema.properties",
        ),
        (
            json.dumps({
                "schema": "document-review-profile-v1",
                "version": "1",
                "finding_schema": {"properties": {}},
                "report": {"filename_suffix": "../x.md"},
            }),
            "report.title",
        ),
    ],
)
def test_persisted_contract_requires_complete_renderable_profile(
    profile_json: str, message: str
) -> None:
    with pytest.raises(ValidationError, match=message):
        DeliveryContract(name="expert:review", profile_json=profile_json)


def test_persisted_contract_rejects_unsafe_suffix_with_full_profile() -> None:
    raw = profile_payload()
    raw["report"]["filename_suffix"] = "../x.md"
    with pytest.raises(ValidationError, match="filename_suffix"):
        DeliveryContract(name="expert:review", profile_json=json.dumps(raw))


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (
            lambda profile: profile["finding_schema"]["properties"].update(
                {"issue": {"type": "string"}}
            ),
            "不得覆盖核心字段",
        ),
        (
            lambda profile: profile["finding_schema"].update(
                {"$ref": "https://example.invalid/schema"}
            ),
            "不得使用 \\$ref",
        ),
        (
            lambda profile: profile["finding_schema"].update({"minProperties": "many"}),
            "不是合法 JSON Schema",
        ),
    ],
)
def test_persisted_contract_uses_full_activation_validation(
    change: Callable[[dict], None], message: str
) -> None:
    raw = profile_payload()
    change(raw)
    with pytest.raises(ValidationError, match=message):
        DeliveryContract(name="expert:review", profile_json=json.dumps(raw))


def test_review_contract_requires_root_inline_execution(tmp_path: Path) -> None:
    from prismclaw.schema.agent.domains import SkillExecutionMode

    _write_profile(tmp_path)
    manifest = parse_skill_file(_write_skill(tmp_path)).model_copy(
        update={"execution_mode": SkillExecutionMode.SUBAGENT}
    )
    with pytest.raises(ReviewProfileError, match="execution_mode 必须为 inline"):
        contract_for_skill(manifest, skill_ref="expert:review")


def test_legacy_delivery_contracts_field_is_rejected() -> None:
    with pytest.raises(ValidationError, match="delivery_contracts"):
        TaskSpec.model_validate(
            {
                "task_id": "t1",
                "session_id": "s1",
                "goal": "审查",
                "attachment_refs": [],
                "designated_skills": [],
                "delivery_contracts": ["contract-review"],
            }
        )


def test_run_request_defaults_to_no_review_binding() -> None:
    request = RunRequest(
        session_id="s1",
        workspace_id="w1",
        agent_id="a1",
        user_message="普通问答",
        sandbox_policy=object(),
    )
    assert request.review_contract is None
