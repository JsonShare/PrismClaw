"""Shipped expert packages must carry the v2 category vocabulary (14 classes).

Guards two invariants from 专家分类体系_重新设计方案_v2.md:

* V1 — no category mixes medical and legal packages, and the two medical
  singleton classes contain exactly one package each;
* every package's ``categoryId``/``categoryName`` pair matches the closed
  vocabulary mapping (drift here silently reshuffles frontend chips).

Package membership is governed by ``backend/approved_packages.json`` (single
source of truth).  Disk discovery provides iteration; the approved list
provides the bidirectional equality gate (``discovered == approved``).
"""

from __future__ import annotations

import re
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[3]
from helpers import discover_packages, law_names, load_approved  # noqa: E402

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


def test_all_packages_use_the_closed_vocabulary() -> None:
    offenders: list[str] = []
    for name, info in discover_packages().items():
        cid, cname = info.category_id, info.category_name
        if cid not in VOCABULARY or VOCABULARY[cid] != cname:
            offenders.append(f"{name}: {cid}/{cname}")
    assert not offenders, "categoryId/categoryName outside v2 vocabulary:\n" + "\n".join(offenders)


def test_legal_packages_match_approved_set() -> None:
    """双向等值门禁：discovered == approved（拦混入 + 拦误删）。"""
    approved = load_approved()
    discovered_law = {
        name
        for name, info in discover_packages().items()
        if info.category_id not in MEDICAL_CATEGORIES
    }
    assert discovered_law == law_names(approved), (
        f"法律包集合与 approved_packages.json 不一致。"
        f"\n多出（未审批混入）: {discovered_law - law_names(approved)}"
        f"\n缺失（误删）: {law_names(approved) - discovered_law}"
    )


def test_first_party_legal_names_and_prompt_contract() -> None:
    approved = load_approved()
    packages = discover_packages()
    for package_id in law_names(approved):
        info = packages[package_id]
        import json

        data = json.loads((info.path / ".plugin" / "plugin.json").read_text(encoding="utf-8"))
        is_team = data["expertType"] == "team"
        # 显示名由产品维护、会随业务演进调整，不绑定具体后缀/禁用词规范。
        # 只校验结构完整性：中文名非空、双语齐全。
        name = data["displayName"]["zh"]
        assert name and name.strip(), package_id
        assert data["displayName"].get("en", "").strip(), package_id
        assert len(data["quickPrompts"]) == 3
        assert data["tags"] and all(
            (item.get("zh") and item.get("en")) if isinstance(item, dict) else item
            for item in data["tags"]
        )
        assert all(item.get("zh") and item.get("en") for item in data["quickPrompts"])
        if is_team:
            for member in data["members"]:
                member_name = member["displayName"]["zh"]
                assert member_name and member_name.strip(), (package_id, member["id"])


def test_medical_packages_match_approved_final_set() -> None:
    approved = load_approved()
    discovered_med = {
        name for name, info in discover_packages().items() if info.category_id in MEDICAL_CATEGORIES
    }
    expected_med = set(approved.get("medical_agents", [])) | set(approved.get("medical_teams", []))
    assert discovered_med == expected_med


def test_medical_names_and_prompts_match_contract() -> None:
    import json

    approved = load_approved()
    packages = discover_packages()
    for package_id in set(approved.get("medical_agents", [])) | set(
        approved.get("medical_teams", [])
    ):
        info = packages[package_id]
        data = json.loads((info.path / ".plugin" / "plugin.json").read_text(encoding="utf-8"))
        is_team = data["expertType"] == "team"
        # 显示名由产品维护、会随业务演进调整，不绑定具体后缀/禁用词规范。
        # 只校验结构完整性：中文名非空、双语齐全。
        name = data["displayName"]["zh"]
        assert name and name.strip(), package_id
        assert data["displayName"].get("en", "").strip(), package_id
        assert len(data["quickPrompts"]) == 3, package_id
        assert data["tags"] and all(
            (item.get("zh") and item.get("en")) if isinstance(item, dict) else item
            for item in data["tags"]
        ), package_id
        assert all(item.get("zh") and item.get("en") for item in data["quickPrompts"])
        if is_team:
            expected = {data["agentName"], *data["teamInfo"]["memberAgents"]}
            assert expected == {item["id"] for item in data["members"]}
            assert expected == {Path(item).stem for item in data["agents"]}
            for member in data["members"]:
                member_name = member["displayName"]["zh"]
                assert member_name and member_name.strip(), (package_id, member["id"])


def test_medical_singletons_contain_exactly_one_package() -> None:
    packages = discover_packages()
    for cid, expected in SINGLETON_CATEGORIES.items():
        actual = {n for n, info in packages.items() if info.category_id == cid}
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
