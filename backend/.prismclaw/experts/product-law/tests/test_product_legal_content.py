"""Static regressions for verified legal content; no network or model calls."""

from __future__ import annotations

import unittest
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
SOURCE_TABLE = PACKAGE_ROOT / "references" / "verified-legal-sources.md"


def skill_text() -> str:
    return "\n".join(
        path.read_text(encoding="utf-8")
        for path in (PACKAGE_ROOT / "skills").rglob("*.md")
    )


class LegalContentRegressionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.sources = SOURCE_TABLE.read_text(encoding="utf-8")
        self.skills = skill_text()
        self.all_text = self.sources + "\n" + self.skills

    def test_pipl_66_verified_ranges_and_official_url(self) -> None:
        self.assertIn("t20210820_313088.html", self.sources)
        self.assertIn("PIPL-66-2", self.sources)
        self.assertIn("五千万元以下或者上一年度营业额百分之五以下", self.sources)
        self.assertIn("十万元以上一百万元以下", self.sources)
        self.assertIn("一百万元以下", self.sources)
        self.assertIn("一万元以上十万元以下", self.sources)

    def test_wrong_penalty_numbers_do_not_reenter_guidance(self) -> None:
        forbidden = (
            "100-500万元",
            "100–500万元",
            "100—500万元",
            "100万-500万元",
            "100万–500万元",
            "1-10万元",
            "1–10万元",
            "1—10万元",
        )
        for phrase in forbidden:
            with self.subTest(phrase=phrase):
                self.assertNotIn(phrase, self.all_text)

    def test_jrt_0171_mapping_is_correct_and_has_official_sources(self) -> None:
        self.assertIn("JR/T 0171—2020", self.sources)
        self.assertIn("《**个人金融信息保护技术规范**》", self.sources)
        self.assertIn(
            "stdHBDetailed?id=A0A45D2A7FA961F3E05397BE0A0A7758", self.sources
        )
        self.assertIn("bzId=1856", self.sources)
        self.assertNotIn("人脸识别信息安全规范", self.all_text)

    def test_overcertain_invalidity_and_supplier_joint_liability_are_conditioned(
        self,
    ) -> None:
        self.assertIn("缺少单独同意不直接推出", self.skills)
        self.assertIn("供应商泄露不当然", self.skills)
        self.assertIn("共同处理", self.skills)
        self.assertIn("PIPL-69", self.skills)

        affirmative_snippets = (
            "**后果**：处理行为自始无效",
            "若第三方发生数据泄露，数据处理者承担**连带责任**",
            "未取得用户“单独同意”即收集。\n- **后果**：处理行为自始无效",
        )
        for snippet in affirmative_snippets:
            with self.subTest(snippet=snippet):
                self.assertNotIn(snippet, self.skills)

    def test_unverified_claims_and_fact_preservation_are_required(self) -> None:
        self.assertIn("均为 `[待核验]`", self.skills)
        self.assertIn("未单独告知", self.skills)
        self.assertIn("不等于“未取得任何同意”", self.skills)
        self.assertIn("预计涉及", self.skills)


if __name__ == "__main__":
    unittest.main()
