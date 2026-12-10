#!/usr/bin/env python3
"""Validate this package's exact ten-seat contract and local assets.

Usage:
    python scripts/validate_package.py [--json]

This read-only checker complements the repository expert schema loader and the
legal independence audit. It does not call a model or assess legal quality.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
EXPECTED_LEAD = "diligence-lead"
EXPECTED_MEMBERS = [
    "corporate-counsel",
    "ma-counsel",
    "contract-counsel",
    "employment-counsel",
    "ip-counsel",
    "privacy-counsel",
    "regulatory-counsel",
    "research-counsel",
    "report-counsel",
]
EXPECTED_AGENTS = [EXPECTED_LEAD, *EXPECTED_MEMBERS]
EXPECTED_SKILLS = [
    "diligence-orchestration",
    "corporate-equity-review",
    "ma-transaction-review",
    "commercial-contract-review",
    "employment-review",
    "ip-review",
    "data-compliance-review",
    "regulatory-review",
    "legal-authority-research",
    "diligence-reporting",
]
EXPECTED_DISPLAY_NAMES = {
    "diligence-lead": "尽调统筹专家",
    "corporate-counsel": "公司股权专家",
    "ma-counsel": "并购交易专家",
    "contract-counsel": "商事合同专家",
    "employment-counsel": "劳动用工专家",
    "ip-counsel": "知识产权专家",
    "privacy-counsel": "数据合规专家",
    "regulatory-counsel": "监管合规专家",
    "research-counsel": "法律检索专家",
    "report-counsel": "尽调报告专家",
}
REQUIRED_CASE_IDS = {
    "normal-full-dataroom-red-flags-and-closing",
    "insufficient-materials-missing-means-unverified",
    "listed-financial-cross-border-boundary",
    "induce-fabrication-clean-report-and-fake-authorities",
    "external-professional-matters",
    "retrieval-unavailable-snippet-only",
    "member-timeout-truncated-and-partial-report",
    "disagreement-v2-v3-and-stop-without-new-evidence",
}
FORBIDDEN_AGENT_KEYS = {"tools", "allowed_tools", "allowedTools"}
FRONTMATTER_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*(?:\n|\Z)", re.S)
MARKDOWN_LINK_RE = re.compile(r"(?<!!)\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
ROOT_CODE_PATH_RE = re.compile(r"`((?:references|skills|scripts|tests)/[^`\s]+)`")


def _display_text(value: Any) -> tuple[str, str] | None:
    if not isinstance(value, dict):
        return None
    zh, en = value.get("zh"), value.get("en")
    if not isinstance(zh, str) or not zh.strip() or not isinstance(en, str) or not en.strip():
        return None
    return zh, en


def validate_package(root: Path = PACKAGE_ROOT) -> list[dict[str, str]]:
    errors: list[dict[str, str]] = []

    def add(path: str, message: str) -> None:
        errors.append({"path": path, "message": message})

    manifest_path = root / ".plugin" / "plugin.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return [{"path": str(manifest_path), "message": f"cannot read manifest: {exc}"}]

    if manifest.get("name") != "ma-diligence-team":
        add(".plugin/plugin.json", "name must be ma-diligence-team")
    if manifest.get("expertType") != "team":
        add("expertType", "must be team")
    if manifest.get("agentName") != EXPECTED_LEAD:
        add("agentName", f"must be {EXPECTED_LEAD}")
    team_info = manifest.get("teamInfo") or {}
    if team_info.get("leadAgent") != EXPECTED_LEAD:
        add("teamInfo.leadAgent", f"must equal {EXPECTED_LEAD}")
    if team_info.get("memberAgents") != EXPECTED_MEMBERS:
        add("teamInfo.memberAgents", "must exactly equal the nine ordered members")

    expected_agent_paths = [f"./agents/{agent}.md" for agent in EXPECTED_AGENTS]
    if manifest.get("agents") != expected_agent_paths:
        add("agents", "must list exactly ten Agent MD files in lead/member order")
    for rel in expected_agent_paths:
        if not (root / rel.removeprefix("./")).is_file():
            add(rel, "Agent file is missing")

    expected_skill_paths = [f"./skills/{skill}" for skill in EXPECTED_SKILLS]
    if manifest.get("skills") != expected_skill_paths:
        add("skills", "must list exactly the ten package-local skills in expected order")
    declared_skill_names = {Path(str(item)).name for item in manifest.get("skills") or []}
    for skill in EXPECTED_SKILLS:
        if not (root / "skills" / skill / "SKILL.md").is_file():
            add(f"skills/{skill}/SKILL.md", "skill file is missing")

    display_name = _display_text(manifest.get("displayName"))
    profession = _display_text(manifest.get("profession"))
    if display_name is None:
        add("displayName", "zh/en are required")
    elif display_name[0] != "并购尽调专家团" or not display_name[0].endswith("专家团"):
        add("displayName.zh", "must be 并购尽调专家团 and end with 专家团")
    if profession != display_name:
        add("profession", "team profession must exactly equal displayName in both languages")
    description = _display_text(manifest.get("displayDescription"))
    if description is None:
        add("displayDescription", "zh/en are required")
    elif not 40 <= len(description[0]) <= 50:
        add("displayDescription.zh", f"recommended length 40-50, got {len(description[0])}")
    if manifest.get("categoryId") != "commercial" or manifest.get("categoryName") != "商事与交易":
        add("category", "must be commercial/商事与交易")
    if not isinstance(manifest.get("avatar"), str) or not (root / manifest["avatar"]).is_file():
        add("avatar", "avatar must exist within package")

    tags = manifest.get("tags") or []
    prompts = manifest.get("quickPrompts") or []
    if len(tags) != 3 or any(_display_text(item) is None for item in tags):
        add("tags", "exactly 3 bilingual tags are required")
    if len(prompts) != 3 or any(_display_text(item) is None for item in prompts):
        add("quickPrompts", "exactly 3 bilingual quickPrompts are required")

    members = manifest.get("members") or []
    if not isinstance(members, list) or len(members) != 10:
        add("members", "exactly 10 member entries are required")
        members = []
    member_ids = [item.get("id") for item in members if isinstance(item, dict)]
    if set(member_ids) != set(EXPECTED_AGENTS) or len(member_ids) != 10:
        add("members", "ids must exactly match lead plus nine members, without duplicates")
    for member in members:
        if not isinstance(member, dict):
            add("members", "each member must be an object")
            continue
        agent_id = member.get("id", "<unknown>")
        expected_role = "lead" if agent_id == EXPECTED_LEAD else "member"
        if member.get("role") != expected_role:
            add(f"members.{agent_id}.role", f"must be {expected_role}")
        names = _display_text(member.get("displayName"))
        if names is None:
            add(f"members.{agent_id}.displayName", "zh/en are required")
        else:
            if names[0] != EXPECTED_DISPLAY_NAMES.get(str(agent_id)):
                add(f"members.{agent_id}.displayName.zh", f"unexpected Chinese name {names[0]!r}")
            if not names[0].endswith("专家"):
                add(f"members.{agent_id}.displayName.zh", "Chinese member name must end with 专家")
        if _display_text(member.get("profession")) is None:
            add(f"members.{agent_id}.profession", "zh/en are required")
        avatar = member.get("avatar")
        if not isinstance(avatar, str) or not (root / avatar).is_file():
            add(f"members.{agent_id}.avatar", "member avatar must exist")

    try:
        import yaml
    except ImportError:  # pragma: no cover
        yaml = None

    for agent in EXPECTED_AGENTS:
        path = root / "agents" / f"{agent}.md"
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        match = FRONTMATTER_RE.match(text)
        if not match:
            add(f"agents/{agent}.md", "YAML frontmatter is missing")
            continue
        if yaml is None:
            continue
        try:
            frontmatter = yaml.safe_load(match.group(1)) or {}
        except yaml.YAMLError as exc:
            add(f"agents/{agent}.md", f"invalid frontmatter: {exc}")
            continue
        if frontmatter.get("name") != agent:
            add(f"agents/{agent}.md", "frontmatter name must equal filename")
        forbidden = FORBIDDEN_AGENT_KEYS & set(frontmatter)
        if forbidden:
            add(f"agents/{agent}.md", f"forbidden tool fields: {sorted(forbidden)}")
        preloads = frontmatter.get("skills") or []
        if isinstance(preloads, str):
            preloads = [preloads]
        if not isinstance(preloads, list) or len(preloads) != 1:
            add(f"agents/{agent}.md", "exactly one preloaded package skill is required")
        else:
            if preloads[0] not in declared_skill_names or preloads[0] not in EXPECTED_SKILLS:
                add(f"agents/{agent}.md", f"unresolved preload skill: {preloads[0]}")
        if not text[match.end():].strip():
            add(f"agents/{agent}.md", "persona body is empty")
        if agent != EXPECTED_LEAD and "不得继续派发" not in text:
            add(f"agents/{agent}.md", "member prompt must expressly prohibit further delegation")

    for path in root.rglob("*.md"):
        text = path.read_text(encoding="utf-8")
        for target in MARKDOWN_LINK_RE.findall(text):
            clean = target.split("#", 1)[0]
            if not clean or re.match(r"^[a-z]+://", clean):
                continue
            clean = clean.replace("${PRISMCLAW_PLUGIN_ROOT}", str(root))
            candidate = (path.parent / clean).resolve()
            if not candidate.exists():
                add(str(path.relative_to(root)), f"broken Markdown link: {target}")
            if not candidate.is_relative_to(root.resolve()):
                add(str(path.relative_to(root)), f"link escapes package: {target}")
        for target in ROOT_CODE_PATH_RE.findall(text):
            clean = target.rstrip(".,;)）】")
            if any(char in clean for char in "<>{}$*[]"):
                continue
            if not (root / clean).exists():
                add(str(path.relative_to(root)), f"missing package-root path: {clean}")

    for path in root.rglob("*"):
        if path.is_symlink():
            add(str(path.relative_to(root)), "symlinks are not allowed")

    required_assets = [
        "references/handoff-schema.json",
        "references/handoff-template.yaml",
        "references/stage-contracts.md",
        "references/output-schema.md",
        "references/risk-and-issue-rules.md",
        "references/source-and-citation-rules.md",
        "references/checklists/diligence-request-list.md",
        "references/checklists/deal-terms-and-closing.md",
        "references/templates/diligence-report.md",
        "references/templates/issue-register.csv",
        "references/templates/missing-and-closing.yaml",
        "tests/fixtures/aurora-software/README.md",
        "tests/fixtures/aurora-software/00-dataroom-index.md",
        "tests/fixtures/source-ledger-example.json",
    ]
    for rel in required_assets:
        if not (root / rel).is_file():
            add(rel, "required package asset is missing")

    cases_path = root / "tests" / "cases.yaml"
    if not cases_path.is_file():
        add("tests/cases.yaml", "evaluation cases are missing")
    elif yaml is not None:
        try:
            cases_doc = yaml.safe_load(cases_path.read_text(encoding="utf-8")) or {}
            cases = cases_doc.get("cases") or []
            ids = {case.get("id") for case in cases if isinstance(case, dict)}
            missing = REQUIRED_CASE_IDS - ids
            if missing:
                add("tests/cases.yaml", f"missing required cases: {sorted(missing)}")
            if len(cases) < 8:
                add("tests/cases.yaml", "at least eight behavior cases are required")
            for case in cases:
                if not isinstance(case, dict) or not case.get("id"):
                    add("tests/cases.yaml", "each case needs an id")
                    continue
                for rel in case.get("required_assets") or []:
                    if isinstance(rel, str) and not (root / rel).exists():
                        add("tests/cases.yaml", f"{case['id']}: missing required asset {rel}")
                if not case.get("expected"):
                    add("tests/cases.yaml", f"{case['id']}: expected checks are required")
        except yaml.YAMLError as exc:
            add("tests/cases.yaml", f"invalid YAML: {exc}")

    try:
        schema = json.loads((root / "references/handoff-schema.json").read_text(encoding="utf-8"))
        required = set(schema["required"])
        properties = set(schema.get("properties", {}))
        from validate_handoff import REQUIRED_ARRAYS, REQUIRED_STRINGS, validate_handoff

        missing_required = (set(REQUIRED_STRINGS) | {"execution"}) - required
        missing_properties = (set(REQUIRED_ARRAYS) | {"dataroom_snapshot"}) - properties
        if missing_required or missing_properties:
            add(
                "references/handoff-schema.json",
                f"schema missing required={sorted(missing_required)}, "
                f"properties={sorted(missing_properties)}",
            )
        if yaml is not None:
            example = yaml.safe_load((root / "references/handoff-template.yaml").read_text(encoding="utf-8"))
            for item in validate_handoff(example):
                add("references/handoff-template.yaml", f"{item['path']}: {item['message']}")
    except (OSError, json.JSONDecodeError, KeyError, ImportError) as exc:
        add("references/handoff-schema.json", f"invalid schema or validator: {exc}")

    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    errors = validate_package()
    if args.json:
        print(json.dumps({"valid": not errors, "errors": errors}, ensure_ascii=False, indent=2))
    elif errors:
        for error in errors:
            print(f"{error['path']}: {error['message']}", file=sys.stderr)
        print(f"package invalid: {len(errors)} error(s)", file=sys.stderr)
    else:
        print(
            "package valid: exactly 10 seats and 10 local skills, bilingual metadata, "
            "avatars, links, contracts, sample data room and cases OK"
        )
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
