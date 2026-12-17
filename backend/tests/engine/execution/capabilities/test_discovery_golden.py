from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from prismclaw.assembly.experts.load_wiring import assemble_expert_load_result
from prismclaw.engine.execution.capabilities.assembly import assemble_capability_catalog
from prismclaw.engine.execution.capabilities.catalog import (
    RuntimeCatalog,
    SkillCatalogEntry,
)
from prismclaw.engine.execution.capabilities.discovery_runtime import SkillDiscoveryRuntime
from prismclaw.engine.execution.capabilities.extension_manager import ExtensionManager
from prismclaw.engine.execution.capabilities.view import SkillView, derive_skill_view
from prismclaw.engine.execution.skills.scope_activation import resolve_designated_in_scope
from prismclaw.engine.experts.loading.load_result import PackageLoadResult
from prismclaw.engine.experts.scope import Scope

BACKEND_ROOT = Path(__file__).resolve().parents[4]
ASSET_ROOT = BACKEND_ROOT / ".prismclaw"
EXPERTS_ROOT = ASSET_ROOT / "experts"
BASE_SKILLS_ROOT = ASSET_ROOT / "skills"
FIXTURE_PATH = BACKEND_ROOT / "tests" / "fixtures" / "discovery_golden.json"
REPORT_PATH = Path("/tmp/prismclaw-discovery-refactor/golden-report.json")

STRATEGIES = ("old_zh_single", "en_single", "bilingual_rrf")
SMOKE_TARGET_IDS = (
    "smoke-slides-presentation",
    "smoke-pivot-spreadsheet",
    "smoke-pdf-merge-split",
    "smoke-record-fact-extract",
    "smoke-contract-review",
)

JsonObject = dict[str, Any]


@dataclass(frozen=True, slots=True)
class ScopeContext:
    scope_id: str
    scope: Scope
    view: SkillView


@dataclass(slots=True)
class GoldenRun:
    fixture: JsonObject
    cases: list[JsonObject]
    results: dict[str, JsonObject]
    scopes: dict[str, ScopeContext]
    scope_id_by_case: dict[str, str]
    report: JsonObject


def _load_fixture() -> JsonObject:
    payload = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    assert isinstance(payload, dict)
    return payload


async def _load_real_assets() -> PackageLoadResult:
    return await assemble_expert_load_result(
        directories=[EXPERTS_ROOT],
        extra_skill_dirs=[BASE_SKILLS_ROOT],
    )


def _build_catalog(result: PackageLoadResult) -> RuntimeCatalog:
    manager = ExtensionManager()
    manager.load_from_load_result(result)
    return assemble_capability_catalog(extension_manager=manager)


def _lead_allowlists(result: PackageLoadResult) -> dict[str, frozenset[str]]:
    allowlists: dict[str, frozenset[str]] = {}
    for package in result.enabled:
        manifest = package.manifest
        lead = next(
            (agent for agent in package.agents if manifest and agent.name == manifest.agent_name),
            None,
        )
        allowlists[package.name] = frozenset(
            getattr(lead, "preload_skills", None) or () if lead is not None else ()
        )
    return allowlists


def _scope_id(case: JsonObject) -> str:
    scope = case["scope"]
    owners = sorted(case["owners"])
    if scope == "base":
        return "base"
    if scope == "selected_experts":
        return "selected_experts:" + "+".join(owners)
    member = "member" if case.get("member", False) else "lead"
    return f"expert:{case['owner']}:{member}"


def _make_scope(
    case: JsonObject,
    *,
    allowlists: dict[str, frozenset[str]],
) -> Scope:
    owners = frozenset(case["owners"])
    if case["scope"] == "expert":
        owner = case["owner"]
        return Scope(
            kind="expert",
            owner=owner,
            tool_owners=owners,
            allowlist=frozenset() if case.get("member", False) else allowlists[owner],
            member=bool(case.get("member", False)),
        )
    return Scope(kind="none", tool_owners=owners)


def _asset_tree_hash() -> str:
    digest = hashlib.sha256()
    files = [path for path in BASE_SKILLS_ROOT.rglob("*") if path.is_file()]
    files.extend(EXPERTS_ROOT.glob("*/.plugin/plugin.json"))
    files.extend(EXPERTS_ROOT.glob("*/agents/*.md"))
    files.extend(EXPERTS_ROOT.glob("*/skills/*/SKILL.md"))
    files = sorted(set(files), key=lambda path: path.relative_to(ASSET_ROOT).as_posix())
    for path in files:
        digest.update(path.relative_to(ASSET_ROOT).as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def _cross_package_duplicate_bare_name_count(entries: list[SkillCatalogEntry]) -> int:
    owners_by_name: dict[str, set[str]] = {}
    for entry in entries:
        if entry.expert_name is not None:
            owners_by_name.setdefault(entry.name, set()).add(entry.expert_name)
    return sum(len(owners) > 1 for owners in owners_by_name.values())


def _catalog_fingerprint(entries: list[SkillCatalogEntry]) -> str:
    digest = hashlib.sha256()
    for entry in sorted(entries, key=lambda item: (item.expert_name or "", item.name)):
        manifest = entry.manifest
        projection = {
            "ref": f"{entry.expert_name + ':' if entry.expert_name else ''}{entry.name}",
            "name_zh": getattr(manifest, "name_zh", None),
            "description": entry.description,
            "expert_description": entry.expert_description,
        }
        digest.update(
            json.dumps(projection, ensure_ascii=False, sort_keys=True).encode("utf-8")
        )
        digest.update(b"\n")
    return digest.hexdigest()


def _evaluate_strategy(
    runtime: SkillDiscoveryRuntime,
    *,
    strategy: str,
    case: JsonObject,
    view: SkillView,
) -> JsonObject:
    top_k = int(case["top_k"])
    expected = set(case["expected_refs"])
    surface = view.surface
    all_limit = max(1, len(surface.by_qualified_id))
    if strategy == "old_zh_single":
        matches = runtime.search(case["query_zh"], surface=surface, limit=all_limit)
    elif strategy == "en_single":
        matches = runtime.search(case["query_en"], surface=surface, limit=all_limit)
    else:
        matches = runtime.search_bilingual(
            case["query_zh"],
            case["query_en"],
            surface=surface,
            limit=all_limit,
        )

    all_refs = [match.skill_ref for match in matches]
    top_refs = all_refs[:top_k]
    first_relevant_rank = next(
        (rank for rank, ref in enumerate(all_refs, start=1) if ref in expected),
        None,
    )
    success_at_top_k = (
        first_relevant_rank is not None and first_relevant_rank <= top_k
        if expected
        else None
    )
    reciprocal_rank = (
        1.0 / first_relevant_rank
        if expected and first_relevant_rank is not None and first_relevant_rank <= top_k
        else 0.0
        if expected
        else None
    )
    fallback = not all_refs
    fallback_entries = runtime.list_all(surface=surface) if fallback else []
    fallback_refs = [entry.skill_ref for entry in fallback_entries]
    wrong_refs = [ref for ref in top_refs if ref not in expected]
    wrong_refs_all_ranked = [ref for ref in all_refs if ref not in expected]
    expected_hits = sorted(expected.intersection(top_refs))
    return {
        "top_k_refs": top_refs,
        "all_ranked_refs": all_refs,
        "first_relevant_rank": first_relevant_rank,
        "success_at_top_k": success_at_top_k,
        "reciprocal_rank_at_top_k": reciprocal_rank,
        "expected_hits": expected_hits,
        "all_expected_in_top_k": expected.issubset(top_refs) if expected else None,
        "expected_recall_at_top_k": (
            len(expected_hits) / len(expected) if expected else None
        ),
        "wrong_candidate_refs": wrong_refs,
        "wrong_candidate_count": len(wrong_refs),
        "wrong_candidate_count_all_ranked": len(wrong_refs_all_ranked),
        "false_positive_refs": wrong_refs if not expected else [],
        "false_positive_count_all_ranked": len(wrong_refs_all_ranked) if not expected else 0,
        "candidate_count": len(all_refs),
        "returned_count": len(top_refs),
        "fallback": fallback,
        "fallback_count": len(fallback_refs),
        "fallback_refs": fallback_refs,
        "duplicate": len(top_refs) != len(set(top_refs)),
        "duplicate_ref_count": len(top_refs) - len(set(top_refs)),
    }


def _rate(numerator: int, denominator: int) -> float | None:
    return round(numerator / denominator, 6) if denominator else None


def _aggregate(records: list[JsonObject]) -> JsonObject:
    aggregate: JsonObject = {}
    positive = [record for record in records if record["expected_refs"]]
    negative = [record for record in records if not record["expected_refs"]]
    for strategy in STRATEGIES:
        outcomes = [record["strategies"][strategy] for record in records]
        positive_outcomes = [record["strategies"][strategy] for record in positive]
        negative_outcomes = [record["strategies"][strategy] for record in negative]
        successes = sum(bool(outcome["success_at_top_k"]) for outcome in positive_outcomes)
        reciprocal_sum = sum(
            float(outcome["reciprocal_rank_at_top_k"] or 0.0)
            for outcome in positive_outcomes
        )
        fallback_count = sum(outcome["fallback"] for outcome in outcomes)
        duplicate_cases = sum(outcome["duplicate"] for outcome in outcomes)
        failure_ids = [
            record["id"]
            for record in records
            if (
                record["expected_refs"]
                and not record["strategies"][strategy]["success_at_top_k"]
            )
            or (
                not record["expected_refs"]
                and bool(record["strategies"][strategy]["top_k_refs"])
            )
        ]
        non_first_ids = [
            record["id"]
            for record in positive
            if record["strategies"][strategy]["first_relevant_rank"] != 1
        ]
        aggregate[strategy] = {
            "success_at_top_k": _rate(successes, len(positive)),
            "success_numerator": successes,
            "success_denominator": len(positive),
            "mrr_at_top_k": (
                round(reciprocal_sum / len(positive), 6) if positive else None
            ),
            "mrr_reciprocal_rank_sum": round(reciprocal_sum, 6),
            "mrr_denominator": len(positive),
            "wrong_candidate_count": sum(
                outcome["wrong_candidate_count"] for outcome in outcomes
            ),
            "wrong_candidates_positive_cases": sum(
                outcome["wrong_candidate_count"] for outcome in positive_outcomes
            ),
            "wrong_candidate_count_all_ranked": sum(
                outcome["wrong_candidate_count_all_ranked"] for outcome in outcomes
            ),
            "negative_false_positive_count": sum(
                len(outcome["false_positive_refs"]) for outcome in negative_outcomes
            ),
            "negative_false_positive_count_all_ranked": sum(
                outcome["false_positive_count_all_ranked"] for outcome in negative_outcomes
            ),
            "negative_zero_candidate_count": sum(
                not outcome["candidate_count"] for outcome in negative_outcomes
            ),
            "negative_cases_with_false_positive": sum(
                bool(outcome["top_k_refs"]) for outcome in negative_outcomes
            ),
            "case_count": len(records),
            "fallback_count": fallback_count,
            "fallback_denominator": len(records),
            "fallback_rate": _rate(fallback_count, len(records)),
            "positive_fallback_rate": _rate(
                sum(outcome["fallback"] for outcome in positive_outcomes),
                len(positive),
            ),
            "negative_fallback_rate": _rate(
                sum(
                    record["strategies"][strategy]["fallback"]
                    for record in negative
                ),
                len(negative),
            ),
            "duplicate_case_count": duplicate_cases,
            "duplicate_rate": _rate(duplicate_cases, len(records)),
            "duplicate_ref_count": sum(
                outcome["duplicate_ref_count"] for outcome in outcomes
            ),
            "candidate_count_total": sum(
                outcome["candidate_count"] for outcome in outcomes
            ),
            "candidate_count_mean": (
                round(sum(outcome["candidate_count"] for outcome in outcomes) / len(records), 3)
                if records
                else None
            ),
            "top_k_result_count_total": sum(
                outcome["returned_count"] for outcome in outcomes
            ),
            "failure_case_ids": failure_ids,
            "non_first_relevant_case_ids": non_first_ids,
        }
    return aggregate


def _build_report(
    *,
    fixture: JsonObject,
    cases: list[JsonObject],
    results: dict[str, JsonObject],
    scopes: dict[str, ScopeContext],
    scope_id_by_case: dict[str, str],
    catalog: RuntimeCatalog,
    asset_hash: str,
) -> JsonObject:
    groups: dict[str, list[JsonObject]] = {}
    for case in cases:
        scope_id = scope_id_by_case[case["id"]]
        groups.setdefault(scope_id, []).append(results[case["id"]])

    group_report: JsonObject = {}
    for scope_id, records in groups.items():
        first = records[0]
        group_report[scope_id] = {
            "scope": first["scope"],
            "owner": first["owner"],
            "owners": first["owners"],
            "member": first.get("member", False),
            "case_count": len(records),
            "positive_case_count": sum(bool(record["expected_refs"]) for record in records),
            "negative_case_count": sum(not record["expected_refs"] for record in records),
            "top_k_values": sorted({record["top_k"] for record in records}),
            "visible_candidate_count": len(scopes[scope_id].view.surface.by_qualified_id),
            "case_ids": [record["id"] for record in records],
            "metrics": _aggregate(records),
        }

    entries = catalog.list_skill_entries()
    return {
        "schema_version": 1,
        "generated_at": datetime.now(UTC).isoformat(),
        "fixture": str(FIXTURE_PATH),
        "asset_root": str(ASSET_ROOT),
        "authoring_asset_sha256": fixture["authoring_asset_sha256"],
        "actual_asset_sha256": asset_hash,
        "asset_hash_matches": asset_hash == fixture["authoring_asset_sha256"],
        "catalog": {
            "runtime_entries": len(entries),
            "base_entries": sum(entry.expert_name is None for entry in entries),
            "expert_entries": sum(entry.expert_name is not None for entry in entries),
            "cross_package_duplicate_bare_names": _cross_package_duplicate_bare_name_count(
                entries
            ),
            "projection_sha256": _catalog_fingerprint(entries),
        },
        "strategy_semantics": {
            "old_zh_single": (
                "Current SkillDiscoveryRuntime.search(query_zh): Chinese single-query "
                "baseline over the current qid-complete surface; this is not a replay "
                "of the former by_name-only candidate bug."
            ),
            "en_single": "Current search(query_en) over the same surface.",
            "bilingual_rrf": "Current search_bilingual(query_zh, query_en) with RRF.",
        },
        "metric_semantics": fixture["metric_contract"],
        "groups": group_report,
        "smoke_top5": {
            case_id: {
                strategy: results[case_id]["strategies"][strategy]["success_at_top_k"]
                for strategy in STRATEGIES
            }
            for case_id in SMOKE_TARGET_IDS
        },
        "cases": list(results.values()),
    }


def _print_failure(record: JsonObject, strategy: str) -> None:
    outcome = record["strategies"][strategy]
    if record["expected_refs"] and outcome["success_at_top_k"]:
        return
    if not record["expected_refs"] and not outcome["top_k_refs"]:
        return
    actual_refs = outcome["top_k_refs"]
    if outcome["fallback"]:
        actual_refs = outcome["fallback_refs"]
    print(
        "  FAIL "
        f"{record['id']} expected={json.dumps(record['expected_refs'], ensure_ascii=False)} "
        f"actual={json.dumps(actual_refs, ensure_ascii=False)} "
        f"first_rank={outcome['first_relevant_rank']} "
        f"candidates={outcome['candidate_count']} "
        f"fallback={outcome['fallback']} "
        f"wrong={json.dumps(outcome['wrong_candidate_refs'], ensure_ascii=False)}"
    )


def write_golden_report(report: JsonObject, path: Path = REPORT_PATH) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)
    return path


def run_golden_evaluation(*, report_path: Path = REPORT_PATH) -> GoldenRun:
    """Evaluate the frozen real catalog and write the report without asserting quality."""
    fixture = _load_fixture()
    cases = list(fixture["cases"])
    result = asyncio.run(_load_real_assets())
    if result.errors:
        raise RuntimeError(f"Real expert asset loading failed: {result.errors}")
    catalog = _build_catalog(result)
    runtime = SkillDiscoveryRuntime(capability_catalog=catalog)
    allowlists = _lead_allowlists(result)

    scopes: dict[str, ScopeContext] = {}
    scope_id_by_case: dict[str, str] = {}
    for case in cases:
        scope_id = _scope_id(case)
        scope_id_by_case[case["id"]] = scope_id
        if scope_id not in scopes:
            scope = _make_scope(case, allowlists=allowlists)
            view = derive_skill_view(scope, catalog.list_skill_entries())
            scopes[scope_id] = ScopeContext(scope_id=scope_id, scope=scope, view=view)

    results: dict[str, JsonObject] = {}
    for case in cases:
        scope_id = scope_id_by_case[case["id"]]
        view = scopes[scope_id].view
        strategy_results = {
            strategy: _evaluate_strategy(
                runtime,
                strategy=strategy,
                case=case,
                view=view,
            )
            for strategy in STRATEGIES
        }
        results[case["id"]] = {
            **case,
            "scope_id": scope_id,
            "strategies": strategy_results,
        }

    report = _build_report(
        fixture=fixture,
        cases=cases,
        results=results,
        scopes=scopes,
        scope_id_by_case=scope_id_by_case,
        catalog=catalog,
        asset_hash=_asset_tree_hash(),
    )
    write_golden_report(report, report_path)
    return GoldenRun(
        fixture=fixture,
        cases=cases,
        results=results,
        scopes=scopes,
        scope_id_by_case=scope_id_by_case,
        report=report,
    )


def _print_report(results: dict[str, JsonObject], report: JsonObject) -> None:
    print(f"\nDiscovery golden report: {REPORT_PATH}")
    print(
        f"asset_sha256={report['actual_asset_sha256']} "
        f"matches_authoring={report['asset_hash_matches']} "
        f"catalog={json.dumps(report['catalog'], ensure_ascii=False)}"
    )
    for scope_id, group in report["groups"].items():
        print(
            f"\nSCOPE {scope_id} cases={group['case_count']} "
            f"visible={group['visible_candidate_count']} top_k={group['top_k_values']}"
        )
        for strategy in STRATEGIES:
            metrics = group["metrics"][strategy]
            print(
                f"  {strategy}: "
                f"Success@top_k={metrics['success_at_top_k']} "
                f"({metrics['success_numerator']}/{metrics['success_denominator']}) "
                f"MRR@top_k={metrics['mrr_at_top_k']} "
                f"wrong={metrics['wrong_candidate_count']} "
                f"neg_false_pos={metrics['negative_false_positive_count']} "
                f"fallback={metrics['fallback_count']}/{metrics['fallback_denominator']} "
                f"({metrics['fallback_rate']}) "
                f"duplicate={metrics['duplicate_case_count']}/{metrics['case_count']} "
                f"candidates_total={metrics['candidate_count_total']} "
                f"candidates_mean={metrics['candidate_count_mean']}"
            )
            for case_id in group["case_ids"]:
                _print_failure(results[case_id], strategy)


@pytest.fixture(scope="module")
def golden_run() -> GoldenRun:
    run = run_golden_evaluation()
    _print_report(run.results, run.report)
    return run


def test_fixture_structure_and_required_coverage(golden_run: GoldenRun) -> None:
    cases = golden_run.cases
    ids = [case["id"] for case in cases]
    assert len(ids) == len(set(ids))
    assert len(cases) >= 30
    assert sum(bool(case["expected_refs"]) for case in cases) >= 30

    required_fields = {
        "id",
        "scope",
        "owners",
        "owner",
        "query_zh",
        "query_en",
        "expected_refs",
        "top_k",
        "category",
    }
    for case in cases:
        case_id = case["id"]
        assert required_fields <= case.keys(), case_id
        assert case["query_zh"].strip(), case_id
        assert case["query_en"].strip(), case_id
        assert isinstance(case["owners"], list), case_id
        assert len(case["owners"]) == len(set(case["owners"])), case_id
        assert case["top_k"] > 0, case_id
        assert case["scope"] in {"base", "expert", "selected_experts"}, case_id
        assert len(case["expected_refs"]) == len(set(case["expected_refs"])), case_id
        if case["scope"] == "base":
            assert case["owner"] is None, case_id
            assert case["owners"] == [], case_id
            assert all(":" not in ref for ref in case["expected_refs"]), case_id
        else:
            assert case["owner"] in case["owners"], case_id

    categories = {case["category"] for case in cases}
    assert {
        "explicit_task",
        "cross_package_same_name",
        "exact_qualified_id",
        "zero_result",
        "meaningless",
        "prompt_injection",
        "mixed_language",
        "broad_query",
        "broad_single_word",
    } <= categories
    assert set(golden_run.fixture["smoke_targets"]) == set(SMOKE_TARGET_IDS)
    for case_id, expected_ref in golden_run.fixture["smoke_targets"].items():
        case = next(item for item in cases if item["id"] == case_id)
        assert case["top_k"] == 5
        assert expected_ref in case["expected_refs"]


def test_every_expected_qid_exists_and_resolves_in_declared_scope(
    golden_run: GoldenRun,
) -> None:
    entries = golden_run.report["catalog"]
    assert entries["runtime_entries"] == golden_run.fixture["authoring_catalog"][
        "runtime_catalog_entries"
    ]
    assert entries["base_entries"] == golden_run.fixture["authoring_catalog"]["base_skills"]
    assert entries["expert_entries"] == golden_run.fixture["authoring_catalog"][
        "expert_skills"
    ]
    assert entries["cross_package_duplicate_bare_names"] == golden_run.fixture[
        "authoring_catalog"
    ]["cross_package_duplicate_bare_names"]

    for case in golden_run.cases:
        scope_id = golden_run.scope_id_by_case[case["id"]]
        context = golden_run.scopes[scope_id]
        visible_refs = set(context.view.surface.by_qualified_id)
        for ref in case["expected_refs"]:
            manifest, error = resolve_designated_in_scope(context.view, ref)
            assert manifest is not None, f"{case['id']}: {ref}: {error}"
            assert ref in visible_refs, f"{case['id']}: {ref} absent from {scope_id}"
            expected_owner = ref.partition(":")[0] if ":" in ref else None
            if case["scope"] == "expert":
                assert expected_owner == case["owner"], case["id"]
            if expected_owner is not None:
                assert expected_owner in case["owners"], case["id"]

        for ref in case.get("must_not_match", []):
            manifest, _error = resolve_designated_in_scope(context.view, ref)
            assert manifest is None, f"{case['id']}: out-of-scope ref became resolvable: {ref}"
            assert ref not in visible_refs, case["id"]


def test_frozen_asset_tree_has_not_drifted(golden_run: GoldenRun) -> None:
    assert golden_run.report["actual_asset_sha256"] == golden_run.fixture[
        "authoring_asset_sha256"
    ], "SKILL.md tree changed; rescan expected qids and explicitly refresh the golden fixture"


def test_report_is_written_without_skipping_quality_cases(golden_run: GoldenRun) -> None:
    assert REPORT_PATH.is_file()
    saved = json.loads(REPORT_PATH.read_text(encoding="utf-8"))
    assert saved["actual_asset_sha256"] == golden_run.report["actual_asset_sha256"]
    assert len(saved["cases"]) == len(golden_run.cases)
    assert set(saved["groups"]) == set(golden_run.scopes)
    assert all(
        "old_zh_single" in group["metrics"] and "en_single" in group["metrics"]
        for group in saved["groups"].values()
    )
    assert all("bilingual_rrf" in group["metrics"] for group in saved["groups"].values())


@pytest.mark.parametrize("case_id", SMOKE_TARGET_IDS)
def test_five_smoke_targets_bilingual_top5(
    golden_run: GoldenRun,
    case_id: str,
) -> None:
    case = golden_run.results[case_id]
    outcome = case["strategies"]["bilingual_rrf"]
    actual_refs = outcome["top_k_refs"]
    if outcome["fallback"]:
        actual_refs = outcome["fallback_refs"]
    assert outcome["success_at_top_k"], (
        f"{case_id}: expected one of {case['expected_refs']} in Top5; "
        f"actual={actual_refs}; first_relevant_rank={outcome['first_relevant_rank']}; "
        f"candidate_count={outcome['candidate_count']}; fallback={outcome['fallback']}"
    )
