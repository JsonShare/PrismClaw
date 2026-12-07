"""Local script references inside shipped expert SKILL.md files must resolve.

Only verifies explicit relative-path references (``scripts/xxx.py``); does not
scan backtick skill names (words like ``design``/``unit`` false-positive) and
excludes ``.agents/skills/...`` external-platform conventions via negative
lookbehind. ``BASELINE`` entries are explicit exemptions — adding one requires
a rationale in the PR.
"""

from __future__ import annotations

import re
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[3]
EXPERTS_ROOT = BACKEND_ROOT / ".prismclaw" / "experts"

BASELINE: set[tuple[str, str]] = {
    ("research-med", "biomedical-statistics"),        # scripts/main.py 跨技能调用（sino-regression）
}

# SDD 原稿的负向后顾写法排除不了 `.agents/skills/<skill>/scripts/...`（技能名隔在
# 中间），改为匹配完整路径后显式过滤外部平台约定。
_REF_RE = re.compile(r"(?:\.agents/skills/[A-Za-z0-9_-]+/)?scripts/[A-Za-z0-9_./-]+\.py")


def _references(skill_md: Path) -> set[str]:
    return {m for m in _REF_RE.findall(skill_md.read_text(encoding="utf-8"))
            if not m.startswith(".agents/")}


def test_local_script_references_exist() -> None:
    offenders: list[str] = []
    for skill_md in sorted(EXPERTS_ROOT.glob("*/skills/*/SKILL.md")):
        pkg, skill = skill_md.parts[-4], skill_md.parts[-2]  # experts/<pkg>/skills/<skill>/SKILL.md
        if (pkg, skill) in BASELINE:
            continue
        for ref in _references(skill_md):
            if not (skill_md.parent / ref).exists():
                offenders.append(f"{skill_md.relative_to(EXPERTS_ROOT)}: missing {ref}")
    assert not offenders, "dangling script references:\n" + "\n".join(offenders)


def test_contract_review_skills_do_not_reference_unconfigured_yuandian_tools() -> None:
    """合同审查技能不得把未部署的元典 MCP 工具写成可调用能力。

    legal-team 是跨领域包； ai-law / corporate-law 的历史命令是否仍有对应
    外部连接器需单独治理，不在合同审查范围内批量改写。
    """
    offenders: list[str] = []
    skill_names = {
        "vendor-agreement-review",
        "nda-review",
        "saas-msa-review",
        "commercial-review-workflow",
    }
    for pkg in ("contract-law", "legal-team"):
        for skill_md in sorted((EXPERTS_ROOT / pkg).rglob("*.md")):
            if not any(name in skill_md.parts for name in skill_names):
                continue
            if "mcp__chineselaw__" in skill_md.read_text(encoding="utf-8"):
                offenders.append(str(skill_md.relative_to(EXPERTS_ROOT)))
    assert not offenders, "stale Yuandian tool references:\n" + "\n".join(offenders)
