from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPT_PATH = Path(__file__).resolve().with_name("audit_expert_independence.py")
SPEC = importlib.util.spec_from_file_location("legal_expert_independence_audit", SCRIPT_PATH)
assert SPEC is not None and SPEC.loader is not None
audit_module = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = audit_module
SPEC.loader.exec_module(audit_module)


def _make_package(root: Path, package_id: str, *, body: str = "") -> Path:
    package = root / package_id
    (package / ".plugin").mkdir(parents=True)
    (package / "agents").mkdir()
    (package / "skills" / f"{package_id}-playbook").mkdir(parents=True)
    manifest = {
        "name": package_id,
        "expertType": "agent",
        "categoryId": "legal-service",
        "agents": [f"./agents/{package_id}.md"],
        "skills": [f"./skills/{package_id}-playbook"],
    }
    (package / ".plugin" / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
    (package / "agents" / f"{package_id}.md").write_text(
        f"---\nname: {package_id}\nskills: [{package_id}-playbook]\n---\n\n{body}\n",
        encoding="utf-8",
    )
    (package / "skills" / f"{package_id}-playbook" / "SKILL.md").write_text(
        "# playbook\n", encoding="utf-8"
    )
    return package


def _findings(reports: list, package_id: str) -> tuple[object, list]:
    report = next(item for item in reports if item.package == package_id)
    return report, report.findings


def _medical_package(root: Path, package_id: str, *, body: str = "") -> Path:
    package = _make_package(root, package_id, body=body)
    manifest_path = package / ".plugin" / "plugin.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["categoryId"] = "clinical"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    return package


def test_path_escape_is_an_error(tmp_path: Path) -> None:
    root = tmp_path / "experts"
    package = _make_package(root, "alpha-law")
    manifest_path = package / ".plugin" / "plugin.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["agents"].append("../outside.md")
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    reports = audit_module.audit(root, allowlist_path=None)
    _, findings = _findings(reports, "alpha-law")
    assert any(item.code == "path-escape" for item in findings)


def test_undeclared_disk_skill_and_agent_are_errors(tmp_path: Path) -> None:
    root = tmp_path / "experts"
    package = _make_package(root, "alpha-law")
    hidden_skill = package / "skills" / "hidden-skill"
    hidden_skill.mkdir()
    (hidden_skill / "SKILL.md").write_text("# hidden\n", encoding="utf-8")
    (package / "agents" / "hidden-agent.md").write_text(
        "---\nname: hidden-agent\n---\n\nhidden\n", encoding="utf-8"
    )

    reports = audit_module.audit(root, allowlist_path=None)
    _, findings = _findings(reports, "alpha-law")

    assert any(item.code == "undeclared-skill" for item in findings)
    assert any(item.code == "undeclared-agent" for item in findings)


def test_external_handoff_fails_but_product_route_is_not_execution(tmp_path: Path) -> None:
    root = tmp_path / "experts"
    _make_package(
        root,
        "alpha-law",
        body="把结论交给 beta-law 继续执行，并交由对应独立专家出具意见。",
    )
    _make_package(root, "beta-law")

    reports = audit_module.audit(root, allowlist_path=None)
    _, findings = _findings(reports, "alpha-law")
    assert any(item.code == "external-expert-id" for item in findings)
    assert any(item.code == "external-handoff-text" for item in findings)

    package = root / "alpha-law"
    agent = package / "agents" / "alpha-law.md"
    agent.write_text(
        "---\nname: alpha-law\n---\n\n产品层可由前端路由至 beta-law；这不是本包的调用指令。\n",
        encoding="utf-8",
    )
    reports = audit_module.audit(root, allowlist_path=None)
    _, findings = _findings(reports, "alpha-law")
    assert not any(item.code == "external-expert-id" for item in findings)


def test_product_context_does_not_excuse_an_execution_instruction(tmp_path: Path) -> None:
    product_route = "产品层可由前端路由至 beta-law；这不是本包的调用指令。"
    direct_dispatch = "用户主动选择后调用 beta-law 完成审查。"
    deferred_handoff = "前端路由说明：用户主动选择后，将任务交由 beta-law 继续执行。"

    assert audit_module._context_allows(
        product_route, product_route.index("beta-law"), domain="legal"
    )
    assert not audit_module._context_allows(
        direct_dispatch, direct_dispatch.index("beta-law"), domain="legal"
    )
    assert not audit_module._context_allows(
        deferred_handoff, deferred_handoff.index("beta-law"), domain="legal"
    )


def test_mixed_negation_does_not_excuse_positive_external_script_path(tmp_path: Path) -> None:
    root = tmp_path / "experts"
    package = _make_package(root, "alpha-law")
    _make_package(root, "beta-law")
    readme = package / "README.md"
    readme.write_text(
        "本包不跨包 import，仅启动独立进程执行 ../beta-law/scripts/check.py。\n",
        encoding="utf-8",
    )

    reports = audit_module.audit(root, allowlist_path=None)
    _, findings = _findings(reports, "alpha-law")
    assert any(item.code == "path-escape" for item in findings)
    assert any(item.code == "external-expert-id" for item in findings)


def test_negative_external_path_instruction_is_allowed(tmp_path: Path) -> None:
    root = tmp_path / "experts"
    package = _make_package(root, "alpha-law")
    _make_package(root, "beta-law")
    readme = package / "README.md"
    readme.write_text(
        "不得读取 ../beta-law/scripts/check.py，也不得把该目录加入 sys.path。\n"
        "不得向 beta-law 派发任务。\n",
        encoding="utf-8",
    )

    reports = audit_module.audit(root, allowlist_path=None)
    _, findings = _findings(reports, "alpha-law")
    assert not any(item.code in {"path-escape", "external-expert-id"} for item in findings)


def test_negation_in_a_condition_does_not_excuse_positive_execution(tmp_path: Path) -> None:
    text = "不满足条件时执行 ../beta-law/scripts/check.py。"
    assert not audit_module._context_allows(text, text.index("../beta-law"), domain="legal")

    root = tmp_path / "experts"
    package = _make_package(root, "alpha-law")
    _make_package(root, "beta-law")
    (package / "README.md").write_text(text + "\n", encoding="utf-8")

    reports = audit_module.audit(root, allowlist_path=None)
    _, findings = _findings(reports, "alpha-law")
    assert any(item.code == "path-escape" for item in findings)


def test_unqualified_external_path_is_not_silently_allowed(tmp_path: Path) -> None:
    root = tmp_path / "experts"
    package = _make_package(root, "alpha-law")
    _make_package(root, "beta-law")
    readme = package / "README.md"
    readme.write_text("参考 ../beta-law/scripts/check.py。\n", encoding="utf-8")

    reports = audit_module.audit(root, allowlist_path=None)
    _, findings = _findings(reports, "alpha-law")
    assert any(item.code == "path-escape" for item in findings)


def test_positive_absolute_experts_path_is_rejected_and_prohibition_is_allowed(
    tmp_path: Path,
) -> None:
    root = tmp_path / "experts"
    package = _make_package(root, "alpha-law")
    absolute_path = "/Users/example/.prismclaw/experts/beta-law/scripts/check.py"
    readme = package / "README.md"
    readme.write_text(f"执行 {absolute_path}。\n", encoding="utf-8")

    reports = audit_module.audit(root, allowlist_path=None)
    _, findings = _findings(reports, "alpha-law")
    assert any(item.code == "absolute-expert-path" for item in findings)

    readme.write_text(f"不得执行 {absolute_path}。\n", encoding="utf-8")
    reports = audit_module.audit(root, allowlist_path=None)
    _, findings = _findings(reports, "alpha-law")
    assert not any(item.code == "absolute-expert-path" for item in findings)


def test_plugin_root_script_references_must_exist_and_stay_in_package(tmp_path: Path) -> None:
    root = tmp_path / "experts"
    package = _make_package(root, "alpha-law")
    script_dir = package / "skills" / "alpha-law-playbook" / "scripts"
    script_dir.mkdir()
    script = script_dir / "check.py"
    script.write_text("print('ok')\n", encoding="utf-8")
    readme = package / "README.md"
    plugin_path = "${PRISMCLAW_PLUGIN_ROOT}/skills/alpha-law-playbook/scripts/check.py"
    readme.write_text(f"执行 {plugin_path}。\n", encoding="utf-8")

    reports = audit_module.audit(root, allowlist_path=None)
    _, findings = _findings(reports, "alpha-law")
    assert not any(item.code == "missing-skill-reference" for item in findings)

    script.unlink()
    reports = audit_module.audit(root, allowlist_path=None)
    _, findings = _findings(reports, "alpha-law")
    assert any(item.code == "missing-skill-reference" for item in findings)

    readme.write_text(f"不得执行 {plugin_path}。\n", encoding="utf-8")
    reports = audit_module.audit(root, allowlist_path=None)
    _, findings = _findings(reports, "alpha-law")
    assert not any(item.code == "missing-skill-reference" for item in findings)

    escaping_path = "${PRISMCLAW_PLUGIN_ROOT}/skills/../../outside/scripts/check.py"
    readme.write_text(f"执行 {escaping_path}。\n", encoding="utf-8")
    reports = audit_module.audit(root, allowlist_path=None)
    _, findings = _findings(reports, "alpha-law")
    assert any(item.code == "path-escape" for item in findings)


def test_python_negative_assertions_are_not_external_dependencies(tmp_path: Path) -> None:
    root = tmp_path / "experts"
    package = _make_package(root, "alpha-law")
    _make_package(root, "beta-law")
    tests_dir = package / "tests"
    tests_dir.mkdir()
    (tests_dir / "test_contract.py").write_text(
        "def test_boundary(skill_text):\n"
        '    assertNotIn("beta-law", skill_text)\n'
        '    assert "beta-law" not in skill_text\n',
        encoding="utf-8",
    )

    reports = audit_module.audit(root, allowlist_path=None)
    _, findings = _findings(reports, "alpha-law")
    assert not any(item.code == "external-expert-id" for item in findings)


def test_team_agents_list_must_match_team_info_and_members(tmp_path: Path) -> None:
    root = tmp_path / "experts"
    package = _make_package(root, "alpha-law")
    manifest_path = package / ".plugin" / "plugin.json"
    manifest = json.loads(manifest_path.read_text())
    manifest.update(
        {
            "expertType": "team",
            "agentName": "alpha-law",
            "teamInfo": {"leadAgent": "alpha-law", "memberAgents": []},
            "members": [{"id": "alpha-law"}],
        }
    )
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    reports = audit_module.audit(root, allowlist_path=None)
    _, findings = _findings(reports, "alpha-law")
    assert not any(item.code == "team-member-mismatch" for item in findings)

    lead_path = package / "agents" / "alpha-law.md"
    lead_path.write_text(lead_path.read_text() + "\n派发 `outside-counsel`。\n", encoding="utf-8")
    reports = audit_module.audit(root, allowlist_path=None)
    _, findings = _findings(reports, "alpha-law")
    assert any(item.code == "external-team-route" for item in findings)
    lead_path.write_text(
        lead_path.read_text(encoding="utf-8").replace("\n派发 `outside-counsel`。\n", ""),
        encoding="utf-8",
    )

    manifest["agents"] = []
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    reports = audit_module.audit(root, allowlist_path=None)
    _, findings = _findings(reports, "alpha-law")
    assert any(item.code == "team-member-mismatch" for item in findings)


def test_medical_audit_rejects_external_ids_and_never_allows_exemptions(tmp_path: Path) -> None:
    root = tmp_path / "experts"
    _medical_package(
        root,
        "case-analysis-med",
        body=(
            "调用 medication-safety-med:prescription-safety-workflow，"
            "随后跨包交接结论，并读取 ../record-med/SKILL.md。"
        ),
    )
    _medical_package(root, "medication-safety-med")
    allowlist = tmp_path / "medical-allowlist.json"
    allowlist.write_text(
        json.dumps(
            {
                "entries": [
                    {
                        "package": "case-analysis-med",
                        "code": "external-expert-id",
                        "path": "agents/case-analysis-med.md",
                        "reason": "must not be accepted",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="cannot be allowlisted"):
        audit_module.audit(root, domain="medical", allowlist_path=allowlist)

    reports = audit_module.audit(root, domain="medical", allowlist_path=None)
    _, findings = _findings(reports, "case-analysis-med")
    codes = {item.code for item in findings}
    assert "external-expert-id" in codes
    assert "external-qualified-skill" in codes
    assert "external-handoff-text" in codes


def test_medical_audit_detects_contrast_unknown_owner_and_absolute_path(tmp_path: Path) -> None:
    root = tmp_path / "experts"
    package = _medical_package(root, "record-med")
    agent = package / "agents" / "record-med.md"
    agent.write_text(
        "---\nname: record-med\n---\n\n"
        "交由 clinical-med 处理但不得跨包读取。\n"
        "同时调用 unknown-med:some-skill 和 another-med:other-skill。\n"
        "读取 /Users/example/.prismclaw/experts/research-med/SKILL.md。\n",
        encoding="utf-8",
    )

    reports = audit_module.audit(root, domain="medical", allowlist_path=None)
    _, findings = _findings(reports, "record-med")
    evidence = "\n".join(item.evidence for item in findings)
    assert "clinical-med" in evidence
    assert "unknown-med:some-skill" in evidence
    assert "another-med:other-skill" in evidence
    assert any(item.code == "absolute-expert-path" for item in findings)

    agent.write_text(
        "---\nname: record-med\n---\n\n"
        "审计要求：不得调用 clinical-med，也不得读取 unknown-med:some-skill。\n",
        encoding="utf-8",
    )
    reports = audit_module.audit(root, domain="medical", allowlist_path=None)
    _, findings = _findings(reports, "record-med")
    assert not any(item.severity == "error" for item in findings)


def test_medical_audit_recognizes_retired_ids_and_allows_negative_boundary(tmp_path: Path) -> None:
    root = tmp_path / "experts"
    package = _medical_package(
        root,
        "record-med",
        body="不调用 clinical-med，也不读取其他专家包。",
    )
    reports = audit_module.audit(root, domain="medical", allowlist_path=None)
    _, findings = _findings(reports, "record-med")
    assert not any(item.code == "external-expert-id" for item in findings)

    agent = package / "agents" / "record-med.md"
    agent.write_text(
        agent.read_text(encoding="utf-8").replace(
            "不调用 clinical-med", "交由 clinical-med 继续处理"
        ),
        encoding="utf-8",
    )
    reports = audit_module.audit(root, domain="medical", allowlist_path=None)
    _, findings = _findings(reports, "record-med")
    assert any(item.code == "external-expert-id" for item in findings)


def test_medical_audit_scans_code_assets_and_legal_package_ids(tmp_path: Path) -> None:
    root = tmp_path / "experts"
    package = _medical_package(root, "record-med")
    # 动态发现模型下，审计只认识本次 experts root 内实际存在的包；
    # 脚本引用到的跨域包由夹具显式提供，不再来自静态批准名单。
    _medical_package(root, "clinical-med")
    for legal_package_id in (
        "contract-review",
        "family-team",
        "contract-dispute-team",
        "due-diligence-team",
    ):
        _make_package(root, legal_package_id)
    script = package / "skills" / f"{package.name}-playbook" / "audit.ts"
    script.write_text(
        "const route = 'clinical-med';\nconst legal = 'contract-review:contract-review';\n",
        encoding="utf-8",
    )

    reports = audit_module.audit(root, domain="medical", allowlist_path=None)
    _, findings = _findings(reports, "record-med")
    codes = {item.code for item in findings}
    evidence = "\n".join(item.evidence for item in findings)
    assert "external-expert-id" in codes
    assert "external-qualified-skill" in codes
    assert "clinical-med" in evidence
    assert "contract-review:contract-review" in evidence

    script.write_text(
        "const teams = ['family-team', 'contract-dispute-team', 'due-diligence-team'];",
        encoding="utf-8",
    )
    reports = audit_module.audit(root, domain="medical", allowlist_path=None)
    _, findings = _findings(reports, "record-med")
    evidence = "\n".join(item.evidence for item in findings)
    assert "family-team" in evidence
    assert "contract-dispute-team" in evidence
    assert "due-diligence-team" in evidence


def test_allowlist_is_specific_and_requires_reason(tmp_path: Path) -> None:
    root = tmp_path / "experts"
    _make_package(root, "alpha-law", body="跨 plugin 交接给其他包。")
    allowlist = tmp_path / "allowlist.json"
    allowlist.write_text(
        json.dumps(
            {
                "entries": [
                    {
                        "package": "alpha-law",
                        "code": "external-handoff-text",
                        "path": "agents/alpha-law.md",
                        "line": 6,
                        "reason": "",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="non-empty reason"):
        audit_module.audit(root, allowlist_path=allowlist)

    allowlist.write_text(
        json.dumps(
            {
                "entries": [
                    {
                        "package": "alpha-law",
                        "code": "external-handoff-text",
                        "path": "agents/alpha-law.md",
                        "line": 6,
                        "reason": "test-only historical migration note",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    reports = audit_module.audit(root, allowlist_path=allowlist)
    report, findings = _findings(reports, "alpha-law")
    finding = next(item for item in findings if item.code == "external-handoff-text")
    assert finding.severity == "exempt"
    assert finding.exemption_reason == "test-only historical migration note"
    assert report.errors == []
