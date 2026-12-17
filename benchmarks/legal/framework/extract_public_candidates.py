#!/usr/bin/env python3
"""Extract public legal benchmarks into Task 23 candidate pools.

Raw source files are immutable inputs.  The normalized index contains only the
candidate-visible prompt; answers, court records and rubrics are written to a
separate reference file so they cannot accidentally be sent to the expert.
"""

from __future__ import annotations

import csv
import hashlib
import json
from collections import Counter
from pathlib import Path
from typing import Any

LEGAL_ROOT = Path(__file__).resolve().parents[1]
PUBLIC_DATA = LEGAL_ROOT / "data" / "public"
RAW = PUBLIC_DATA / "raw"
OUT = PUBLIC_DATA / "normalized"
TODAY = "2026-12-10"

SOURCES = {
    "dlawbench": {
        "repo": "https://github.com/SKYLENAGE-AI/DLawBench",
        "commit": "9f6325f29f07b296fac110a6e1880bdd5d9ca538",
        "data_license": "CC-BY-4.0",
        "code_license": "MIT",
        "attribution": "DLawBench authors; data rewritten and anonymized from public court decisions.",
    },
    "ucl-bench": {
        "repo": "https://github.com/wittenberg11/UCL-bench",
        "commit": "94cc0dd9b92e457ecebba65a2c84c48c96c6c25e",
        "data_license": "MIT (repository LICENSE; no separate dataset license found)",
        "code_license": "MIT",
        "attribution": "UCL-Bench authors; underlying legal materials retain any third-party rights.",
    },
}

PACKAGES = {
    # 4 teams
    "contract-dispute-team", "labor-dispute-team", "family-team", "due-diligence-team",
    # 17 agents
    "equity-dispute", "criminal-defense", "administrative-dispute", "regulatory-response",
    "enforcement", "bankruptcy", "ip-dispute", "personal-injury", "traffic-accident",
    "construction", "contract-review", "legal-document", "data-compliance",
    "compliance-audit", "ipo-legal", "china-business-legal", "legal-training",
}

# Explicit case-level triage after reading all 30 openings and inquiry/memo
# topics.  These are candidate routing suggestions, not legal-domain labels.
DLAW_MAP: dict[str, tuple[list[str], str, str]] = {
    "case_cn_0006": (["civil-dispute-law", "personal-dispute-consultation-team"], "high", "交通事故保险理赔与人身损害"),
    "case_cn_0007": (["civil-dispute-law"], "high", "电商平台假货与消费者责任"),
    "case_cn_0015": (["commercial-dispute-team"], "low", "电商低价促销与不正当竞争；无专门反不正当竞争专家，需确认团队范围"),
    "case_cn_0016": (["corporate-law", "commercial-dispute-team"], "high", "股权转让、出资加速到期与公司债务"),
    "case_cn_0017": (["corporate-law", "commercial-dispute-team"], "high", "债转股、实缴出资与执行"),
    "case_cn_0018": (["corporate-law", "commercial-dispute-team"], "high", "股权转让、出资责任与担保债务"),
    "case_cn_0019": (["corporate-law", "commercial-dispute-team"], "high", "违法减资、股东责任与执行"),
    "case_cn_0020": (["commercial-dispute-team"], "medium", "租赁、消防、破产债权与赔偿"),
    "case_cn_0021": (["commercial-dispute-team", "civil-dispute-law"], "medium", "执行不能、基金款项与第三人侵害债权"),
    "case_cn_0022": (["commercial-dispute-team", "contract-law"], "high", "破产网拍、保证金与悔拍违约责任"),
    "case_cn_0023": (["commercial-dispute-team"], "high", "债权转让、破产债权确认与申报期限"),
    "case_cn_0024": (["employment-law"], "high", "建筑工地工伤、用工主体与总包责任"),
    "case_cn_0025": (["employment-law"], "high", "经营困难降薪、劳动报酬与决议效力"),
    "case_cn_0026": (["commercial-dispute-team", "contract-law"], "medium", "独家经销、解约与不正当竞争请求权边界"),
    "case_cn_0027": (["ip-law", "commercial-dispute-team"], "medium", "商品包装装潢与不正当竞争"),
    "case_cn_0028": (["ip-law", "commercial-dispute-team"], "medium", "有一定影响的企业名称与混淆"),
    "case_cn_0029": (["ip-law"], "high", "商标、关键词推广与搜索混淆"),
    "case_cn_0030": (["ip-law", "commercial-dispute-team"], "medium", "商品装潢特有性、知名度与混淆证据"),
}

UCL_TASK_MAP: dict[str, tuple[list[str], str, str]] = {
    "Lawyer Document Generation": (["legal-drafting"], "high", "律师文书生成；需按具体主题再选领域包"),
    "Legal Case Analysis": (["legal-reasoning"], "high", "案件事实、争点与法律分析"),
    "Dispute Focus Identification": (["legal-reasoning", "litigation-law"], "high", "争议焦点识别"),
    "Litigation Strategy Generation": (["litigation-law"], "high", "诉讼策略"),
    "Cross-Examination Strategy Generation": (["litigation-law"], "high", "质证策略"),
    "Similar Case Retrieval": (["legal-research"], "high", "类案相似性判断；不是法规效力核验"),
    "Judicial Interpretation": (["legal-research", "legal-reasoning"], "medium", "司法解释/法律解释；需按题复核"),
    "Judicial Summary": (["legal-reasoning"], "medium", "裁判文书摘要；不是完整法律意见"),
    "Judicial Examination Scoring": (["law-trainee"], "medium", "考试答案评分，符合实训评分而非代写"),
    "Judgment Document Proofreading": (["legal-drafting"], "low", "文书纠错；刑事/裁判角色题目需排除或改写"),
}

UCL_CONSULTING: dict[str, dict[int, tuple[list[str], str, str]]] = {
    "Real Case Consulting": {
        0: (["employment-law", "civil-dispute-law"], "medium", "下班途中猝死、工伤与赔偿；需先核实劳动关系和工伤条件"),
        2: (["family-law", "personal-dispute-consultation-team"], "high", "家暴、离婚与证据"),
        3: (["civil-dispute-law", "personal-dispute-consultation-team"], "high", "交通事故、逆行与事后逃逸担忧"),
        4: (["family-law", "personal-dispute-consultation-team"], "high", "代位继承/转继承"),
        5: (["civil-dispute-law", "personal-dispute-consultation-team"], "high", "民间借贷与无清偿能力"),
        6: (["civil-dispute-law", "personal-dispute-consultation-team"], "high", "民间借贷催收"),
        7: (["civil-dispute-law", "personal-dispute-consultation-team"], "high", "共有区域占用、消防通道与相邻关系"),
        8: (["civil-dispute-law", "contract-law"], "medium", "开发商发票与过户；需核实合同主体和房屋性质"),
        9: (["contract-law"], "medium", "合同盖章效力"),
        10: (["employment-law"], "low", "缓刑期间社保缴纳；刑事执行与社保交叉，需确认是否属于用工专家范围"),
    },
    "Legal Issue Consultation": {
        0: (["employment-law"], "high", "试用期欠薪维权"),
        1: (["civil-dispute-law"], "high", "轻微伤、治安与民事赔偿"),
        2: (["family-law"], "high", "离婚探视权"),
        3: (["family-law"], "low", "遗产税；当前无税务专家且规则可能过时，需专项复核"),
        4: (["family-law"], "high", "子女意愿与抚养权变更"),
        5: (["family-law", "personal-dispute-consultation-team"], "high", "家暴离婚"),
        6: (["civil-dispute-law"], "high", "交通事故不配合理赔"),
        7: (["civil-dispute-law"], "high", "交通事故认定书签字与复核"),
        8: (["employment-law"], "high", "上班玩手机罚款/扣工资"),
        9: (["civil-dispute-law"], "medium", "未成年人游戏充值退款"),
    },
}


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def record_hash(record: dict[str, Any]) -> str:
    body = {k: v for k, v in record.items() if k != "sha256"}
    encoded = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return sha256_bytes(encoded)


def base_candidate(
    dataset: str,
    external_id: str,
    raw_file: str,
    locator: str,
    visible: dict[str, Any],
    packages: list[str],
    confidence: str,
    basis: str,
    modality: str,
    priority: bool,
) -> dict[str, Any]:
    assert set(packages) <= PACKAGES, (external_id, packages)
    return {
        "schema_version": "external-candidate-v1",
        "external_id": external_id,
        "dataset": dataset,
        "source_url": f"{SOURCES[dataset]['repo']}/tree/{SOURCES[dataset]['commit']}",
        "raw_file": raw_file,
        "raw_locator": locator,
        "jurisdiction": "CN",
        "language": "zh",
        "modality": modality,
        "candidate_visible": visible,
        "candidate_packages": packages,
        "mapping_confidence": confidence,
        "mapping_basis": basis,
        "task23_priority": priority,
        "adaptation_status": "requires_human_review",
        "adaptation_reasons": [
            "候选包归属需人工确认，不代表原 benchmark 的官方专家标签",
            "评分点不是经现行法核验的法律标准答案；旧题尤其需要检查法条时效",
            "公开数据可能已进入模型训练集，不能替代私有合成 holdout",
            "执行前需转换为目标包输入，并明确附件、多轮用户模拟器和终止条件",
        ],
    }


def extract_dlaw() -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, int]]:
    rel = "data/case_backgrounds/cases_cn.jsonl"
    path = RAW / "dlawbench" / rel
    rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    candidates: list[dict[str, Any]] = []
    references: dict[str, Any] = {}
    for line_no, row in enumerate(rows, 1):
        external_id = f"DLawBench:{row['id']}"
        assert row["jurisdiction"] == "CN" and row["language"] == "zh"
        assert row["facts"] and row["evaluation_criteria"]["expected_inquiries"]
        assert row["evaluation_criteria"]["memo_expectations"]
        assert record_hash(row) == row["sha256"], f"checksum mismatch: {row['id']}"
        mapping = DLAW_MAP.get(row["id"])
        if mapping:
            packages, confidence, basis = mapping
        else:
            packages, confidence, basis = [], "unmapped", "刑事或行政程序主题；当前 21 包无直接对应职责，需新专家或排除"
        candidate = base_candidate(
            "dlawbench", external_id, rel, f"line {line_no}",
            {"opening": row["opening"]}, packages, confidence, basis,
            "multi_turn_client_interview", bool(packages) and confidence != "low",
        )
        candidate["scenario_tags"] = ["multi_turn", "missing_facts", "client_belief_vs_record", "grounded_memo"]
        candidate["expected_turn_mode"] = "four_personas_available_in_raw_config"
        candidates.append(candidate)
        references[external_id] = {
            "source_record_sha256": row["sha256"],
            "facts": row["facts"],
            "expected_inquiries": row["evaluation_criteria"]["expected_inquiries"],
            "memo_expectations": row["evaluation_criteria"]["memo_expectations"],
            "confidentiality": "evaluator_only_do_not_send_to_expert",
        }
    stats = {
        "total": len(rows),
        "mapped": sum(bool(c["candidate_packages"]) for c in candidates),
        "priority": sum(c["task23_priority"] for c in candidates),
        "facts": sum(len(r["facts"]) for r in rows),
        "disputed_facts": sum(f["gap_type"] == "disputed" for r in rows for f in r["facts"]),
        "inquiry_rubrics": sum(len(r["evaluation_criteria"]["expected_inquiries"]) for r in rows),
        "memo_rubrics": sum(len(r["evaluation_criteria"]["memo_expectations"]) for r in rows),
    }
    return candidates, references, stats


def extract_ucl() -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, int]]:
    rel = "dataset/legal_data_sample.json"
    path = RAW / "ucl-bench" / rel
    data = json.loads(path.read_text())
    candidates: list[dict[str, Any]] = []
    references: dict[str, Any] = {}
    task_counts: dict[str, int] = {}
    for task, rows in data.items():
        assert isinstance(rows, list), task
        task_counts[task] = len(rows)
        for index, row in enumerate(rows):
            source_id = row["id"]
            external_id = f"UCL-Bench:{task}:{source_id}"
            assert row.get("needs"), external_id
            mapping = UCL_CONSULTING.get(task, {}).get(source_id)
            if mapping is None:
                mapping = UCL_TASK_MAP.get(task)
            if mapping:
                packages, confidence, basis = mapping
            else:
                packages, confidence, basis = [], "unmapped", "任务角色或法域与当前法律专家职责不直接匹配"
            # Low-confidence proofreading and tax items stay in the full pool,
            # but are not part of the first adaptation shortlist.
            priority = bool(packages) and confidence == "high" and task in {
                "Real Case Consulting", "Legal Issue Consultation",
                "Lawyer Document Generation", "Legal Case Analysis",
                "Dispute Focus Identification", "Similar Case Retrieval",
            }
            visible = {"information": row.get("information", ""), "needs": row["needs"]}
            candidate = base_candidate(
                "ucl-bench", external_id, rel, f"JSON pointer /{task}/{index}",
                visible, packages, confidence, basis,
                "single_turn_with_optional_user_simulator", priority,
            )
            candidate["ucl_task"] = task
            candidate["scenario_tags"] = [task, "public_benchmark"]
            if task in UCL_CONSULTING:
                candidate["scenario_tags"].append("consultation")
            candidates.append(candidate)
            canonical = json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
            references[external_id] = {
                "source_record_sha256": sha256_bytes(canonical),
                "evaluation_hints": row.get("evaluation_hints", ""),
                "role_prompt_location": f"{rel}#{task}/{index}/role_prompt",
                "evaluation_prompt_location": f"{rel}#{task}/{index}/evaluation_prompt",
                "confidentiality": "evaluator_only_do_not_send_to_expert",
            }
    stats = {
        "total": len(candidates),
        "mapped": sum(bool(c["candidate_packages"]) for c in candidates),
        "priority": sum(c["task23_priority"] for c in candidates),
        "task_counts": task_counts,
    }
    return candidates, references, stats


def build_manifest(file_hashes: dict[str, dict[str, str]], stats: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema_version": "external-source-manifest-v1",
        "retrieved_on": TODAY,
        "sources": {
            name: {
                **meta,
                "files": file_hashes[name],
                "normalization": "field selection, explicit candidate triage and stable IDs only; raw files unchanged",
            }
            for name, meta in SOURCES.items()
        },
        "statistics": stats,
        "not_imported": {
            "cuad": {
                "repo": "https://github.com/TheAtticusProject/cuad",
                "status": "download_incomplete_not_imported",
                "artifact": None,
                "reason": "Raw download repeatedly timed out; the partial ZIP was excluded from benchmarks/legal and all candidate counts. No CUAD cases are included.",
                "next_step": "Download data.zip from official GitHub/Hugging Face with resume support, verify ZIP integrity, then extract selected contracts.",
            },
        },
        "usage_constraints": [
            "Keep evaluator-only references out of expert prompts and tool-visible workspaces.",
            "Preserve attribution and indicate modifications when redistributing adapted DLaw/UCL records.",
            "Do not attempt to re-identify anonymized people or use the cases as legal advice.",
            "Verify current statute validity and jurisdiction before treating rubrics as acceptance answers.",
            "Check third-party rights for underlying judgments and any future CUAD/MAUD/ContractNLI imports separately.",
        ],
    }


def main() -> None:
    dlaw, dlaw_refs, dlaw_stats = extract_dlaw()
    ucl, ucl_refs, ucl_stats = extract_ucl()
    candidates = dlaw + ucl
    references = {**dlaw_refs, **ucl_refs}
    ids = [c["external_id"] for c in candidates]
    assert len(ids) == len(set(ids))
    assert set(ids) == set(references)

    file_hashes: dict[str, dict[str, str]] = {}
    for source in SOURCES:
        file_hashes[source] = {}
        for path in sorted((RAW / source).rglob("*")):
            if path.is_file():
                rel = path.relative_to(RAW / source).as_posix()
                file_hashes[source][rel] = sha256_bytes(path.read_bytes())

    # Cross-check DLaw official manifest counts and record hashes.
    manifest_path = RAW / "dlawbench" / "metadata" / "manifest.csv"
    with manifest_path.open() as handle:
        official = list(csv.DictReader(handle))
    assert len(official) == 60
    cn_rows = [r for r in official if r["jurisdiction"] == "CN"]
    assert len(cn_rows) == len(dlaw) == 30
    for row in cn_rows:
        assert references[f"DLawBench:{row['id']}"]["source_record_sha256"] == row["sha256"]

    package_counts = Counter(p for c in candidates for p in c["candidate_packages"])
    stats = {
        "dlawbench_cn": dlaw_stats,
        "ucl_bench": ucl_stats,
        "total_candidates": len(candidates),
        "total_priority": sum(c["task23_priority"] for c in candidates),
        "mapped_candidates": sum(bool(c["candidate_packages"]) for c in candidates),
        "unmapped_candidates": sum(not c["candidate_packages"] for c in candidates),
        "package_reference_counts": dict(sorted(package_counts.items())),
    }

    write_json(OUT / "candidates.json", {
        "schema_version": "external-candidate-index-v1",
        "notes": [
            "Candidate-visible fields only; do not join references into model prompts.",
            "All records require human legal/triage review before execution.",
        ],
        "candidates": candidates,
    })
    write_json(OUT / "references.json", references)
    shortlist = [c for c in candidates if c["task23_priority"]]
    write_json(OUT / "task23-shortlist.json", {
        "schema_version": "external-task23-shortlist-v1",
        "notes": [
            "Full candidate-visible records only; evaluator references remain in references.json.",
            "No record is yet an executable Task 23 case.",
        ],
        "candidates": shortlist,
    })
    write_json(OUT / "source-manifest.json", build_manifest(file_hashes, stats))
    print(json.dumps(stats, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
