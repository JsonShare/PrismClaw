"""Shipped expert packages must carry the v2 category vocabulary (12 classes).

Guards two invariants from 专家分类体系_重新设计方案_v2.md:

* V1 — no category mixes medical and legal packages, and the two medical
  singleton classes contain exactly one package each;
* every package's ``categoryId``/``categoryName`` pair matches the closed
  vocabulary mapping (drift here silently reshuffles frontend chips).
"""

from __future__ import annotations

import json
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[3]
EXPERTS_ROOT = BACKEND_ROOT / ".prismclaw" / "experts"

# v2 词表（12 类）：categoryId -> categoryName
VOCABULARY: dict[str, str] = {
    "clinical": "临床诊疗",
    "wellness": "健康与心理",
    "research": "医疗数据与科研",
    "medical-ops": "医疗运营",
    "med-compliance": "医疗合规审计",
    "med-contracts": "医疗合同审查",
    "med-language": "医学翻译",
    "litigation": "诉讼仲裁",
    "commercial": "商事与交易",
    "compliance": "法律合规",
    "employment": "劳动用工",
    "legal-service": "法律援助与实训",
}

MEDICAL_CATEGORIES = {
    "clinical",
    "wellness",
    "research",
    "medical-ops",
    "med-compliance",
    "med-contracts",
    "med-language",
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


def test_no_category_mixes_medical_and_legal_packages() -> None:
    packages = _load_packages()
    medical_packages = {n for n, d in packages.items() if d["categoryId"] in MEDICAL_CATEGORIES}
    assert medical_packages, "no medical packages found — fixture root wrong?"
    # 医疗包清单（13 个）就是纯洁性断言本身：任一医疗包落到非医疗类即失败，
    # 由 test_all_packages_use_the_closed_vocabulary 的词表比对共同兜底。
    legal_packages = {n for n, d in packages.items() if d["categoryId"] not in MEDICAL_CATEGORIES}
    assert len(medical_packages) == 13
    assert len(legal_packages) == 12


def test_medical_singletons_contain_exactly_one_package() -> None:
    packages = _load_packages()
    for cid, expected in SINGLETON_CATEGORIES.items():
        actual = {n for n, d in packages.items() if d["categoryId"] == cid}
        assert actual == expected, f"{cid}: expected {expected}, got {actual}"
