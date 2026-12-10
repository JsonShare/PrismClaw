from __future__ import annotations

import copy
import json
import sys
import unittest
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACKAGE / "scripts"))

from validate_handoff import validate_handoff  # noqa: E402
from validate_package import validate_package  # noqa: E402


class PackageContractTests(unittest.TestCase):
    def test_package_has_no_local_validation_errors(self) -> None:
        self.assertEqual(validate_package(PACKAGE), [])

    def test_manifest_exact_eight_seats(self) -> None:
        raw = json.loads((PACKAGE / ".plugin/plugin.json").read_text(encoding="utf-8"))
        self.assertEqual(raw["expertType"], "team")
        self.assertEqual(raw["agentName"], "dispute-lead")
        self.assertEqual(raw["teamInfo"]["leadAgent"], "dispute-lead")
        self.assertEqual(len(raw["teamInfo"]["memberAgents"]), 7)
        self.assertEqual(len(raw["members"]), 8)
        self.assertEqual(len(raw["agents"]), 8)
        self.assertEqual(
            set(raw["teamInfo"]["memberAgents"]) | {"dispute-lead"},
            {member["id"] for member in raw["members"]},
        )
        self.assertEqual(raw["profession"], raw["displayName"])
        self.assertEqual(len(raw["tags"]), 3)
        self.assertEqual(len(raw["quickPrompts"]), 3)
        for member in raw["members"]:
            self.assertTrue(member["displayName"]["zh"].endswith("专家"))

    def test_handoff_requires_all_core_arrays(self) -> None:
        template = {
            "schema_version": "1.0",
            "handoff_id": "H-TEST",
            "task_id": "T-TEST",
            "from_agent": "dispute-lead",
            "to_agent": "evidence-counsel",
            "status": "in_progress",
            "task_goal": "review evidence",
            "workflow": "standard",
            "stage": "evidence",
            "confirmed_facts": [],
            "assumptions": [],
            "missing_facts_or_files": [],
            "issues": [],
            "claims": [],
            "evidence": [],
            "sources": [],
            "analysis": [],
            "risks": [],
            "options": [],
            "actions": [],
            "unverified_items": [],
            "attorney_review_items": [],
            "conflicts_or_disagreements": [],
            "next_stage_questions": [],
            "execution": {
                "member_status": "not_run",
                "retrieval_status": "not_attempted",
                "retry_count": 0,
            },
        }
        self.assertEqual(validate_handoff(template), [])
        broken = copy.deepcopy(template)
        broken["confirmed_facts"] = "not-an-array"
        broken["execution"]["retry_count"] = -1
        errors = validate_handoff(broken)
        self.assertTrue(any(item["path"] == "$.confirmed_facts" for item in errors))
        self.assertTrue(any("retry_count" in item["path"] for item in errors))

    def test_unsourced_claim_must_be_explicitly_unverified(self) -> None:
        handoff = {
            "schema_version": "1.0",
            "handoff_id": "H-CLAIM",
            "task_id": "T-CLAIM",
            "from_agent": "research-counsel",
            "to_agent": "dispute-lead",
            "status": "partial",
            "task_goal": "research",
            "workflow": "standard",
            "stage": "research",
            "confirmed_facts": [],
            "assumptions": [],
            "missing_facts_or_files": [],
            "issues": [],
            "claims": [{"claim_id": "C1", "text": "a legal rule", "source_ids": []}],
            "evidence": [],
            "sources": [],
            "analysis": [],
            "risks": [],
            "options": [],
            "actions": [],
            "unverified_items": [],
            "attorney_review_items": [],
            "conflicts_or_disagreements": [],
            "next_stage_questions": [],
            "execution": {
                "member_status": "completed",
                "retrieval_status": "unavailable",
                "retry_count": 1,
            },
        }
        self.assertTrue(validate_handoff(handoff))
        handoff["claims"][0]["verification_status"] = "unverified"
        self.assertEqual(validate_handoff(handoff), [])

    def test_fixture_is_fictional_and_contains_core_dispute_records(self) -> None:
        fixture = PACKAGE / "tests/fixtures/hengyuan-supply"
        readme = (fixture / "README.md").read_text(encoding="utf-8")
        self.assertIn("虚构", readme)
        for name in (
            "01-supply-contract.md",
            "02-technical-appendix.md",
            "03-performance-ledger.md",
            "04-communications.md",
            "05-complaint-preservation-notice.md",
        ):
            self.assertTrue((fixture / name).is_file(), name)
        contract = (fixture / "01-supply-contract.md").read_text(encoding="utf-8")
        self.assertIn("仲裁", contract + readme + (fixture / "05-complaint-preservation-notice.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
