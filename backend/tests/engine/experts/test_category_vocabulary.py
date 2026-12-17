"""Shipped expert packages must carry the v2 category vocabulary (14 classes).

Guards two invariants from 专家分类体系_重新设计方案_v2.md:

* V1 — no category mixes medical and legal packages, and the two medical
  singleton classes contain exactly one package each;
* every package's ``categoryId``/``categoryName`` pair matches the closed
  vocabulary mapping (drift here silently reshuffles frontend chips).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[3]
EXPERTS_ROOT = BACKEND_ROOT / ".prismclaw" / "experts"

# v2 词表（14 类）：categoryId -> categoryName
VOCABULARY: dict[str, str] = {
    "clinical": "临床诊疗",
    "wellness": "健康与心理",
    "research": "医学科研",
    "med-compliance": "医疗合规审计",
    "med-contracts": "医疗合同审查",
    "med-language": "医学翻译",
    "medical-informatics": "医疗信息化",
    "medical-quality": "病历质控",
    "litigation": "诉讼仲裁",
    "commercial": "商事与交易",
    "compliance": "法律合规",
    "employment": "劳动用工",
    "legal-service": "法律援助与实训",
    "civil-family": "民事与家事",
}

MEDICAL_CATEGORIES = {
    "clinical",
    "wellness",
    "research",
    "med-compliance",
    "med-contracts",
    "med-language",
    "medical-informatics",
    "medical-quality",
}
SINGLETON_CATEGORIES = {"med-compliance": {"compliance-med"}, "med-contracts": {"contracts-med"}}


def _load_packages() -> dict[str, dict]:
    packages: dict[str, dict] = {}
    for manifest in sorted(EXPERTS_ROOT.glob("*/.plugin/plugin.json")):
        data = json.loads(manifest.read_text(encoding="utf-8"))
        packages[data["name"]] = data
    return packages


def test_all_packages_use_the_closed_vocabulary() -> None:
    offenders: list[str] = []
    for name, data in _load_packages().items():
        cid, cname = data.get("categoryId"), data.get("categoryName")
        if cid not in VOCABULARY or VOCABULARY[cid] != cname:
            offenders.append(f"{name}: {cid}/{cname}")
    assert not offenders, "categoryId/categoryName outside v2 vocabulary:\n" + "\n".join(offenders)


FIRST_PARTY_LAW_EXPERTS = {
    "equity-dispute",
    "criminal-defense",
    "administrative-dispute",
    "regulatory-response",
    "enforcement",
    "bankruptcy",
    "ip-dispute",
    "personal-injury",
    "traffic-accident",
    "construction",
    "contract-review",
    "legal-document",
    "data-compliance",
    "compliance-audit",
    "ipo-legal",
    "china-business-legal",
    "legal-training",
}
APPROVED_TEAM_IDS = {
    "contract-dispute-team",
    "labor-dispute-team",
    "family-team",
    "due-diligence-team",
}


def test_legal_packages_match_approved_first_party_set() -> None:
    packages = _load_packages()
    legal_packages = {n for n, d in packages.items() if d["categoryId"] not in MEDICAL_CATEGORIES}
    # 法律验收只约束自身批准集合；医疗包数量由医疗域测试治理，避免跨域
    # 新增包时把法律回归变成无关的数量断言。
    assert legal_packages == FIRST_PARTY_LAW_EXPERTS | APPROVED_TEAM_IDS


def test_first_party_legal_names_and_prompt_contract() -> None:
    packages = _load_packages()
    for package_id in FIRST_PARTY_LAW_EXPERTS | APPROVED_TEAM_IDS:
        data = packages[package_id]
        is_team = data["expertType"] == "team"
        expected_suffix = "专家团" if is_team else "专家"
        name = data["displayName"]["zh"]
        assert name.endswith(expected_suffix), package_id
        assert "治理" not in name and "与" not in name, package_id
        assert len(data["quickPrompts"]) == 3
        assert len(data["tags"]) == 3
        assert all(item.get("zh") and item.get("en") for item in data["quickPrompts"])
        if is_team:
            for member in data["members"]:
                member_name = member["displayName"]["zh"]
                assert member_name.endswith("专家"), (package_id, member["id"])


MEDICAL_EXPERTS = {
    "record-med",
    "case-analysis-med",
    "medication-safety-med",
    "patient-education-med",
    "medical-evidence-med",
    "translation-med",
    "literature-review-med",
    "study-design-med",
    "biostatistics-med",
    "medical-writing-med",
    "wellness-med",
    "psych-counseling",
    "tcm-classics",
    "compliance-med",
    "contracts-med",
    "informatics-med",
}
MEDICAL_TEAMS = {"record-quality-team", "clinical-research-team"}


def test_medical_packages_match_approved_final_set() -> None:
    packages = _load_packages()
    medical = {n for n, d in packages.items() if d["categoryId"] in MEDICAL_CATEGORIES}
    assert medical == MEDICAL_EXPERTS | MEDICAL_TEAMS


def test_medical_names_and_prompts_match_contract() -> None:
    packages = _load_packages()
    for package_id in MEDICAL_EXPERTS | MEDICAL_TEAMS:
        data = packages[package_id]
        is_team = data["expertType"] == "team"
        expected_suffix = "专家团" if is_team else "专家"
        name = data["displayName"]["zh"]
        assert name.endswith(expected_suffix), package_id
        assert "治理" not in name and "与" not in name, package_id
        assert len(data["quickPrompts"]) == 3, package_id
        assert len(data["tags"]) == 3, package_id
        assert all(item.get("zh") and item.get("en") for item in data["quickPrompts"])
        if is_team:
            expected = {data["agentName"], *data["teamInfo"]["memberAgents"]}
            assert expected == {item["id"] for item in data["members"]}
            assert expected == {Path(item).stem for item in data["agents"]}
            for member in data["members"]:
                member_name = member["displayName"]["zh"]
                assert member_name.endswith("专家"), (package_id, member["id"])


def test_medical_singletons_contain_exactly_one_package() -> None:
    packages = _load_packages()
    for cid, expected in SINGLETON_CATEGORIES.items():
        actual = {n for n, d in packages.items() if d["categoryId"] == cid}
        assert actual == expected, f"{cid}: expected {expected}, got {actual}"


def test_frontend_expert_domain_order_matches_closed_vocabulary() -> None:
    panel = (
        BACKEND_ROOT.parent
        / "frontend"
        / "src"
        / "pages"
        / "ChatPage"
        / "sections"
        / "SkillsPanel.tsx"
    )
    text = panel.read_text(encoding="utf-8")
    match = re.search(r"const EXPERT_DOMAIN_ORDER = \[(.*?)\]", text, re.DOTALL)
    assert match, "EXPERT_DOMAIN_ORDER is missing"
    actual = re.findall(r"'([^']+)'", match.group(1))
    assert len(actual) == len(VOCABULARY)
    assert set(actual) == set(VOCABULARY.values())
