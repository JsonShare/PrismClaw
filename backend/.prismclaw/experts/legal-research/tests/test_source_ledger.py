"""Offline contract tests for the single legal claim/receipt ledger.

All authorities, hashes, mappings and deliveries are synthetic.  These tests
prove mechanical rejection/binding behavior, never legal relevance or effect.
"""

from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
EXPERTS_ROOT = PACKAGE_ROOT.parent
SCRIPT = PACKAGE_ROOT / "skills" / "legal-claim-verification" / "scripts" / "source_ledger.py"
FIXTURES = PACKAGE_ROOT / "tests" / "fixtures"
FIXTURE = FIXTURES / "valid-ledger.json"
RECEIPTS = FIXTURES / "receipt-export.json"
RECEIPT_MAP = FIXTURES / "receipt-map.json"
DELIVERY = FIXTURES / "valid-delivery.md"

SPEC = importlib.util.spec_from_file_location("source_ledger", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
ledger_module = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ledger_module)


def load_json(path: Path = FIXTURE) -> dict:
    return copy.deepcopy(json.loads(path.read_text(encoding="utf-8")))


def valid_data() -> dict:
    return load_json()


def valid_receipts() -> dict:
    return load_json(RECEIPTS)


def valid_map() -> dict:
    return load_json(RECEIPT_MAP)


def actual_delivery_hash() -> str:
    return hashlib.sha256(DELIVERY.read_bytes()).hexdigest()


class SourceLedgerTests(unittest.TestCase):
    def validate(
        self,
        data: dict | None = None,
        *,
        receipts: dict | None = None,
        receipt_map: dict | None = None,
        research: bool = True,
        delivery_hash: str | None = None,
        use_delivery_hash: bool = True,
    ) -> dict:
        return ledger_module.validate_ledger(
            valid_data() if data is None else data,
            receipt_export=valid_receipts() if receipts is None else receipts,
            receipt_map_export=valid_map() if receipt_map is None else receipt_map,
            research=research,
            actual_delivery_sha256=(
                actual_delivery_hash()
                if use_delivery_hash and delivery_hash is None
                else delivery_hash
            ),
        )

    def assert_error(self, result: dict, *codes: str) -> None:
        self.assertFalse(result["ok"], result["errors"])
        actual = {item["code"] for item in result["errors"]}
        for code in codes:
            self.assertIn(code, actual)

    def assert_ok(self, result: dict) -> None:
        self.assertTrue(result["ok"], result["errors"])

    def test_research_rejects_empty_sources_or_claims_but_allows_disclosed_unknowns(self) -> None:
        for field, code in (
            ("sources", "research_sources_required"),
            ("claims", "research_claims_required"),
        ):
            with self.subTest(field=field):
                data = valid_data()
                data[field] = []
                self.assert_error(self.validate(data), code)

    def test_non_string_enum_is_validation_error_not_type_error(self) -> None:
        for field in ("claim_type", "support_status"):
            with self.subTest(field=field):
                data = valid_data()
                data["claims"][0][field] = []
                result = self.validate(data)
                self.assertFalse(result["ok"])
                self.assertIn(f"invalid_{field}", {e["code"] for e in result["errors"]})

    def test_valid_provision_receipt_map_delivery_and_wording(self) -> None:
        result = self.validate()
        self.assert_ok(result)
        self.assertEqual(result["summary"]["sources"], 1)
        self.assertEqual(result["summary"]["claims"], 1)
        self.assertEqual(result["claims"][0]["effective_support_status"], "supported")
        self.assertIn("不会自动阻止根运行标记 complete_verified", result["scope"])

    def test_tr71_no_receipt_for_source_001_cannot_be_supported(self) -> None:
        receipts = valid_receipts()
        receipts["receipts"] = []
        receipt_map = valid_map()
        receipt_map["source_id_to_receipt_id"] = {}
        result = self.validate(receipts=receipts, receipt_map=receipt_map)
        self.assert_error(result, "missing_receipt_map", "determinate_status_not_supported")

    def test_tr71_mapping_to_nonexistent_or_forged_receipt_fails(self) -> None:
        receipt_map = valid_map()
        receipt_map["source_id_to_receipt_id"]["source-001"] = "forged-receipt"
        result = self.validate(receipt_map=receipt_map)
        self.assert_error(result, "receipt_not_found", "determinate_status_not_supported")

    def test_tr71_search_summary_cannot_support(self) -> None:
        for scope in ("search_result_rows", "metadata_only", "citation_location_only"):
            with self.subTest(scope=scope):
                receipts = valid_receipts()
                receipts["receipts"][0]["access_scope"] = scope
                result = self.validate(receipts=receipts)
                self.assert_error(result, "access_scope_not_allowed")

    def test_tr71_403_failed_attempt_has_no_success_receipt(self) -> None:
        data = valid_data()
        data["failed_attempts"] = [
            {"source_or_tool": "synthetic-source-001", "status": "403", "reason": "forbidden"}
        ]
        receipts = valid_receipts()
        receipts["receipts"] = []
        result = self.validate(data, receipts=receipts)
        self.assert_error(result, "receipt_not_found")

    def test_tr71_unrelated_full_text_cannot_support(self) -> None:
        for relevance in ("unrelated", "indirect", "unknown"):
            with self.subTest(relevance=relevance):
                data = valid_data()
                data["claims"][0]["source_refs"][0]["relevance_status"] = relevance
                receipts = valid_receipts()
                receipts["receipts"][0]["access_scope"] = "full_text"
                result = self.validate(data, receipts=receipts)
                self.assert_error(result, "relevance_not_direct")

    def test_contradicted_and_mixed_have_the_same_receipt_requirements(self) -> None:
        for status in ("contradicted", "mixed"):
            with self.subTest(status=status):
                data = valid_data()
                data["claims"][0]["support_status"] = status
                self.assert_ok(self.validate(data))
                receipts = valid_receipts()
                receipts["receipts"] = []
                self.assert_error(
                    self.validate(data, receipts=receipts),
                    "receipt_not_found",
                    "determinate_status_not_supported",
                )

    def test_unknown_without_receipt_is_a_disclosed_warning_not_support(self) -> None:
        data = valid_data()
        claim = data["claims"][0]
        claim.update(
            {
                "support_status": "unknown",
                "source_refs": [],
                "wording": {"status": "qualified"},
            }
        )
        result = self.validate(data)
        self.assert_ok(result)
        self.assertIn("claim_without_receipt", {w["code"] for w in result["warnings"]})
        self.assertIn("unknown_claim_disclosure", {w["code"] for w in result["warnings"]})
        self.assertEqual(result["claims"][0]["effective_support_status"], "unknown")

    def test_tr72_no_receipt_but_supported_fails(self) -> None:
        data = valid_data()
        data["claims"][0]["source_refs"] = []
        result = self.validate(data)
        self.assert_error(result, "missing_claim_source_refs", "determinate_status_not_supported")

    def test_tr72_unknown_with_verified_or_authority_confirmed_wording_fails(self) -> None:
        for claim_type in ("assumption", "inference", "user_assertion"):
            for wording_status in ("verified", "authority_confirmed", "categorical"):
                with self.subTest(claim_type=claim_type, wording=wording_status):
                    data = valid_data()
                    claim = data["claims"][0]
                    claim["claim_type"] = claim_type
                    claim["support_status"] = "unknown"
                    claim["source_refs"] = []
                    claim["wording"] = {"status": wording_status}
                    result = self.validate(data)
                    self.assert_error(result, "unverified_certain_wording")

    def test_unknown_without_structured_wording_fails(self) -> None:
        data = valid_data()
        claim = data["claims"][0]
        claim["support_status"] = "unknown"
        claim["source_refs"] = []
        claim.pop("wording")
        result = self.validate(data)
        self.assert_error(result, "wording_status_required")

    def test_tr72_plain_consultation_contract_does_not_invoke_ledger(self) -> None:
        research_agent = (PACKAGE_ROOT / "agents" / "legal-research.md").read_text(encoding="utf-8")
        self.assertIn("普通咨询不建立台账、不调用该脚本", research_agent)
        team_package = EXPERTS_ROOT / ("legal" + "-team")
        team_agent = (team_package / "agents" / "research-counsel.md").read_text(encoding="utf-8")
        self.assertIn("普通咨询不调用该脚本", team_agent)

    def test_assumption_qualified_is_allowed_but_not_supported_by_receipt(self) -> None:
        data = valid_data()
        claim = data["claims"][0]
        claim.update(
            {
                "claim_type": "assumption",
                "support_status": "unknown",
                "source_refs": [],
                "wording": {"status": "qualified"},
            }
        )
        self.assert_ok(self.validate(data))

    def test_missing_delivery_locator_and_hash_mismatch_fail(self) -> None:
        data = valid_data()
        data["claims"][0]["delivery_locator"] = "  "
        self.assert_error(self.validate(data), "invalid_field", "determinate_status_not_supported")

        data = valid_data()
        data["delivery_sha256"] = "sha256:" + "0" * 64
        self.assert_error(self.validate(data), "delivery_hash_mismatch")

    def test_research_requires_receipts_map_and_actual_delivery(self) -> None:
        result = ledger_module.validate_ledger(valid_data(), research=True)
        self.assert_error(
            result,
            "research_receipts_required",
            "research_receipt_map_required",
            "research_delivery_required",
        )

    def test_receipt_and_map_must_match_this_run(self) -> None:
        receipts = valid_receipts()
        receipts["receipts"][0]["run_id"] = "other-run"
        self.assert_error(self.validate(receipts=receipts), "receipt_run_mismatch")

        receipt_map = valid_map()
        receipt_map["run_id"] = "other-run"
        self.assert_error(self.validate(receipt_map=receipt_map), "receipt_map_run_mismatch")

    def test_missing_response_hash_and_bad_reference_fail(self) -> None:
        receipts = valid_receipts()
        receipts["receipts"][0].pop("response_sha256")
        self.assert_error(self.validate(receipts=receipts), "missing_response_hash")

        data = valid_data()
        data["claims"][0]["source_refs"][0]["locator"] = ""
        self.assert_error(self.validate(data), "missing_reference_locator")

        data = valid_data()
        data["claims"][0]["source_refs"][0]["source_id"] = "source-999"
        self.assert_error(self.validate(data), "unknown_source_reference")

    def test_model_cannot_self_report_receipt_or_tool_call_id(self) -> None:
        for location in ("source", "claim", "ref"):
            for forbidden_field in ("receipt_id", "tool_call_id"):
                with self.subTest(location=location, field=forbidden_field):
                    data = valid_data()
                    target = {
                        "source": data["sources"][0],
                        "claim": data["claims"][0],
                        "ref": data["claims"][0]["source_refs"][0],
                    }[location]
                    target[forbidden_field] = "model-self-reported-id"
                    result = self.validate(data)
                    self.assert_error(result, "unexpected_field")

    def test_receipt_map_requires_unique_method_and_human_review_flag(self) -> None:
        for field, value, code in (
            ("match_method", "model_asserted", "invalid_receipt_map_method"),
            ("requires_human_review", False, "invalid_receipt_map_review"),
        ):
            with self.subTest(field=field):
                receipt_map = valid_map()
                receipt_map[field] = value
                self.assert_error(self.validate(receipt_map=receipt_map), code)

    def test_tr73_legacy_aliases_are_rejected_not_read(self) -> None:
        mutations = (
            ("sourceId", "id"),
            ("source_id", "id"),
            ("fullText", None),
            ("full_text", None),
            ("claimText", "text"),
            ("claim", "text"),
            ("sourceIds", "source_refs"),
            ("claimId", "id"),
        )
        for alias, canonical in mutations:
            with self.subTest(alias=alias):
                data = valid_data()
                if alias in {"sourceId", "source_id", "fullText", "full_text"}:
                    target = data["sources"][0]
                elif alias == "claimId":
                    target = data["claims"][0]
                else:
                    target = data["claims"][0]
                if canonical is not None:
                    target.pop(canonical, None)
                target[alias] = "synthetic-legacy-value"
                result = self.validate(data)
                self.assert_error(result, "unexpected_field")

    def test_tr73_one_script_and_no_legal_team_duplicate(self) -> None:
        scripts = sorted(
            EXPERTS_ROOT.glob("legal-*/skills/legal-claim-verification/scripts/source_ledger.py")
        )
        self.assertEqual(scripts, [SCRIPT])
        team_package = EXPERTS_ROOT / ("legal" + "-team")
        self.assertFalse((team_package / "tests" / "test_source_ledger.py").exists())
        self.assertFalse(
            (team_package / "skills" / "legal-claim-verification" / "scripts").exists()
        )
        team_skill = (team_package / "skills" / "legal-claim-verification" / "SKILL.md").read_text(
            encoding="utf-8"
        )
        self.assertIn("LEDGER_SCRIPT", team_skill)
        self.assertIn("唯一", team_skill)


class SourceLedgerCliTests(unittest.TestCase):
    def run_cli(
        self, ledger_path: Path, output_path: Path, *extra: str
    ) -> subprocess.CompletedProcess:
        return subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                str(ledger_path),
                "--receipts",
                str(RECEIPTS),
                "--receipt-map",
                str(RECEIPT_MAP),
                "--delivery",
                str(DELIVERY),
                "--research",
                "--output",
                str(output_path),
                *extra,
            ],
            cwd=PACKAGE_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_cli_success_and_failure_exit_codes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            success_input = tmp_path / "success.json"
            success_output = tmp_path / "success-result.json"
            success_input.write_text(FIXTURE.read_text(encoding="utf-8"), encoding="utf-8")
            success = self.run_cli(success_input, success_output)
            self.assertEqual(success.returncode, 0, success.stderr)
            payload = json.loads(success_output.read_text(encoding="utf-8"))
            self.assertTrue(payload["ok"])
            self.assertTrue(payload["delivery"]["hash_checked"])

            bad = valid_data()
            bad["claims"][0]["source_refs"][0]["relevance_status"] = "unrelated"
            failure_input = tmp_path / "failure.json"
            failure_output = tmp_path / "failure-result.json"
            failure_input.write_text(json.dumps(bad, ensure_ascii=False), encoding="utf-8")
            failure = self.run_cli(failure_input, failure_output)
            self.assertEqual(failure.returncode, 1, failure.stderr)
            self.assertFalse(json.loads(failure_output.read_text(encoding="utf-8"))["ok"])

    def test_cli_malformed_json_returns_two(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            bad_input = tmp_path / "malformed.json"
            bad_output = tmp_path / "malformed-result.json"
            bad_input.write_text("{not-json", encoding="utf-8")
            result = self.run_cli(bad_input, bad_output)
            self.assertEqual(result.returncode, 2)
            self.assertFalse(json.loads(bad_output.read_text(encoding="utf-8"))["ok"])


if __name__ == "__main__":
    unittest.main()
