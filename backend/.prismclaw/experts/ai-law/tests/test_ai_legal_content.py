"""Static regressions for AI triage facts and citations; no network/model."""

from __future__ import annotations

import unittest
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
SOURCE_TABLE = PACKAGE_ROOT / "references" / "verified-legal-sources.md"
TRIAGE = (
    PACKAGE_ROOT
    / "skills"
    / "ai-law-playbook"
    / "references"
    / "commands"
    / "use-case-triage.md"
)
VENDOR = (
    PACKAGE_ROOT
    / "skills"
    / "ai-law-playbook"
    / "references"
    / "commands"
    / "vendor-ai-review.md"
)


def skill_text() -> str:
    return "\n".join(
        path.read_text(encoding="utf-8")
        for path in (PACKAGE_ROOT / "skills").rglob("*.md")
    )


class AiLegalContentRegressionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.sources = SOURCE_TABLE.read_text(encoding="utf-8")
        self.triage = TRIAGE.read_text(encoding="utf-8")
        self.vendor = VENDOR.read_text(encoding="utf-8")
        self.skills = skill_text()

    def test_pipl_source_and_safe_penalty_table(self) -> None:
        self.assertIn("t20210820_313088.html", self.sources)
        self.assertIn("PIPL-66-2", self.sources)
        self.assertIn("五千万元以下或者上一年度营业额百分之五以下", self.sources)
        self.assertIn("十万元以上一百万元以下", self.sources)

    def test_triage_has_traceable_internal_l1_l4_rules(self) -> None:
        for level in ("L1 常规", "L2 加强", "L3 高关注", "L4 阻断/重设计"):
            self.assertIn(level, self.triage)
        self.assertIn("内部审查优先级", self.triage)
        self.assertIn("不是法定风险等级、备案门槛、处罚档位", self.triage)
        self.assertIn("命中事实与理由", self.triage)
        self.assertIn("升级/降级条件", self.triage)
        self.assertIn("不得仅因“缺少 DPA、未告知、可能用于改进”就直接定 L4", self.triage)

    def test_fact_downgrades_are_explicitly_forbidden(self) -> None:
        self.assertIn("“未单独告知”只证明特定告知缺口，不等于“未取得任何同意”", self.triage)
        self.assertIn(
            "“可能用于模型改进”是或然用途线索，不等于“合同保留改进权”或“已经用于训练”",
            self.triage,
        )
        self.assertIn("不得升级为“未取得任何同意”“保留用于改进的权利”", self.skills)
        self.assertNotIn("供应商保留用于模型改进的权利", self.skills)

    def test_legal_status_column_and_unverified_marker(self) -> None:
        self.assertIn("| 法规 | 是否触发 | 核心义务 | 法源状态 |", self.triage)
        self.assertIn("[已核验来源 ID / 待核验]", self.triage)
        self.assertIn("未核验的专项法规条号、罚则、标准号、备案阈值和日期", self.skills)
        self.assertIn("当次实际检索并记录官方 URL/条款定位", self.skills)

    def test_vendor_roles_and_conditional_liability(self) -> None:
        self.assertIn("受托方、独立处理者、共同处理者还是分包方", self.vendor)
        self.assertIn("供应商泄露不当然产生连带责任", self.vendor)
        self.assertIn("合同未约定不等于供应商实际实施了某行为", self.vendor)


if __name__ == "__main__":
    unittest.main()
