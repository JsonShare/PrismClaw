"""Shipped expert agent prompts must not reference tools outside their surface.

Team leads dispatch via ``sub_agent`` (synchronous return, no member-side
SendMessage), and ``team_create`` is deferred/automatic — so any literal
mention of ``TeamCreate`` / ``SendMessage`` / ``subagent_type`` inside an
agent prompt is a contract drift that would instruct the model to call
tools it does not have.
"""

from __future__ import annotations

import re
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[3]
EXPERTS_ROOT = BACKEND_ROOT / ".prismclaw" / "experts"

FORBIDDEN_LITERALS = ("TeamCreate", "SendMessage", "subagent_type", "team_create", "spawn")


def _agent_prompt_files() -> list[Path]:
    return sorted(EXPERTS_ROOT.glob("*/agents/*.md"))


def test_team_leads_declare_the_real_dispatch_contract() -> None:
    """Lead prompts must describe real sub_agent element fields."""
    import json

    expected_leads = {
        json.loads(manifest.read_text(encoding="utf-8"))["agentName"]
        for manifest in EXPERTS_ROOT.glob("*/.plugin/plugin.json")
        if json.loads(manifest.read_text(encoding="utf-8")).get("expertType") == "team"
    }
    leads = sorted(
        path for path in EXPERTS_ROOT.glob("*/agents/*.md")
        if path.stem in expected_leads
    )
    assert {path.stem for path in leads} == expected_leads
    for md in leads:
        text = md.read_text(encoding="utf-8")
        assert "用 `sub_agent` 派发" in text, f"{md}: missing sub_agent dispatch instruction"
        assert "agent_name" in text and "task" in text, f"{md}: missing agents element fields"

    lead_paths = {path.stem: path for path in leads}
    for lead in (
        "legal-team-lead", "consultation-lead", "diligence-lead", "dispute-lead"
    ):
        text = lead_paths[lead].read_text(encoding="utf-8")
        assert "{agent_name, purpose, task}" in text, f"{lead}: missing stable purpose contract"


def test_contract_review_skill_is_not_activated_without_source_text() -> None:
    agent = (EXPERTS_ROOT / "contract-law/agents/contract-law.md").read_text(encoding="utf-8")
    skill = (
        EXPERTS_ROOT / "contract-law/skills/commercial-review-workflow/SKILL.md"
    ).read_text(encoding="utf-8")
    assert "没有可审查的合同正文/附件时，不激活" in agent
    assert "没有合同正文时不得激活本技能" in skill
    assert "不适用“审查意见书始终产出”的交付契约" in agent


def test_expert_agents_do_not_reference_unavailable_tools() -> None:
    offenders: list[str] = []
    for md in _agent_prompt_files():
        text = md.read_text(encoding="utf-8")
        for literal in FORBIDDEN_LITERALS:
            if literal in text:
                offenders.append(f"{md.relative_to(EXPERTS_ROOT)}: {literal}")
    assert not offenders, "forbidden tool literals found:\n" + "\n".join(offenders)


def test_team_member_prompts_do_not_require_manual_result_relay() -> None:
    """Members must not be told to SendMessage results back: ``sub_agent`` returns synchronously."""
    offenders: list[str] = []
    for md in _agent_prompt_files():
        text = md.read_text(encoding="utf-8")
        if re.search(r"回传|发回|回送|汇报给主理人|Spawn this teammate", text):
            offenders.append(md.relative_to(EXPERTS_ROOT).as_posix())
    assert not offenders, "stale manual-relay instructions found:\n" + "\n".join(offenders)
