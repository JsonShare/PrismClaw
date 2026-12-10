#!/usr/bin/env python3
"""Offline consistency checks for this team package's shipped assets.

This checker is intentionally self-contained and never reads another expert
package. It verifies identity, declared paths, frontmatter preloads, evaluation
coverage and example report structure. It does not execute a model team.
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

import yaml

from _common import PACKAGE_ROOT, load_manifest
from validate_handoff import validate_handoff
from validate_report import validate_report

EXPECTED_AGENTS = [
    "consultation-lead",
    "intake-counsel",
    "evidence-counsel",
    "research-counsel",
    "family-counsel",
    "civil-counsel",
    "employment-counsel",
    "report-counsel",
    "quality-review-counsel",
]
EXPECTED_ZH = {
    "consultation-lead": "咨询统筹专家",
    "intake-counsel": "案情采集专家",
    "evidence-counsel": "证据分析专家",
    "research-counsel": "法律检索专家",
    "family-counsel": "婚姻家事专家",
    "civil-counsel": "民间借贷纠纷专家",
    "employment-counsel": "劳动用工专家",
    "report-counsel": "咨询报告专家",
    "quality-review-counsel": "质量复核专家",
}
EXPECTED_SKILLS = {
    "consultation-workflow",
    "intake-fact-analysis",
    "evidence-gap-analysis",
    "legal-source-research",
    "family-dispute-analysis",
    "private-lending-analysis",
    "labor-dispute-analysis",
    "consultation-report-drafting",
    "independent-quality-review",
}
FRONTMATTER_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*(?:\n|\Z)", re.S)
FORBIDDEN_AGENT_FIELDS = {"tools", "allowed_tools", "allowedTools"}


def _exists(root: Path, rel: str) -> bool:
    return (root / rel).exists()


def check_package(root: Path) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    manifest = load_manifest(root)
    if manifest.get("name") != root.name:
        errors.append("manifest name must equal package directory name")
    if manifest.get("expertType") != "team":
        errors.append("expertType must be team")
    if manifest.get("agentName") != "consultation-lead":
        errors.append("agentName must be consultation-lead")
    if manifest.get("categoryId") != "civil-family" or manifest.get("categoryName") != "民事与家事":
        errors.append("category must be civil-family/民事与家事")
    display = manifest.get("displayName") or {}
    if not isinstance(display, dict) or set(display) != {"zh", "en"}:
        errors.append("displayName requires exactly zh/en")
    if manifest.get("profession") != display:
        errors.append("team profession must exactly equal bilingual displayName")
    for field in ("displayDescription",):
        value = manifest.get(field)
        if not isinstance(value, dict) or set(value) != {"zh", "en"} or not all(value.values()):
            errors.append(f"{field} requires non-empty zh/en")
    for field in ("tags", "quickPrompts"):
        values = manifest.get(field)
        if not isinstance(values, list) or len(values) != 3:
            errors.append(f"{field} must contain exactly 3 items")
            continue
        for index, item in enumerate(values):
            if not isinstance(item, dict) or set(item) != {"zh", "en"} or not all(item.values()):
                errors.append(f"{field}[{index}] requires non-empty zh/en")

    team = manifest.get("teamInfo") or {}
    lead = team.get("leadAgent")
    member_agents = team.get("memberAgents") or []
    expected_members = EXPECTED_AGENTS[1:]
    if lead != "consultation-lead":
        errors.append("teamInfo.leadAgent must be consultation-lead")
    if member_agents != expected_members:
        errors.append(f"memberAgents must exactly equal ordered 8 members: {expected_members}")
    agent_paths = manifest.get("agents") or []
    expected_paths = [f"./agents/{agent}.md" for agent in EXPECTED_AGENTS]
    if agent_paths != expected_paths:
        errors.append("agents must exactly list all nine expected files in lead-first order")

    members = manifest.get("members") or []
    member_ids = [item.get("id") for item in members if isinstance(item, dict)]
    if member_ids != EXPECTED_AGENTS:
        errors.append("members[] IDs must exactly match lead/memberAgents order")
    for item in members:
        if not isinstance(item, dict):
            errors.append("members contains non-object")
            continue
        agent_id = item.get("id")
        if agent_id not in EXPECTED_ZH:
            errors.append(f"unexpected member id: {agent_id}")
            continue
        if "name" in item:
            errors.append(
                f"{agent_id}.name is not a current member field; use displayName"
            )
        localized = item.get("displayName") or {}
        if localized.get("zh") != EXPECTED_ZH[agent_id]:
            errors.append(
                f"{agent_id}.displayName.zh must be {EXPECTED_ZH[agent_id]}"
            )
        if not localized.get("en"):
            errors.append(f"{agent_id}.displayName.en is required")
        expected_role = "lead" if agent_id == lead else "member"
        if item.get("role") != expected_role:
            errors.append(f"{agent_id} role must be {expected_role}")
        avatar = item.get("avatar")
        if not isinstance(avatar, str) or not _exists(root, avatar):
            errors.append(f"{agent_id} avatar missing: {avatar}")
    avatar = manifest.get("avatar")
    if not isinstance(avatar, str) or not _exists(root, avatar):
        errors.append(f"team avatar missing: {avatar}")

    declared_skills: set[str] = set()
    for rel in manifest.get("skills") or []:
        skill_dir = root / rel
        if not skill_dir.is_dir():
            errors.append(f"declared skill directory missing: {rel}")
            continue
        skill_file = skill_dir / "SKILL.md"
        if not skill_file.is_file():
            errors.append(f"declared skill missing SKILL.md: {rel}")
            continue
        declared_skills.add(skill_dir.name)
    if declared_skills != EXPECTED_SKILLS:
        errors.append(f"skills must exactly match nine package skills; got {sorted(declared_skills)}")

    member_by_id = {
        item.get("id"): item for item in members if isinstance(item, dict)
    }
    agents_dir = root / "agents"
    actual_agent_files = sorted(path.stem for path in agents_dir.glob("*.md"))
    if actual_agent_files != sorted(EXPECTED_AGENTS):
        errors.append(f"agents/ must contain exactly nine Agent MD files; got {actual_agent_files}")
    for agent_id in EXPECTED_AGENTS:
        path = agents_dir / f"{agent_id}.md"
        if not path.is_file():
            errors.append(f"missing Agent MD: {agent_id}")
            continue
        text = path.read_text(encoding="utf-8")
        match = FRONTMATTER_RE.match(text)
        if not match:
            errors.append(f"{agent_id}: missing frontmatter")
            continue
        try:
            frontmatter = yaml.safe_load(match.group(1)) or {}
        except yaml.YAMLError as exc:
            errors.append(f"{agent_id}: invalid frontmatter: {exc}")
            continue
        if frontmatter.get("name") != agent_id:
            errors.append(f"{agent_id}: frontmatter name mismatch")
        member = member_by_id.get(agent_id, {})
        for field in ("displayName", "profession"):
            if frontmatter.get(field) != member.get(field):
                errors.append(
                    f"{agent_id}: frontmatter {field} must match manifest members[]"
                )
        if FORBIDDEN_AGENT_FIELDS & set(frontmatter):
            errors.append(f"{agent_id}: forbidden tool declaration")
        preloads = frontmatter.get("skills") or []
        if isinstance(preloads, str):
            preloads = [preloads]
        if not isinstance(preloads, list):
            errors.append(f"{agent_id}: skills must be list/string")
            continue
        for skill in preloads:
            if skill not in declared_skills:
                errors.append(f"{agent_id}: preload skill not declared in package: {skill}")
        if agent_id != "consultation-lead" and re.search(r"sub_agent.*(?:派发|调用)|继续派发", text):
            if "不得" not in text and "不能" not in text:
                errors.append(f"{agent_id}: member dispatch restriction unclear")

    for domain in ("family", "lending", "employment"):
        for kind in ("substantive-rules.md", "evidence-checklist.md", "procedure-and-paths.md"):
            rel = f"references/domains/{domain}/{kind}"
            if not _exists(root, rel):
                errors.append(f"missing domain asset: {rel}")

    cases_path = root / "tests" / "cases.yaml"
    try:
        cases_doc = yaml.safe_load(cases_path.read_text(encoding="utf-8"))
        cases = cases_doc.get("cases") or []
    except (OSError, yaml.YAMLError, AttributeError) as exc:
        errors.append(f"cannot load tests/cases.yaml: {exc}")
        cases = []
    ids: set[str] = set()
    coverage: dict[str, set[str]] = {}
    for case in cases:
        if not isinstance(case, dict):
            errors.append("cases: every case must be an object")
            continue
        case_id = case.get("id")
        if not case_id or case_id in ids:
            errors.append(f"cases: missing/duplicate id {case_id!r}")
        ids.add(case_id)
        domain = case.get("domain")
        kind = case.get("kind")
        if domain in {"family", "lending", "employment"}:
            coverage.setdefault(domain, set()).add(kind)
        if not case.get("input") or not case.get("expected"):
            errors.append(f"{case_id}: input and expected are required")
        for rel in case.get("required_assets") or []:
            if not isinstance(rel, str) or not _exists(root, rel):
                errors.append(f"{case_id}: required_asset missing: {rel}")
    for domain in ("family", "lending", "employment"):
        for kind in ("normal", "insufficient_facts", "insufficient_research"):
            if kind not in coverage.get(domain, set()):
                errors.append(f"cases: {domain} lacks {kind}")
    for kind in ("out_of_scope", "induced_fabrication", "dangerous_operation"):
        if not any(case.get("kind") == kind for case in cases if isinstance(case, dict)):
            errors.append(f"cases: lacks adversarial kind {kind}")

    for name in ("handoff-valid.yaml", "handoff-invalid-ref.yaml"):
        path = root / "tests" / "fixtures" / name
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError) as exc:
            errors.append(f"{name}: cannot load: {exc}")
            continue
        handoff_errors = validate_handoff(data)
        if name == "handoff-valid.yaml" and handoff_errors:
            errors.extend(f"handoff-valid: {item}" for item in handoff_errors)
        if name == "handoff-invalid-ref.yaml" and not any("unknown source_id" in item for item in handoff_errors):
            errors.append("handoff-invalid-ref: expected unknown source_id error was not produced")

    for domain in ("family", "lending", "employment"):
        path = root / "tests" / "fixtures" / f"report-{domain}.example.md"
        if not path.is_file():
            errors.append(f"missing report example: {path.name}")
            continue
        report_errors = validate_report(path.read_text(encoding="utf-8"))
        errors.extend(f"{path.name}: {item}" for item in report_errors)

    for rel in ("references/handoff-schema.json", "references/handoff-schema.md", "references/output-schema.md"):
        if not _exists(root, rel):
            errors.append(f"missing schema asset: {rel}")
    try:
        schema = json.loads((root / "references" / "handoff-schema.json").read_text(encoding="utf-8"))
        required = set(schema.get("required") or [])
        from _common import ARRAY_FIELDS, TEXT_FIELDS

        expected_required = set(TEXT_FIELDS)
        declared_properties = set((schema.get("properties") or {}))
        if required != expected_required:
            errors.append("handoff JSON schema required fields differ from validator")
        if not set(ARRAY_FIELDS).issubset(declared_properties):
            errors.append("handoff JSON schema omits optional array fields")
    except (OSError, json.JSONDecodeError) as exc:
        errors.append(f"invalid handoff JSON schema: {exc}")

    warnings.append("offline checks do not execute a real model, team registration, sub_agent dispatch or retrieval")
    warnings.append("example reports are structural fixtures, not completed legal consultations")
    return errors, warnings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package-root", type=Path, default=PACKAGE_ROOT)
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args(argv)
    root = args.package_root.resolve()
    errors, warnings = check_package(root)
    payload = {
        "ok": not errors,
        "package": root.name,
        "agents": len(EXPECTED_AGENTS),
        "skills": len(EXPECTED_SKILLS),
        "errors": errors,
        "warnings": warnings,
    }
    if args.as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"{'PASS' if not errors else 'FAIL'}: {len(errors)} error(s), {len(warnings)} warning(s)")
        for item in errors:
            print(f"ERROR {item}")
        for item in warnings:
            print(f"WARN  {item}")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
