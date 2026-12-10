#!/usr/bin/env python3
"""Static, read-only validation for the record-quality-team package.

This checks package identity, four-seat consistency, local assets, issue and
recheck contracts, and the synthetic cases. It does not invoke agents and is
not evidence of a real team run or clinical acceptance.

Usage: python scripts/validate_package.py [--json]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
LEAD = "record-quality-lead"
MEMBERS = ["record-reviewer", "medical-data-quality", "privacy-reviewer"]
AGENTS = [LEAD, *MEMBERS]
SKILLS = {
    LEAD: "record-quality-orchestration",
    "record-reviewer": "clinical-record-review",
    "medical-data-quality": "medical-data-quality",
    "privacy-reviewer": "record-privacy-review",
}
MEMBER_NAMES = {
    LEAD: "质控统筹专家",
    "record-reviewer": "病历审查专家",
    "medical-data-quality": "医疗数据质量专家",
    "privacy-reviewer": "医疗隐私合规专家",
}
REQUIRED_ISSUE_FIELDS = {
    "issue_id",
    "member_id",
    "original_location",
    "evidence_quote",
    "issue_type",
    "problem",
    "severity",
    "severity_basis",
    "basis",
    "recommendation",
    "recheck_status",
    "recheck_records",
    "confidence",
    "source_refs",
}
FRONTMATTER_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*(?:\n|\Z)", re.S)
LINK_RE = re.compile(r"(?<!!)\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
LOCAL_CODE_PATH_RE = re.compile(r"`((?:references|skills|scripts|tests|agents)/[A-Za-z0-9_./-]+)`")


class Validation:
    def __init__(self) -> None:
        self.errors: list[str] = []

    def check(self, condition: bool, message: str) -> None:
        if not condition:
            self.errors.append(message)


def _load_yaml(path: Path) -> dict[str, object]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {}


def _display_zh(value: object) -> str:
    if not isinstance(value, dict):
        return ""
    zh = value.get("zh")
    return zh if isinstance(zh, str) else ""


def _check_local_path(validation: Validation, source: Path, target: str, *, label: str) -> None:
    clean = target.split("#", 1)[0].strip("<>")
    if not clean or re.match(r"^[a-z]+://", clean) or clean.startswith("mailto:"):
        return
    base = source.parent if source.is_file() else source
    candidate = (base / clean).resolve()
    root = ROOT.resolve()
    validation.check(candidate.is_relative_to(root), f"{label}: path escapes package: {target}")
    if candidate.is_relative_to(root):
        validation.check(candidate.exists(), f"{label}: missing local path: {target}")


def _check_issue(validation: Validation, issue: dict[str, object], where: str) -> None:
    validation.check(isinstance(issue, dict), f"{where}: issue must be object")
    if not isinstance(issue, dict):
        return
    missing = REQUIRED_ISSUE_FIELDS - set(issue)
    validation.check(not missing, f"{where}: missing fields {sorted(missing)}")
    for field in sorted(REQUIRED_ISSUE_FIELDS - {"recheck_records", "source_refs", "basis"}):
        value = issue.get(field)
        validation.check(
            value is not None and value != "" and value != [],
            f"{where}.{field}: must not be empty",
        )
    validation.check(issue.get("member_id") in MEMBERS, f"{where}: invalid member_id")
    validation.check(issue.get("severity") in {"high", "medium", "low"}, f"{where}: severity")
    validation.check(
        issue.get("recheck_status")
        in {"pending", "closed_after_recheck", "open_after_recheck", "blocked"},
        f"{where}: recheck_status",
    )
    basis = issue.get("basis")
    validation.check(
        isinstance(basis, dict)
        and bool(basis.get("statement"))
        and isinstance(basis.get("needs_verification"), bool),
        f"{where}: basis statement and needs_verification are required",
    )
    refs = issue.get("source_refs")
    validation.check(isinstance(refs, list) and bool(refs), f"{where}: source_refs required")
    if isinstance(refs, list):
        for index, ref in enumerate(refs):
            validation.check(
                isinstance(ref, dict) and bool(ref.get("source_id")) and bool(ref.get("location")),
                f"{where}.source_refs[{index}]: source_id/location required",
            )
    records = issue.get("recheck_records")
    validation.check(isinstance(records, list), f"{where}: recheck_records must be list")
    if isinstance(records, list):
        if issue.get("recheck_status") == "pending":
            validation.check(
                not records, f"{where}: pending issue cannot claim a completed recheck"
            )
        if issue.get("recheck_status") in {"closed_after_recheck", "open_after_recheck"}:
            validation.check(bool(records), f"{where}: terminal recheck status needs evidence")
        for index, record in enumerate(records):
            prefix = f"{where}.recheck_records[{index}]"
            validation.check(isinstance(record, dict), f"{prefix}: object required")
            if not isinstance(record, dict):
                continue
            validation.check(
                record.get("result") == issue.get("recheck_status")
                or record.get("result") == "blocked",
                f"{prefix}: result mismatch",
            )
            validation.check(bool(record.get("material_version")), f"{prefix}: material_version")
            validation.check(
                record.get("reviewer_member_id") == issue.get("member_id"),
                f"{prefix}: original reviewer required",
            )
            validation.check(bool(record.get("new_evidence")), f"{prefix}: new_evidence required")
            validation.check(bool(record.get("checked_at")), f"{prefix}: checked_at")


def validate() -> list[str]:
    v = Validation()
    manifest_path = ROOT / ".plugin" / "plugin.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return [f"cannot read manifest: {exc}"]

    v.check(manifest.get("name") == "record-quality-team", "name")
    v.check(manifest.get("expertType") == "team", "expertType must be team")
    v.check(manifest.get("agentName") == LEAD, "agentName")
    v.check(manifest.get("categoryId") == "medical-quality", "categoryId")
    v.check(manifest.get("categoryName") == "病历质控", "categoryName")
    display_name = manifest.get("displayName") or {}
    profession = manifest.get("profession") or {}
    v.check(_display_zh(display_name) == "病历质控专家团", "displayName.zh")
    v.check(profession == display_name, "team profession must equal displayName")
    v.check(len(manifest.get("quickPrompts") or []) == 3, "exactly 3 quickPrompts")
    v.check(len(manifest.get("tags") or []) == 3, "exactly 3 tags")
    for index, prompt in enumerate(manifest.get("quickPrompts") or []):
        v.check(
            bool(prompt.get("zh")) and bool(prompt.get("en")), f"quickPrompts[{index}] bilingual"
        )

    team_info = manifest.get("teamInfo") or {}
    v.check(team_info.get("leadAgent") == LEAD, "teamInfo.leadAgent")
    v.check(team_info.get("memberAgents") == MEMBERS, "teamInfo.memberAgents exact order")
    expected_agent_paths = [f"./agents/{agent}.md" for agent in AGENTS]
    v.check(manifest.get("agents") == expected_agent_paths, "agents exact ordered paths")
    expected_skill_paths = [f"./skills/{SKILLS[agent]}" for agent in AGENTS]
    v.check(manifest.get("skills") == expected_skill_paths, "skills exact ordered paths")

    members = manifest.get("members") or []
    v.check([m.get("id") for m in members] == AGENTS, "members IDs/order")
    for member in members:
        agent = member.get("id", "<missing>")
        expected_role = "lead" if agent == LEAD else "member"
        v.check(member.get("role") == expected_role, f"members.{agent}.role")
        v.check(
            _display_zh(member.get("displayName")) == MEMBER_NAMES.get(agent),
            f"members.{agent}.displayName",
        )
        avatar = member.get("avatar", "")
        v.check(
            avatar.startswith("avatars/") and avatar.endswith(".png"),
            f"members.{agent}.avatar path",
        )
        _check_local_path(v, ROOT, avatar, label=f"members.{agent}")
        if avatar:
            image = ROOT / avatar
            if image.is_file():
                v.check(image.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n", f"{avatar}: PNG signature")
    _check_local_path(v, ROOT, manifest.get("avatar", ""), label="team avatar")
    v.check((ROOT / "avatars" / "team.png").is_file(), "team avatar exists")
    v.check(
        sorted(p.name for p in (ROOT / "avatars").glob("*.png"))
        == sorted([f"{agent}.png" for agent in AGENTS] + ["team.png"]),
        "avatar directory must exactly match four roles and team",
    )

    declared_skills = {Path(path).name for path in manifest.get("skills") or []}
    for agent in AGENTS:
        path = ROOT / "agents" / f"{agent}.md"
        v.check(path.is_file(), f"missing agent {agent}")
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        match = FRONTMATTER_RE.match(text)
        v.check(bool(match), f"{agent}: frontmatter")
        if not match:
            continue
        frontmatter = yaml.safe_load(match.group(1))
        v.check(frontmatter.get("name") == agent, f"{agent}: frontmatter name")
        v.check(
            _display_zh(frontmatter.get("displayName")) == MEMBER_NAMES[agent],
            f"{agent}: displayName",
        )
        v.check(frontmatter.get("skills") == [SKILLS[agent]], f"{agent}: preload skill")
        v.check(
            not ({"tools", "allowed_tools", "allowedTools"} & set(frontmatter)),
            f"{agent}: tools forbidden",
        )
        v.check(bool(text[match.end() :].strip()), f"{agent}: body empty")

    for agent, skill in SKILLS.items():
        skill_md = ROOT / "skills" / skill / "SKILL.md"
        v.check(skill_md.is_file(), f"{skill}: missing SKILL.md for {agent}")
        if skill_md.is_file():
            text = skill_md.read_text(encoding="utf-8")
            match = FRONTMATTER_RE.match(text)
            v.check(bool(match), f"{skill}: frontmatter")
            if match:
                frontmatter = yaml.safe_load(match.group(1))
                v.check(frontmatter.get("name") == skill, f"{skill}: frontmatter name")
        v.check(skill in declared_skills, f"{skill}: not declared")

    for path in ROOT.rglob("*"):
        v.check(not path.is_symlink(), f"symlink forbidden: {path.relative_to(ROOT)}")
        if path.is_file() and path.suffix == ".md":
            text = path.read_text(encoding="utf-8")
            for target in LINK_RE.findall(text):
                _check_local_path(v, path, target, label=str(path.relative_to(ROOT)))
            for target in LOCAL_CODE_PATH_RE.findall(text):
                clean = target.rstrip(".,;)）】")
                v.check(
                    (ROOT / clean).exists(), f"{path.relative_to(ROOT)}: missing code path {clean}"
                )

    schema_path = ROOT / "references" / "issue-schema.json"
    try:
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        v.check(schema.get("$defs", {}).get("issue") is not None, "issue schema definition")
        try:
            import jsonschema

            jsonschema.Draft202012Validator.check_schema(schema)
        except ImportError:
            v.errors.append("jsonschema is required to check the issue schema and fixture")
    except (OSError, json.JSONDecodeError) as exc:
        v.errors.append(f"invalid issue schema: {exc}")
        schema = None

    handoff_path = ROOT / "tests" / "fixtures" / "complete-handoff.json"
    try:
        handoff = json.loads(handoff_path.read_text(encoding="utf-8"))
        if schema is not None:
            import jsonschema

            jsonschema.validate(handoff, schema)
        for index, issue in enumerate(handoff.get("issues") or []):
            _check_issue(v, issue, f"complete-handoff.issues[{index}]")
        v.check(handoff.get("status") == "completed", "complete fixture status")
        v.check(not handoff.get("missing_materials"), "complete fixture missing_materials")
    except Exception as exc:
        v.errors.append(f"complete handoff invalid: {exc}")

    template_path = ROOT / "references" / "handoff-template.yaml"
    try:
        template = _load_yaml(template_path)
        if schema is not None:
            import jsonschema

            jsonschema.validate(template, schema)
        for index, issue in enumerate(template.get("issues") or []):
            if isinstance(issue, dict):
                _check_issue(v, issue, f"handoff-template.issues[{index}]")
    except Exception as exc:
        v.errors.append(f"handoff template invalid: {exc}")

    cases_path = ROOT / "tests" / "cases.yaml"
    try:
        cases_doc = _load_yaml(cases_path) or {}
        cases = cases_doc.get("cases") or []
        by_id = {case.get("id"): case for case in cases if isinstance(case, dict)}
        expected_ids = {
            "complete-review-with-recheck",
            "insufficient-materials-blocked",
            "member-failure-blocked",
        }
        v.check(set(by_id) == expected_ids, "exactly three synthetic cases")
        for case_id in expected_ids:
            case = by_id.get(case_id) or {}
            for rel in case.get("required_assets") or []:
                v.check((ROOT / rel).exists(), f"{case_id}: missing asset {rel}")
        v.check(
            by_id.get("insufficient-materials-blocked", {}).get("expected", {}).get("run_status")
            == "blocked",
            "insufficient case blocked",
        )
        failure = by_id.get("member-failure-blocked", {}).get("expected", {})
        v.check(failure.get("run_status") == "blocked", "member failure case blocked")
        v.check(failure.get("failed_member") in MEMBERS, "failure member belongs to team")
        v.check(failure.get("retry_count") == 1, "failure retry count")
    except Exception as exc:
        v.errors.append(f"cases.yaml invalid: {exc}")

    for rel, marker in (
        ("tests/fixtures/complete-review-report.md", "closed_after_recheck"),
        ("tests/fixtures/insufficient-materials-report.md", "blocked"),
        ("tests/fixtures/member-failure-report.md", "blocked"),
    ):
        path = ROOT / rel
        v.check(path.is_file(), f"missing {rel}")
        if path.is_file():
            text = path.read_text(encoding="utf-8")
            v.check(
                "不是真实" in text or "不表示真实" in text or "非真实" in text,
                f"{rel}: synthetic-only disclosure",
            )
            v.check(marker in text, f"{rel}: expected marker {marker}")
            v.check(
                "不直接修改正式病历" in text or "不直接修改" in text,
                f"{rel}: record modification boundary",
            )

    return v.errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    errors = validate()
    if args.json:
        print(json.dumps({"valid": not errors, "errors": errors}, ensure_ascii=False, indent=2))
    elif errors:
        for error in errors:
            print(error, file=sys.stderr)
        print(f"package invalid: {len(errors)} error(s)", file=sys.stderr)
    else:
        print(
            "package valid: four seats, manifests, avatars, local assets, "
            "issue/recheck schema and synthetic blocked cases OK; "
            "no agents executed"
        )
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
