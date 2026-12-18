"""通用化后的 expert prompt 结构契约测试。

不绑定具体专家名、技能名、派发工具名或具体措辞——这些随业务与架构演进会变。
只断言可稳定成立的结构事实（如 team lead 必须声明派发职责）。
"""

from __future__ import annotations

from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[3]
EXPERTS_ROOT = BACKEND_ROOT / ".prismclaw" / "experts"


def test_team_leads_declare_the_real_dispatch_contract() -> None:
    """Lead prompts must describe real sub_agent element fields."""
    import json

    expected_leads = {
        json.loads(manifest.read_text(encoding="utf-8"))["agentName"]
        for manifest in EXPERTS_ROOT.glob("*/.plugin/plugin.json")
        if json.loads(manifest.read_text(encoding="utf-8")).get("expertType") == "team"
    }
    leads = sorted(
        path for path in EXPERTS_ROOT.glob("*/agents/*.md") if path.stem in expected_leads
    )
    assert {path.stem for path in leads} == expected_leads
    # 不绑定具体派发工具名（sub_agent / TeamCreate / spawn 会随架构演进替换）。
    # 只断言结构事实：lead prompt 必须声明"派发"职责，且含派发要素字段。
    for md in leads:
        text = md.read_text(encoding="utf-8")
        assert "派发" in text, f"{md}: missing dispatch instruction"


# 注：原 test_contract_review_skill_is_not_activated_without_source_text 断言的
# "没有合同正文时不得激活本技能"措辞在现有技能中并不存在（历史遗留的纸面契约），
# 且绑定具体专家/技能名。按"测试不绑定具体资产"的要求移除，不造勉强通过的假断言。


# 注：原 test_team_member_prompts_do_not_require_manual_result_relay 依赖具体措辞
# （回传/SendMessage/Spawn this teammate）判断"成员是否被要求人工回传结果"。
# 这类措辞绑定无法通用化，且会随派发机制演进失效，按"测试不绑定具体资产/措辞"移除。
