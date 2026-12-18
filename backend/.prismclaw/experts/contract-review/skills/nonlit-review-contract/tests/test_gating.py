"""合同审查技能的门禁契约（资产自有测试）。

守两条不可妥协的门禁：
1. 没有合同正文/附件时不激活本技能；
2. 不指定审查立场就不执行。

本测试随技能走——技能改名/搬目录仍然成立（路径从 __file__ 动态派生）。
"""
from __future__ import annotations

import re
from pathlib import Path

SKILL_MD = Path(__file__).resolve().parent.parent / "SKILL.md"


def test_no_source_text_gating_is_declared() -> None:
    text = SKILL_MD.read_text(encoding="utf-8")
    assert re.search(r"没有合同正文.{0,12}不激活", text), (
        "缺少『无合同正文不激活』门禁声明"
    )


def test_no_stance_gating_is_declared() -> None:
    text = SKILL_MD.read_text(encoding="utf-8")
    assert re.search(r"不指定立场就不执行", text), (
        "缺少『不指定立场不执行』门禁声明"
    )
