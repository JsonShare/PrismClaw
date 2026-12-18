"""PromptMode 四模式段集合矩阵（PR-3 单一真源）。

段集合、段序只按 `PromptMode` 判定（`resolve_prompt_mode` 派生），禁止回退到
工具名字符串探测。矩阵（含出现规则）：

| 段 | none | expert-member | expert-lead | subagent |
|---|---|---|---|---|
| role / principles / rich_output / data_safety | ✓ | ✓ | ✓ | ✓ |
| expert（`<expert_persona>`，有人格时） | — | ✓ | ✓ | — |
| delegation | ✓ | —（Q1 单专家禁委派） | ✓ | — |
| expert_discovery | ✓（目录非空） | — | — | — |
| workspace / tools / workspace_env / reference_sources | ✓ | ✓ | ✓ | ✓ |
| catalogs `<experts>` | ✓（目录非空） | — | ✓（仅列表） | — |
| catalogs `<skills>` | ✓ | —（P2-9） | ✓ | ✓ |
| catalogs `<subagents>` | ✓ | — | ✓ | — |
| bootstrap | ✓ | ✓ | ✓ | ✓ |

expert-member 的三个 catalogs 子块全略 → catalogs 段整段消失（0 噪声）。
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from prismclaw.engine.execution.query._catalog_builder import (
    _EXPERT_DISCOVERY_BODY,
    _build_expert_discovery,
)
from prismclaw.engine.execution.request._prompt_types import (
    AvailableSubagentEntry,
    MarketplaceSummary,
    PromptInputs,
)
from prismclaw.engine.execution.request.system_prompt import (
    build_frozen_prompt_sections,
    delegation_section,
    subagents_section,
)
from prismclaw.engine.experts.scope import (
    PromptMode,
    Scope,
    prompt_mode_from_session,
    resolve_prompt_mode,
)

_TOOLS = [
    ("read", "d"),
    ("bash", "d"),
    ("skill_search", "d"),
    ("sub_agent", "d"),
    ("subagent_control", "d"),
    ("recommend_experts", "d"),
    ("document.patch", "d"),
    ("todo_write", "d"),
]

_SUBAGENTS = (
    AvailableSubagentEntry("architect", "架构规划"),
    AvailableSubagentEntry("docket-watcher", "案卷监控", expert_name="legal"),
)

_SUMMARIES = (MarketplaceSummary(name="legal", display_zh="法律专家包", profession_zh="法律定位"),)


def _inputs(mode: PromptMode, *, persona: str | None = "专家人格") -> PromptInputs:
    # expert_discovery 无条件给文本：验证段级门控按 mode 裁决，而非按文本有无。
    return PromptInputs(
        session_id="sess-123",
        workspace_id="ws-456",
        agent_id="agent-1",
        prompt_mode=mode,
        identity="你是 PrismClaw。",
        preferences="- 语言：跟随用户",
        expert_persona=persona,
        expert_discovery=_EXPERT_DISCOVERY_BODY,
        tools=list(_TOOLS),
        project_skill_names=("code_review",),
        marketplace_summaries=_SUMMARIES,
        available_subagents=_SUBAGENTS,
        workspace_path="/tmp/ws",
    )


_EXPECTED_NAMES = {
    PromptMode.NONE: [
        "role",
        "principles",
        "rich_output",
        "data_safety",
        "delegation",
        "expert_discovery",
        "workspace",
        "tools",
        "workspace_env",
        "reference_sources",
        "catalogs",
        "bootstrap",
    ],
    PromptMode.EXPERT_MEMBER: [
        "role",
        "principles",
        "rich_output",
        "data_safety",
        "expert",
        "workspace",
        "tools",
        "workspace_env",
        "reference_sources",
        "bootstrap",
    ],
    PromptMode.EXPERT_LEAD: [
        "role",
        "principles",
        "rich_output",
        "data_safety",
        "expert",
        "delegation",
        "workspace",
        "tools",
        "workspace_env",
        "reference_sources",
        "catalogs",
        "bootstrap",
    ],
    PromptMode.SUBAGENT: [
        "role",
        "principles",
        "rich_output",
        "data_safety",
        "workspace",
        "tools",
        "workspace_env",
        "reference_sources",
        "catalogs",
        "bootstrap",
    ],
}


@pytest.mark.parametrize("mode", list(PromptMode))
def test_section_set_per_mode(mode: PromptMode) -> None:
    persona = "专家人格" if mode in (PromptMode.EXPERT_MEMBER, PromptMode.EXPERT_LEAD) else None
    sections = build_frozen_prompt_sections(_inputs(mode, persona=persona), bootstrap="项目约定")
    assert [s.name for s in sections] == _EXPECTED_NAMES[mode]


@pytest.mark.parametrize("mode", list(PromptMode))
def test_mode_rules_for_conditional_blocks(mode: PromptMode) -> None:
    """expert_discovery / experts / skills / delegation / subagents 的出现规则。"""
    persona = "专家人格" if mode in (PromptMode.EXPERT_MEMBER, PromptMode.EXPERT_LEAD) else None
    sections = build_frozen_prompt_sections(_inputs(mode, persona=persona), bootstrap="项目约定")
    by_name = {s.name: s.text for s in sections}

    # expert_discovery：仅 mode=none（且目录非空，上游 _build_expert_discovery 同口径）
    assert ("expert_discovery" in by_name) is (mode is PromptMode.NONE)
    # delegation / subagents：仅 none / expert-lead（Q1：member 禁委派；subagent 不委派）
    assert ("delegation" in by_name) is (mode in (PromptMode.NONE, PromptMode.EXPERT_LEAD))
    catalogs = by_name.get("catalogs", "")
    assert ("<subagents>" in catalogs) is (mode in (PromptMode.NONE, PromptMode.EXPERT_LEAD))
    # experts：none（推荐/委派）与 expert-lead（仅列表）；member / subagent 省略
    assert ("<experts>" in catalogs) is (mode in (PromptMode.NONE, PromptMode.EXPERT_LEAD))
    # skills：member 省略（P2-9）；其余模式维持现状
    assert ("<skills>" in catalogs) is (mode is not PromptMode.EXPERT_MEMBER)


def test_expert_member_catalogs_block_disappears_entirely() -> None:
    """expert-member 三个子块全略 → catalogs 段整段消失（0 噪声）。"""
    sections = build_frozen_prompt_sections(
        _inputs(PromptMode.EXPERT_MEMBER), bootstrap="项目约定"
    )
    assert "catalogs" not in {s.name for s in sections}


def test_expert_discovery_absent_without_directory() -> None:
    """mode=none 但目录空：expert_discovery 与 experts 双双静默。"""
    inputs = replace(_inputs(PromptMode.NONE), marketplace_summaries=(), expert_discovery="")
    assert _build_expert_discovery(mode=PromptMode.NONE, experts_present=False) == ""
    sections = build_frozen_prompt_sections(inputs, bootstrap="项目约定")
    names = {s.name for s in sections}
    assert "expert_discovery" not in names
    catalogs = next(s.text for s in sections if s.name == "catalogs")
    assert "<experts>" not in catalogs


def test_subagents_footer_follows_experts_block_existence() -> None:
    """footer 按块存在性拼接：`<experts>` 不存在时不引段名。"""
    with_experts = subagents_section(_inputs(PromptMode.NONE))
    assert with_experts is not None
    assert "名称逐字复制自 `<subagents>` 段或 `<experts>`；不要构造名称。" in with_experts

    without_experts = subagents_section(
        replace(_inputs(PromptMode.NONE), marketplace_summaries=())
    )
    assert without_experts is not None
    assert "名称逐字复制自 `<subagents>` 段；不要构造名称。" in without_experts
    assert "`<experts>`" not in without_experts


def test_subagent_control_line_is_tool_gated() -> None:
    """subagent_control.* 行按 `"subagent_control" in tools` 门控（P1-8 悬空指令）。"""
    with_control = delegation_section(_inputs(PromptMode.NONE))
    assert with_control is not None
    assert "subagent_control.send" in with_control

    no_control = delegation_section(
        replace(_inputs(PromptMode.NONE), tools=[t for t in _TOOLS if t[0] != "subagent_control"])
    )
    assert no_control is not None
    assert "subagent_control" not in no_control
    # 其余规则不受影响
    assert "已派发的任务不由主 Agent 重做" in no_control


def test_resolve_prompt_mode_derivation() -> None:
    """派生规则：team lead → expert-lead；单专家/团队成员 → expert-member；
    无专家主会话 → none；子代理 → subagent。"""
    assert resolve_prompt_mode(Scope(kind="none")) is PromptMode.NONE
    assert resolve_prompt_mode(Scope(kind="none"), subagent_depth=1) is PromptMode.SUBAGENT
    assert resolve_prompt_mode(None, subagent_depth=2) is PromptMode.SUBAGENT
    # 单专家会话（expert_type=agent）
    assert resolve_prompt_mode(Scope(kind="expert", expert_type="agent")) is PromptMode.EXPERT_MEMBER
    # 团队成员（member=True）
    assert (
        resolve_prompt_mode(Scope(kind="expert", expert_type="team", member=True))
        is PromptMode.EXPERT_MEMBER
    )
    # 团队 lead
    assert (
        resolve_prompt_mode(Scope(kind="expert", expert_type="team", member=False))
        is PromptMode.EXPERT_LEAD
    )
    # rejected 按未选专家落点（run 入口早退，提示词不渲染）
    assert resolve_prompt_mode(Scope(kind="rejected")) is PromptMode.NONE


def test_prompt_mode_from_session_matches_none_gate() -> None:
    """会话级降级入口：NONE ⟺ 未选专家 且 非子代理（与 Scope 派生逐例等价）。"""
    assert prompt_mode_from_session(None) is PromptMode.NONE
    assert prompt_mode_from_session(None, subagent_depth=1) is PromptMode.SUBAGENT
    assert prompt_mode_from_session("tcm-classics") is PromptMode.EXPERT_MEMBER
    assert prompt_mode_from_session("tcm-classics", subagent_depth=1) is PromptMode.EXPERT_MEMBER
