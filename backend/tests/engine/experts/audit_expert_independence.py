#!/usr/bin/env python3
"""Audit expert packages for physical and prompt-level independence.

The audit is intentionally standalone so it can run in CI without importing the
backend runtime. It does not modify packages. Exit code is 1 when at least one
error-level finding remains; warnings never fail the build.
"""

from __future__ import annotations

import argparse
import json
import json as _json
import re
import sys
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[4]
DEFAULT_EXPERTS_ROOT = REPO_ROOT / "backend" / ".prismclaw" / "experts"
DEFAULT_BASELINES = {
    "legal": REPO_ROOT
    / ".trae"
    / "research"
    / "legal-expert-independence"
    / "baseline-2026-12-08.json",
    "medical": REPO_ROOT
    / ".trae"
    / "research"
    / "medical-expert-refactor"
    / "baseline-2026-12-08.json",
}
DEFAULT_ALLOWLIST = Path(__file__).resolve().with_name("legal_expert_independence_allowlist.json")

# 包名清单从 approved_packages.json 推导（单一事实源），不再硬编码。

_APPROVED_PATH = Path(__file__).resolve().parents[3] / "approved_packages.json"
_APPROVED = _json.loads(_APPROVED_PATH.read_text(encoding="utf-8"))
LEGAL_EXPERT_IDS = set(_APPROVED.get("law_agents", [])) | set(_APPROVED.get("law_teams", []))
LEGAL_CATEGORY_IDS = {
    "commercial",
    "compliance",
    "employment",
    "litigation",
    "legal-service",
    "civil-family",
}
MEDICAL_EXPERT_IDS = set(_APPROVED.get("medical_agents", [])) | set(
    _APPROVED.get("medical_teams", [])
)
MEDICAL_CATEGORY_IDS = {
    "clinical",
    "wellness",
    "research",
    "medical-ops",
    "med-compliance",
    "med-contracts",
    "med-language",
    "medical-informatics",
    "medical-quality",
}
DOMAIN_IDS = {"legal": LEGAL_EXPERT_IDS, "medical": MEDICAL_EXPERT_IDS}
DOMAIN_CATEGORIES = {"legal": LEGAL_CATEGORY_IDS, "medical": MEDICAL_CATEGORY_IDS}
TEXT_SUFFIXES = {
    ".md",
    ".json",
    ".yaml",
    ".yml",
    ".py",
    ".sh",
    ".txt",
    ".ts",
    ".tsx",
    ".mts",
    ".cts",
    ".mjs",
    ".cjs",
    ".js",
    ".jsx",
    ".html",
    ".htm",
    ".css",
    ".swift",
    ".sql",
    ".toml",
    ".xml",
}
SKILL_PATH_RE = re.compile(r"`(skills/[a-z0-9-]+/[A-Za-z0-9_./-]+)(?:\s+[^`]*)?`")
PLUGIN_ROOT_SCRIPT_RE = re.compile(
    r"\$\{PRISMCLAW_PLUGIN_ROOT\}/"
    r"(skills/[a-z0-9-]+/scripts/[A-Za-z0-9_.-]+\.(?:py|sh|js|ts|mjs|cjs))"
)
FRONTMATTER_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*(?:\n|\Z)", re.S)

# These phrases describe handoff rather than merely naming a boundary.  The
# baseline report lets maintainers classify each occurrence; new occurrences
# fail by default unless an allowlist entry explicitly covers their reason.
GENERIC_HANDOFF_PATTERNS = (
    re.compile(r"跨\s*plugin\s*交接", re.I),
    re.compile(r"跨插件交接"),
    re.compile(r"跨包交接"),
    re.compile(r"交由对应独立专家"),
    re.compile(r"交给对应独立专家"),
    re.compile(r"由对应独立专家出具"),
    re.compile(r"直接交由\s*`?[a-z0-9-]+-law`?"),
    re.compile(r"跨域问题由专家团主理人编排"),
)
MANUAL_REVIEW_PATTERNS = (
    re.compile(r"本包不含"),
    re.compile(r"不要在此直接执行"),
)
NEGATED_DEPENDENCY_RE = re.compile(
    r"(?:不得|不能|不可|不会|不应|禁止|严禁|无需|无须|不必|不是)"
    r"[^，,。；;]{0,32}?"
    r"(?:读取|调用|引用|转交|派发|依赖|跨包|自动跳转|已转交)|"
    r"(?:不|未)(?:读取|调用|引用|转交|派发|依赖|跨包)|"
    r"不引用独立\s*`?[a-z0-9-]+`?"
)
PRODUCT_CONTEXT_RE = re.compile(
    r"产品层|前端路由|历史会话|ID 迁移|更名说明|迁移对照|"
    r"不是本包的调用指令|用户主动选择|"
    r"运行时只读本 (?:包|目录)|不跨包引用|"
    r"独立专家包，与其他专家平级"
)
EXECUTION_CONTEXT_RE = re.compile(
    r"调用|读取|写入|执行|运行|启动|加入|追加|导入|import|sys\.path|"
    r"派发|转交|移交|等待|交给|交由|发送给|作为下一阶段|"
    r"继续执行|继续处理|自动跳转|自动路由|跨\s*plugin\s*交接|跨插件交接|跨包交接",
    re.I,
)
NEGATED_EXECUTION_RE = re.compile(
    r"(?:不得|不能|不可|不会|不应|禁止|严禁|无需|无须|不必|不是|而非|不要|不)"
    r"(?:\s*(?:再|也|还|将|会|要|需|应|得|允许|可以|直接|自动|继续|跨包|"
    r"向|对|把|将|或|和|以及|、|"
    r"调用|读取|写入|执行|运行|启动|加入|追加|导入|import|sys\.path|"
    r"派发|转交|移交|等待|交给|交由|发送给))*"
    r"\s*$",
    re.I,
)
CONTRAST_RE = re.compile(r"(?:但|但是|然而|不过| instead | rather than )", re.I)


@dataclass
class Finding:
    package: str
    code: str
    severity: str
    path: str
    line: int | None
    message: str
    evidence: str = ""
    exempted: bool = False
    exemption_reason: str = ""


@dataclass
class PackageReport:
    package: str
    root: str
    expert_type: str | None = None
    findings: list[Finding] = field(default_factory=list)

    @property
    def errors(self) -> list[Finding]:
        return [item for item in self.findings if item.severity == "error"]


def _rel(root: Path, path: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return str(path)


def _add(
    report: PackageReport,
    code: str,
    severity: str,
    root: Path,
    path: Path,
    message: str,
    *,
    line: int | None = None,
    evidence: str = "",
) -> None:
    report.findings.append(
        Finding(
            package=report.package,
            code=code,
            severity=severity,
            path=_rel(root, path),
            line=line,
            message=message,
            evidence=evidence[:300],
        )
    )


def _package_domain(package_dir: Path, manifest: dict[str, Any] | None) -> str | None:
    if package_dir.name in MEDICAL_EXPERT_IDS:
        return "medical"
    if package_dir.name in LEGAL_EXPERT_IDS:
        return "legal"
    if not manifest:
        return None
    category_id = manifest.get("categoryId")
    category_name = manifest.get("categoryName")
    if category_id in MEDICAL_CATEGORY_IDS:
        return "medical"
    if category_id in LEGAL_CATEGORY_IDS or (
        isinstance(category_name, str)
        and (
            category_name.startswith("法律")
            or category_name in {"商事与交易", "劳动用工", "诉讼仲裁"}
        )
    ):
        return "legal"
    return None


def _safe_declared_path(
    report: PackageReport,
    root: Path,
    rel: str,
    *,
    field_name: str,
) -> None:
    candidate = (root / rel).resolve()
    if not candidate.is_relative_to(root.resolve()):
        _add(
            report,
            "path-escape",
            "error",
            root,
            root / rel,
            f"{field_name} resolves outside package: {rel}",
        )
    elif not candidate.exists():
        _add(
            report,
            "missing-declared-path",
            "error",
            root,
            root / rel,
            f"{field_name} does not exist: {rel}",
        )


def _read_frontmatter(path: Path) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return {}
    match = FRONTMATTER_RE.match(text)
    if not match:
        return {}
    try:
        data = yaml.safe_load(match.group(1))
    except yaml.YAMLError:
        return {}
    return data if isinstance(data, dict) else {}


def _skill_names(manifest: dict[str, Any]) -> set[str]:
    names: set[str] = set()
    for rel in manifest.get("skills") or []:
        if isinstance(rel, str):
            names.add(Path(rel.rstrip("/")).name)
    return names


def _audit_manifest_and_paths(
    package_dir: Path,
    manifest_path: Path,
    manifest: dict[str, Any],
    report: PackageReport,
) -> None:
    root = package_dir
    report.expert_type = manifest.get("expertType")
    for field_name in ("avatar",):
        value = manifest.get(field_name)
        if isinstance(value, str) and value:
            _safe_declared_path(report, root, value, field_name=field_name)
    for field_name in ("agents", "skills"):
        for rel in manifest.get(field_name) or []:
            if isinstance(rel, str):
                _safe_declared_path(report, root, rel, field_name=field_name)

    for path in root.rglob("*"):
        if path.is_symlink():
            _add(
                report,
                "symlink",
                "error",
                root,
                path,
                "package contains a symbolic link",
            )

    declared_skills = _skill_names(manifest)
    skills_root = root / "skills"
    if skills_root.is_dir():
        for skill_dir in sorted(path for path in skills_root.iterdir() if path.is_dir()):
            if not (skill_dir / "SKILL.md").is_file() or skill_dir.name in declared_skills:
                continue
            _add(
                report,
                "undeclared-skill",
                "error",
                root,
                skill_dir / "SKILL.md",
                f"skill {skill_dir.name!r} exists on disk but is not declared in manifest.skills",
            )

    declared_agents = {
        Path(rel).stem
        for rel in manifest.get("agents") or []
        if isinstance(rel, str) and rel.endswith(".md")
    }
    agents_root = root / "agents"
    if agents_root.is_dir():
        for agent_path in sorted(agents_root.glob("*.md")):
            if agent_path.stem in declared_agents:
                continue
            _add(
                report,
                "undeclared-agent",
                "error",
                root,
                agent_path,
                f"agent {agent_path.stem!r} exists on disk but is not declared in manifest.agents",
            )

    for rel in manifest.get("agents") or []:
        if not isinstance(rel, str):
            continue
        agent_path = root / rel
        if not agent_path.is_file():
            continue
        frontmatter = _read_frontmatter(agent_path)
        declared = frontmatter.get("skills") or frontmatter.get("preload_skills") or []
        if isinstance(declared, str):
            declared = [declared]
        if not isinstance(declared, list):
            _add(
                report,
                "invalid-preload",
                "error",
                root,
                agent_path,
                "Agent skills/preload_skills must be a string or list",
            )
            continue
        for name in declared:
            if not isinstance(name, str):
                continue
            if name not in declared_skills:
                _add(
                    report,
                    "unresolved-preload",
                    "error",
                    root,
                    agent_path,
                    f"preload skill {name!r} is not declared in this package",
                )

    if manifest.get("expertType") == "team":
        team_info = manifest.get("teamInfo") or {}
        lead = team_info.get("leadAgent")
        members = team_info.get("memberAgents") or []
        expected = {lead, *members}
        displayed = {
            item.get("id") for item in manifest.get("members") or [] if isinstance(item, dict)
        }
        agent_ids = {
            Path(rel).stem
            for rel in manifest.get("agents") or []
            if isinstance(rel, str) and rel.endswith(".md")
        }
        if expected != displayed or expected != agent_ids:
            _add(
                report,
                "team-member-mismatch",
                "error",
                root,
                manifest_path,
                "teamInfo/agents/members mismatch: "
                f"teamInfo={sorted(map(str, expected))}, "
                f"agents={sorted(agent_ids)}, members={sorted(map(str, displayed))}",
            )
        if len(members) != len(set(members)) or len(manifest.get("agents") or []) != len(agent_ids):
            _add(
                report,
                "duplicate-team-member",
                "error",
                root,
                manifest_path,
                "team memberAgents or agents contains duplicate identities",
            )
        for agent_id in expected:
            if isinstance(agent_id, str):
                agent_path = root / "agents" / f"{agent_id}.md"
                if not agent_path.is_file():
                    _add(
                        report,
                        "missing-team-agent",
                        "error",
                        root,
                        agent_path,
                        f"team agent file missing: {agent_id}",
                    )
        lead_agent = team_info.get("leadAgent")
        lead_path = root / "agents" / f"{lead_agent}.md"
        if isinstance(lead_agent, str) and lead_path.is_file():
            lead_text = lead_path.read_text(encoding="utf-8")
            routed_ids = {
                token
                for token in re.findall(r"`([a-z][a-z0-9-]*)`", lead_text)
                if token.endswith("-counsel") or token in expected
            }
            for agent_id in sorted(routed_ids - expected):
                _add(
                    report,
                    "external-team-route",
                    "error",
                    root,
                    lead_path,
                    f"lead routes to agent outside this team: {agent_id}",
                )


def _context_allows(line: str, position: int, *, domain: str) -> bool:
    """Allow a negated operation on this clause, not a whole-line disclaimer.

    Commas separate distinct instructions: “不 import，但执行外部脚本” has a
    negation in the first clause and a positive execution in the second.
    Later prohibitions still cannot excuse an earlier positive handoff.
    """
    prefix = line[:position]
    clause_start = max(
        (match.end() for match in re.finditer(r"[。；;！？!?\n，,]", prefix)),
        default=0,
    )
    clause = line[clause_start:]
    clause_end = re.search(r"[。；;！？!?\n，,]", clause)
    if clause_end is not None:
        clause = clause[: clause_end.start()]
    local_position = position - clause_start
    contrasts = [match for match in CONTRAST_RE.finditer(clause) if match.end() <= local_position]
    if contrasts:
        contrast_end = contrasts[-1].end()
        clause = clause[contrast_end:]
        local_position -= contrast_end

    # Python test assertions are executable statements, not package handoffs.
    if (
        re.search(r"\bassertNotIn\s*\(", clause[:local_position])
        or re.search(r"\bassert\b.*$", prefix)
        and re.search(r"\bnot\s+in\b", line[position:])
    ):
        return True

    operations = list(EXECUTION_CONTEXT_RE.finditer(clause))
    before = [match for match in operations if match.end() <= local_position]
    after = [match for match in operations if match.start() >= local_position]
    if before:
        operation = before[-1]
        return bool(NEGATED_EXECUTION_RE.search(clause[: operation.start()]))
    if after:
        # “不得向 beta-law 派发” puts the target between negation and verb;
        # “beta-law 不是本包的调用指令” negates the following verb phrase.
        return bool(
            NEGATED_EXECUTION_RE.search(clause[:local_position])
            or re.match(r"\s*(?:不是|并非|不属于)", clause[local_position:])
        )
    if NEGATED_DEPENDENCY_RE.search(clause[:local_position]):
        return True
    if domain == "legal" and PRODUCT_CONTEXT_RE.search(clause):
        # “用户主动选择/前端路由” only describes an allowed product boundary.
        return True
    return False


def _audit_text(
    package_dir: Path,
    report: PackageReport,
    other_ids: Iterable[str],
    *,
    domain: str,
) -> None:
    root = package_dir
    other_ids = sorted(other_ids)
    known_owners = set(other_ids) | {report.package}
    for path in root.rglob("*"):
        if not path.is_file() or path.suffix.lower() not in TEXT_SUFFIXES:
            continue
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            continue
        for line_no, line in enumerate(lines, 1):
            # Template provenance records where an asset came from; it is not a
            # runtime include.  Keep it out of execution-handoff findings.
            is_provenance = bool(
                re.match(
                    r"\s*(?:source_path|source_docx|source_docx_sha256|source_url)\s*:",
                    line,
                )
            )
            for other in other_ids:
                if is_provenance:
                    continue
                pattern = re.compile(r"(?<![a-z0-9-])" + re.escape(other) + r"(?![a-z0-9-])")
                for match in pattern.finditer(line):
                    if not _context_allows(line, match.start(), domain=domain):
                        _add(
                            report,
                            "external-expert-id",
                            "error",
                            root,
                            path,
                            f"mentions another domain package {other!r}; remove runtime "
                            "dependence or classify an allowed product/provenance context",
                            line=line_no,
                            evidence=line.strip(),
                        )
            # 裸专家 id（无冒号的 xxx-med / xxx-law）也要识别：单包审计时 other_ids
            # 只含磁盘上存在的包，无法覆盖已退役/尚未安装的外部专家 id。
            # 用域后缀启发式补足，负向断言排除 qualified skill 的 owner
            # 部分（交给下一条规则）。
            if not is_provenance:
                domain_suffix = "-med" if domain == "medical" else "-law"
                bare_pattern = (
                    r"(?<![a-z0-9-])([a-z][a-z0-9-]*"
                    + re.escape(domain_suffix)
                    + r")(?![a-z0-9:-])"
                )
                bare_re = re.compile(bare_pattern)
                for match in bare_re.finditer(line):
                    other = match.group(1)
                    if other == report.package:
                        continue
                    if not _context_allows(line, match.start(), domain=domain):
                        _add(
                            report,
                            "external-expert-id",
                            "error",
                            root,
                            path,
                            f"mentions external expert id {other!r}; remove runtime "
                            "dependence or classify an allowed product/provenance context",
                            line=line_no,
                            evidence=line.strip(),
                        )
            if not is_provenance:
                for match in re.finditer(
                    r"(?<![a-z0-9-])([a-z][a-z0-9-]+):([a-z0-9][a-z0-9_-]+)",
                    line,
                ):
                    owner = match.group(1)
                    looks_like_expert = (
                        owner in known_owners
                        or (domain == "medical" and owner.endswith("-med"))
                        or (domain == "legal" and owner.endswith("-law"))
                    )
                    if not looks_like_expert or owner == report.package:
                        continue
                    if _context_allows(line, match.start(), domain=domain):
                        continue
                    _add(
                        report,
                        "external-qualified-skill",
                        "error",
                        root,
                        path,
                        f"external qualified skill owner {owner!r}; "
                        "packages cannot consume another owner's skills",
                        line=line_no,
                        evidence=line.strip(),
                    )
            for pattern in GENERIC_HANDOFF_PATTERNS:
                match = pattern.search(line)
                if match and not _context_allows(line, match.start(), domain=domain):
                    _add(
                        report,
                        "external-handoff-text",
                        "error",
                        root,
                        path,
                        f"possible external handoff matching {pattern.pattern!r}",
                        line=line_no,
                        evidence=line.strip(),
                    )
            for pattern in MANUAL_REVIEW_PATTERNS:
                if pattern.search(line):
                    _add(
                        report,
                        "manual-capability-gap",
                        "warning",
                        root,
                        path,
                        "review whether this contradicts a promised in-package deliverable",
                        line=line_no,
                        evidence=line.strip(),
                    )
            for match in re.finditer(
                r"(?<![\w.-])(?:\.\./)+(?:[\w.-]+/)*[\w.-]+",
                line,
            ):
                candidate = match.group(0).rstrip(".,;)）】`")
                if candidate.startswith("../") and not any(
                    token in candidate for token in ("<", ">", "{", "}", "$", "*")
                ):
                    target = (path.parent / candidate).resolve()
                    if not target.is_relative_to(root.resolve()) and not _context_allows(
                        line, match.start(), domain=domain
                    ):
                        _add(
                            report,
                            "path-escape",
                            "error",
                            root,
                            path,
                            f"text reference leaves package: {candidate}",
                            line=line_no,
                            evidence=line.strip(),
                        )
            for match in re.finditer(
                r"(?<![\w.-])/(?:Users|home|opt|srv|var)/[\w./-]*\.prismclaw/experts/[\w.-]+",
                line,
            ):
                if _context_allows(line, match.start(), domain=domain):
                    continue
                _add(
                    report,
                    "absolute-expert-path",
                    "error",
                    root,
                    path,
                    f"absolute expert directory is not portable: {match.group(0)}",
                    line=line_no,
                    evidence=line.strip(),
                )
            for match in PLUGIN_ROOT_SCRIPT_RE.finditer(line):
                if _context_allows(line, match.start(), domain=domain):
                    continue
                rel = match.group(1)
                target = (root / rel).resolve()
                if not target.is_relative_to(root.resolve()):
                    _add(
                        report,
                        "path-escape",
                        "error",
                        root,
                        path,
                        f"plugin-root script reference leaves package: {rel}",
                        line=line_no,
                        evidence=line.strip(),
                    )
                elif not target.is_file():
                    _add(
                        report,
                        "missing-skill-reference",
                        "error",
                        root,
                        path,
                        f"referenced package script does not exist: {rel}",
                        line=line_no,
                        evidence=line.strip(),
                    )
            for match in SKILL_PATH_RE.finditer(line):
                # Command references often include arguments inside the same
                # backtick span, e.g. `skills/.../review.md --send`.
                rel = match.group(1).strip().split()[0].split("#", 1)[0]
                rel = rel.rstrip(".,;)）】`")
                if any(token in rel for token in ("<", ">", "{", "}", "$", "*", "[", "]")):
                    continue
                target = root / rel
                if not target.exists():
                    _add(
                        report,
                        "missing-skill-reference",
                        "error",
                        root,
                        path,
                        f"referenced package path does not exist: {rel}",
                        line=line_no,
                        evidence=line.strip(),
                    )


def _apply_allowlist(
    reports: list[PackageReport], allowlist_path: Path | None, *, domain: str
) -> None:
    if allowlist_path is None or not allowlist_path.is_file():
        return
    data = json.loads(allowlist_path.read_text(encoding="utf-8"))
    entries = data.get("entries", []) if isinstance(data, dict) else []
    if not isinstance(entries, list):
        raise ValueError("allowlist entries must be a list")
    if domain == "medical" and entries:
        raise ValueError("medical independence findings cannot be allowlisted")
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("each allowlist entry must be an object")
        reason = str(entry.get("reason", "")).strip()
        if not reason:
            raise ValueError("each allowlist entry requires a non-empty reason")
        required = ("package", "code", "path")
        missing = [key for key in required if not entry.get(key)]
        if missing:
            raise ValueError(f"allowlist entry missing fields: {missing}")
        evidence_contains = entry.get("evidence_contains")
        if entry.get("line") is None and not evidence_contains:
            raise ValueError("allowlist entry requires line or evidence_contains")
        for report in reports:
            for finding in report.findings:
                if finding.exempted or finding.severity != "error":
                    continue
                if (
                    finding.package != entry["package"]
                    or finding.code != entry["code"]
                    or finding.path != entry["path"]
                ):
                    continue
                if entry.get("line") is not None and finding.line != entry["line"]:
                    continue
                if evidence_contains and evidence_contains not in finding.evidence:
                    continue
                finding.exempted = True
                finding.exemption_reason = reason
                finding.severity = "exempt"


def audit(
    experts_root: Path,
    *,
    domain: str = "legal",
    allowlist_path: Path | None = DEFAULT_ALLOWLIST,
) -> list[PackageReport]:
    if domain not in DOMAIN_IDS:
        raise ValueError(f"unsupported domain: {domain}")
    reports: list[PackageReport] = []
    discovered: dict[str, tuple[Path, dict[str, Any] | None, Path | None]] = {}
    for package_dir in sorted(path for path in experts_root.iterdir() if path.is_dir()):
        manifest_path = package_dir / ".plugin" / "plugin.json"
        manifest: dict[str, Any] | None = None
        if manifest_path.is_file():
            try:
                loaded = json.loads(manifest_path.read_text(encoding="utf-8"))
                manifest = loaded if isinstance(loaded, dict) else None
            except (OSError, json.JSONDecodeError):
                manifest = None
        if _package_domain(package_dir, manifest) != domain:
            continue
        discovered[package_dir.name] = (package_dir, manifest, manifest_path)

    # Every known package ID is an external owner, even when auditing the
    # other domain. A medical package must not quietly depend on a legal one.
    all_ids = set(discovered) | LEGAL_EXPERT_IDS | MEDICAL_EXPERT_IDS
    for package_id, (package_dir, manifest, manifest_path) in discovered.items():
        report = PackageReport(package=package_id, root=str(package_dir))
        reports.append(report)
        if manifest is None or manifest_path is None:
            _add(
                report,
                "invalid-manifest",
                "error",
                package_dir,
                package_dir / ".plugin" / "plugin.json",
                "missing or unreadable .plugin/plugin.json",
            )
            continue
        _audit_manifest_and_paths(package_dir, manifest_path, manifest, report)
        _audit_text(package_dir, report, all_ids - {package_id}, domain=domain)
    _apply_allowlist(reports, allowlist_path, domain=domain)
    return reports


def render_markdown(reports: list[PackageReport], *, domain: str) -> str:
    total_errors = sum(len(report.errors) for report in reports)
    total_warnings = sum(
        1 for report in reports for item in report.findings if item.severity == "warning"
    )
    lines = [
        f"# {domain} 专家包独立性审计报告",
        "",
        "> 由 `backend/tests/engine/experts/audit_expert_independence.py` 生成。"
        "error 为未通过项，warning 需要人工复核。",
        "",
        f"- 受审包：{len(reports)}",
        f"- error：{total_errors}",
        f"- warning：{total_warnings}",
        "",
        "| 包 | 类型 | error | warning |",
        "|---|---|---:|---:|",
    ]
    for report in reports:
        warnings = sum(1 for item in report.findings if item.severity == "warning")
        lines.append(
            f"| `{report.package}` | {report.expert_type or 'invalid'} | "
            f"{len(report.errors)} | {warnings} |"
        )
    lines.extend(["", "## 明细", ""])
    for report in reports:
        if not report.findings:
            continue
        lines.append(f"### `{report.package}`")
        lines.append("")
        for item in report.findings:
            location = item.path + (f":{item.line}" if item.line else "")
            lines.append(f"- **{item.severity}** `{item.code}` `{location}` — {item.message}")
            if item.evidence:
                lines.append(f"  - 证据：`{item.evidence.replace('`', "'")}`")
        lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--domain", choices=sorted(DOMAIN_IDS), default="legal")
    parser.add_argument("--experts-root", type=Path, default=DEFAULT_EXPERTS_ROOT)
    parser.add_argument(
        "--allowlist",
        type=Path,
        default=DEFAULT_ALLOWLIST,
        help="Specific finding exemptions with a required reason",
    )
    parser.add_argument(
        "--json-output",
        type=Path,
        help="Write machine-readable findings to this path.",
    )
    parser.add_argument(
        "--markdown-output",
        type=Path,
        help="Write a human-readable report to this path.",
    )
    parser.add_argument(
        "--baseline",
        action="store_true",
        help="Write the domain baseline JSON and Markdown under .trae/research/",
    )
    args = parser.parse_args(argv)

    allowlist_path = None if args.domain == "medical" else args.allowlist
    reports = audit(
        args.experts_root.resolve(),
        domain=args.domain,
        allowlist_path=allowlist_path,
    )
    payload = {
        "domain": args.domain,
        "experts_root": str(args.experts_root.resolve()),
        "package_count": len(reports),
        "error_count": sum(len(report.errors) for report in reports),
        "warning_count": sum(
            1 for report in reports for item in report.findings if item.severity == "warning"
        ),
        "packages": [
            {
                "package": report.package,
                "root": report.root,
                "expert_type": report.expert_type,
                "findings": [asdict(item) for item in report.findings],
            }
            for report in reports
        ],
    }
    if args.baseline:
        args.json_output = DEFAULT_BASELINES[args.domain]
        args.markdown_output = args.json_output.with_suffix(".md")
    if args.json_output:
        args.json_output.parent.mkdir(parents=True, exist_ok=True)
        args.json_output.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    if args.markdown_output:
        args.markdown_output.parent.mkdir(parents=True, exist_ok=True)
        args.markdown_output.write_text(
            render_markdown(reports, domain=args.domain), encoding="utf-8"
        )

    print(
        f"audited {len(reports)} {args.domain} packages: "
        f"{payload['error_count']} errors, {payload['warning_count']} warnings"
    )
    for report in reports:
        if report.errors:
            print(f"  {report.package}: {len(report.errors)} errors")
    return 1 if payload["error_count"] else 0


if __name__ == "__main__":
    sys.exit(main())
