"""rich_output 段契约：位置、属性、体量与子代理约束。

锁定富输出契约的实施不变量：
- 段紧跟 principles 之后（stable 区连续性依赖该顺序）；
- critical + non-truncatable：壳段裁剪只从尾部整段丢，可剔段都在它之后，
  因此它天然免疫（不进裁剪候选）；
- 文案体量受限：完整 section（含 XML 标签）≤ 300 tokens；
- 子代理（不经 build_frozen_prefix）由 delegation 段约束不产出富内容。
"""

from __future__ import annotations

from prismclaw.engine.execution.request._prompt_types import (
    AvailableSubagentEntry,
    PromptInputs,
)
from prismclaw.engine.execution.request.system_prompt import (
    _RICH_OUTPUT_BODY,
    build_frozen_prompt_sections,
    delegation_section,
)
from prismclaw.token_counting import count_text


def _inputs() -> PromptInputs:
    return PromptInputs(
        session_id="sess-123",
        workspace_id="ws-456",
        agent_id="agent-1",
        identity="你是 PrismClaw。",
        tools=[("read", "d"), ("sub_agent", "d")],
        # delegation 按 PromptMode + 子代理目录门控（PR-3）：目录在场才渲染规则。
        available_subagents=(AvailableSubagentEntry("architect", "架构规划"),),
        workspace_path="/tmp/ws",
    )


def test_rich_output_follows_principles_with_contract_attributes() -> None:
    sections = build_frozen_prompt_sections(_inputs())
    names = [s.name for s in sections]

    assert names.index("rich_output") == names.index("principles") + 1
    section = sections[names.index("rich_output")]
    assert section.priority == "critical"
    assert section.truncatable is False
    assert section.zone == "static"
    assert section.cacheable is True
    assert "<rich_output>" in section.text


def test_rich_output_copy_is_small_and_state_free() -> None:
    sections = build_frozen_prompt_sections(_inputs())
    section = next(s for s in sections if s.name == "rich_output")
    # fixed_prompt_tokens 计量完整 section.text，门禁必须包含 XML 包装标签。
    assert count_text(section.text) <= 300
    # 不含请求级状态词（对齐 test_frozen_contains_no_request_state 的 marker 家族）
    for marker in ("sess-", "ws-", "refreshed_at", "active_skill", "当前时间", "当前模式"):
        assert marker not in _RICH_OUTPUT_BODY
    # 引用型围栏开放后，src 契约必须显式约束：仅会话内虚拟路径，禁外部链接
    assert "src" in _RICH_OUTPUT_BODY
    assert "禁止编造路径" in _RICH_OUTPUT_BODY
    assert "禁止外部 http(s) 链接" in _RICH_OUTPUT_BODY
    # html-render 开放但为兜底：必须低于专用围栏的优先级表述
    assert "优先级低于上述专用围栏" in _RICH_OUTPUT_BODY


def test_fence_names_are_inline_code_not_open_fences() -> None:
    """列表中的围栏名称必须是行内代码，不能开启未闭合的代码块。"""
    for line in _RICH_OUTPUT_BODY.splitlines():
        if line.startswith("- "):
            assert "```" not in line, line
    for name in ("mermaid", "datatable", "image-preview", "pdf-preview", "markdown-preview"):
        assert f"`{name}`" in _RICH_OUTPUT_BODY


def test_rich_output_requires_standard_closed_markdown() -> None:
    for marker in (
        "CommonMark/GFM + math",
        "左右侧规则",
        "成对闭合",
        "$...$`、`$$...$$",
        "代码围栏",
        "零宽字符",
        "无法满足时改用纯文本",
    ):
        assert marker in _RICH_OUTPUT_BODY


def test_delegation_forbids_subagent_rich_output() -> None:
    text = delegation_section(_inputs())
    assert text is not None
    assert "不产出 mermaid/图表类富内容" in text


def test_principles_chart_data_truthfulness_clause() -> None:
    sections = build_frozen_prompt_sections(_inputs())
    by_name = {s.name: s for s in sections}
    assert "不得凭记忆重构已被压缩的历史工具结果" in by_name["principles"].text
    # 「禁止编造路径」钉在 rich_output 的 src 契约里（措辞更强，且与围栏语法同段），
    # 不再出现在 principles。
    assert "禁止编造路径" in by_name["rich_output"].text
    assert "不得编造路径" not in by_name["principles"].text
