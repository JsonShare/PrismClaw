"""冻结 prompt 契约与子代理工具注册测试。

覆盖：
- 冻结段顺序与 truncatable 布局（不可剔前缀连续、可剔尾部连续）；
- 冻结段不含请求级状态（时间戳 / refreshed_at / active skill / session id）；
- 层 A（role/principles/rich_output/data_safety）跨专家、跨工具面字节不变；
- 专家包子代理名与 repo_map 不出现在固定 prompt；
- ``recommend_experts`` 位于治理通用工具面；
- ``register_subagent_tools`` 按启用状态注册或清理子代理工具。
"""

from __future__ import annotations

import re
from dataclasses import replace
from typing import cast

import pytest

from prismclaw.engine.execution.request._prompt_types import (
    AvailableSubagentEntry,
    MarketplaceSummary,
    PromptInputs,
    _wrap_xml,
)
from prismclaw.engine.execution.request.system_prompt import (
    build_frozen_prefix,
    build_frozen_prompt_sections,
)


def _inputs() -> PromptInputs:
    return PromptInputs(
        session_id="sess-123",
        workspace_id="ws-456",
        agent_id="agent-1",
        identity="你是 PrismClaw。",
        preferences="<preferences>\n\n- 语言：跟随用户\n\n</preferences>",
        tools=[
            ("tool_search", "d"),
            ("skill_search", "d"),
            ("recommend_experts", "d"),
            ("sub_agent", "d"),
            ("read", "d"),
            ("todo_write", "d"),
        ],
        project_skill_names=("code_review",),
        marketplace_summaries=(MarketplaceSummary("legal", "法律专家包", "法律能力定位"),),
        available_subagents=(
            AvailableSubagentEntry("architect", "架构规划"),
            AvailableSubagentEntry(
                "docket-watcher",
                "案卷监控",
                expert_name="legal",
            ),
        ),
        workspace_path="/tmp/ws",
    )


_LEGACY_MARKERS = (
    "[System Time]",
    "[Active Skill]",
    "[Active Command]",
    "[Skill Status]",
    "[Allowed Tools Override]",
    "[TaskSpec]",
    "[Task Goal]",
    "[Task Pre-flight]",
    "[Task Constraints]",
    "[Task Strategy]",
)


def _rich_inputs() -> PromptInputs:
    """满配形态但不含专家人格：覆盖全部默认段（expert 段缺席即默认形态）。

    专家发现入口 / bash（workspace_env 段的门控）/ document.patch 都要给到，
    否则对应段不渲染，段序金名单缺位、断言空转。
    """
    return replace(
        _inputs(),
        expert_discovery=(
            "<expert_discovery>\n当任务需要专业判断、深入调研、特定专业角色或多角色协同…\n"
            "</expert_discovery>"
        ),
        tools=[*_inputs().tools, ("document.patch", "d"), ("bash", "d")],
    )


def test_runtime_context_uses_xml_tags() -> None:
    """运行时上下文统一为 XML 子标签，不再使用 [X] 前缀。"""
    import inspect

    from prismclaw.engine.execution.request.system_prompt import runtime_context_section

    text = runtime_context_section(_inputs())
    assert text is not None
    assert text.startswith("<runtime_context>")
    assert "<system_time>" in text
    assert "<time_rule>" in text

    source = inspect.getsource(runtime_context_section)
    for marker in _LEGACY_MARKERS:
        assert marker not in source


def test_final_turn_directive_is_xml_and_unnumbered() -> None:
    """收尾指令用 XML 包裹，且不占用编号（避免与工作循环的编号冲突）。"""
    from prismclaw.engine.execution.checkpoint.models import LoopState
    from prismclaw.engine.execution.control.budget import (
        BudgetConfig,
        BudgetPhase,
        BudgetPolicy,
        BudgetState,
        DirectiveAudience,
        render,
    )

    policy = BudgetPolicy(BudgetConfig(max_steps=1))
    decision = policy.evaluate(
        BudgetState.of(LoopState(steps_spent=0)),
        phase=BudgetPhase.STREAM,
        now=0.0,
    )
    (directive,) = render(decision, audience=DirectiveAudience.USER)

    body = directive.text.strip()
    assert body.startswith('<system_directive scope="final_turn">')
    assert body.endswith("</system_directive>")
    assert "\n1." not in directive.text


def test_frozen_section_order_and_truncatable_tail() -> None:
    """默认形态（无专家人格）12 段金名单 + truncatable 布局。

    静态尾裁只看 ``truncatable``：前 8 段不可剔、尾 4 段可剔且必须连续
    （壳段裁剪只从尾部整段丢，保字节前缀）。
    """
    sections = build_frozen_prompt_sections(_rich_inputs(), bootstrap="项目约定内容")
    names = [s.name for s in sections]
    assert names == [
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
    ]
    flags = [section.truncatable for section in sections]
    assert flags == [False] * 8 + [True] * 4
    # 可剔尾部连续不变量：第一个可剔段之后不允许再出现不可剔段。
    assert all(flags[flags.index(True) :])
    # 可剔段全部非 critical：尾裁只看 truncatable，critical 一旦可剔就会被合法裁掉。
    assert all(section.priority != "critical" for section in sections if section.truncatable)


def test_full_deployment_section_order_is_the_cache_prefix() -> None:
    """满配形态的段序就是 provider 前缀缓存的前缀字节序。

    上一版金名单只有 9 段（夹具没有专家人格 / 专家入口 / 项目约定），
    于是 `expert`、`expert_discovery`、`bootstrap` 三个位置没有任何断言——
    往这三处插入一段不会红，而缓存断点会整体错位。

    段序还有第二条职责：**可剔段必须尾部连续**。壳段裁剪只从尾部整段丢
    （INV5 字节前缀），不可剔段夹在可剔段中间，它后面所有可剔段就永久撤不动。
    """
    inputs = replace(
        _rich_inputs(),
        expert_persona="专家人格",
    )
    sections = build_frozen_prompt_sections(inputs, bootstrap="项目约定内容")
    assert [s.name for s in sections] == [
        "role",
        "principles",
        "rich_output",
        "data_safety",
        "expert",
        "delegation",
        "expert_discovery",
        "workspace",
        "tools",
        "workspace_env",
        "reference_sources",
        "catalogs",
        "bootstrap",
    ]
    # expert 段由 _wrap_xml 统一包裹，夹具传裸人格正文即可
    expert = next(s for s in sections if s.name == "expert")
    assert expert.text == _wrap_xml("expert_persona", "专家人格")
    # 不可剔前缀 9 段（含 expert）、可剔尾部 4 段；可剔段尾部连续。
    flags = [section.truncatable for section in sections]
    assert flags == [False] * 9 + [True] * 4
    assert all(flags[flags.index(True) :])
    # 撤除序 = 段序倒序：bootstrap 最先撤、workspace_env 最后撤，撤完即停。
    assert [section.name for section in reversed(sections) if section.truncatable] == [
        "bootstrap",
        "catalogs",
        "reference_sources",
        "workspace_env",
    ]


def test_layer_a_sections_are_byte_identical_across_experts() -> None:
    """跨专家前缀不变：层 A 四段（role/principles/rich_output/data_safety）逐字节相同。

    expert 段插在 data_safety 之后，层 A 与 expert 共享稳定公共前缀——换专家人格
    只允许从 expert 段起分叉，层 A 一个字节都不许动。
    """
    base = _rich_inputs()
    left = build_frozen_prompt_sections(
        replace(base, expert_persona="专家甲的人格"), bootstrap="项目约定内容"
    )
    right = build_frozen_prompt_sections(
        replace(base, expert_persona="完全不同的专家乙人格，很长很长"), bootstrap="项目约定内容"
    )

    def layer_a(sections):
        return {
            s.name: s.text
            for s in sections
            if s.name in {"role", "principles", "rich_output", "data_safety"}
        }

    assert len(layer_a(left)) == 4
    assert layer_a(left) == layer_a(right)
    # sanity：专家人格确实不同，用例没有空转
    assert {s.name: s.text for s in left}["expert"] != {s.name: s.text for s in right}["expert"]


def test_layer_a_sections_are_byte_identical_across_tool_surface_changes() -> None:
    """tools 面变化不改层 A 四段文本：工具路由只影响 tools/delegation/workspace 等段。"""
    base = _rich_inputs()
    # delegation 按 PromptMode + 子代理目录门控：目录为空时整段消失（机制不在场）。
    shrunk = replace(base, tools=[("bash", "d"), ("read", "d")], available_subagents=())
    left = build_frozen_prompt_sections(base, bootstrap="项目约定内容")
    right = build_frozen_prompt_sections(shrunk, bootstrap="项目约定内容")

    def layer_a(sections):
        return {
            s.name: s.text
            for s in sections
            if s.name in {"role", "principles", "rich_output", "data_safety"}
        }

    assert len(layer_a(left)) == 4
    assert layer_a(left) == layer_a(right)
    # sanity：目录存在与否确实改变了其他段（delegation 需要子代理目录，shrunk 里没有）
    assert "delegation" in {s.name for s in left}
    assert "delegation" not in {s.name for s in right}


def test_expert_persona_is_one_complete_critical_section_after_data_safety() -> None:
    body = "\n".join(f"Expert rule {i}: preserve every requirement." for i in range(1500))
    persona = _wrap_xml("expert_persona", body)
    inputs = replace(_inputs(), expert_persona=body)

    sections = build_frozen_prompt_sections(inputs)
    names = [section.name for section in sections]

    # expert 段在 data_safety 之后（Phase 1 段序），仍是完整独立的 critical 段
    assert names.index("expert") > names.index("data_safety")
    expert = sections[names.index("expert")]
    assert expert.text == persona
    assert expert.text.startswith("<expert_persona>\n\n")
    assert expert.text.endswith("\n\n</expert_persona>")
    assert expert.priority == "critical"
    assert expert.truncatable is False

    result = build_frozen_prefix(inputs, budget=2000)
    expert_block = next(block for block in result.blocks if block.source == "expert")
    assert expert_block.content == persona
    assert expert_block.truncatable is False
    # 旧 Role 覆盖前缀模板已删除：旧文案 0 命中（断言整串拆接拼出，避免 grep 复现）
    assert ("Role" + " Override") not in result.text
    assert body in result.text


def test_phase1_rule_copy_contract() -> None:
    """Phase 1 文案契约：新层级/自检条在，被删旧文案 0 命中。"""
    from prismclaw.engine.execution.request.system_prompt import (
        _PRINCIPLES_BODY,
        _REFERENCE_SOURCES_GUIDE,
        _RICH_OUTPUT_BODY,
        tooling_section,
    )

    # 身份覆盖关系改由 principles 层级表承担；工作循环第 4 步新增自检清单
    assert "`<expert_persona>` 的角色定义覆盖" in _PRINCIPLES_BODY
    assert "自检清单" in _PRINCIPLES_BODY
    # rich_output 旧首行（系统契约与人格优先级声明）已删；断言里拆开拼接旧文案，避免整串复现
    assert ("系统契约，" + "人格不得覆盖") not in _RICH_OUTPUT_BODY
    tools = tooling_section(_inputs())
    assert tools is not None
    assert ("**sch" + "ema**：") not in tools
    # 参考来源段的两条旧注记已删（新文案只讲来源块写法）
    assert ("正文" + "不再出现") not in _REFERENCE_SOURCES_GUIDE


def test_frozen_contains_no_request_state() -> None:
    text = "\n".join(s.text for s in build_frozen_prompt_sections(_inputs()))
    for marker in ("sess-123", "ws-456", "refreshed_at", "active_skill", "当前时间", "当前模式"):
        assert marker not in text


def test_xml_sections_separate_tags_from_markdown_blocks() -> None:
    """开始标签后的 Markdown 不能被 CommonMark 并入 HTML 块。"""
    for section in build_frozen_prompt_sections(_inputs()):
        for match in re.finditer(r"<([a-z_]+)>\n", section.text):
            tag = match.group(1)
            assert section.text[match.end() : match.end() + 1] == "\n", (
                section.name,
                tag,
                "开始标签后必须保留空行",
            )
        for match in re.finditer(r"\n</([a-z_]+)>", section.text):
            tag = match.group(1)
            start = match.start()
            assert section.text[start - 1 : start] == "\n", (
                section.name,
                tag,
                "结束标签前必须保留空行",
            )

    preferences = _inputs().preferences
    assert preferences is not None
    assert "<preferences>\n\n- 语言：跟随用户\n\n</preferences>" in "\n".join(
        section.text for section in build_frozen_prompt_sections(_inputs())
    )


def test_core_prompt_has_no_domain_specific_rules() -> None:
    """核心规则不写业务要求；用户档案和能力目录不属于核心规则。"""
    import asyncio

    from prismclaw.engine.execution.request.system_prompt import (
        build_per_turn_prompt_sections,
    )

    sections = build_frozen_prompt_sections(_inputs())
    rule_sections = [
        section
        for section in sections
        if section.name not in {"role", "expert", "catalogs", "bootstrap"}
    ]
    text = "\n".join(section.text for section in rule_sections)
    for marker in ("法律", "案号", "法院", "当事人", "NCCN", "药品说明书", "剂量", "临床"):
        assert marker not in text, f"核心提示词出现业务专属措辞: {marker}"

    dynamic = asyncio.run(build_per_turn_prompt_sections(_inputs()))
    assert "domain_advisory" not in {section.name for section in dynamic}


def test_expert_capability_names_not_in_frozen_prompt() -> None:
    text = "\n".join(s.text for s in build_frozen_prompt_sections(_inputs()))
    assert "docket-watcher" not in text
    assert "litigation" not in text
    assert "repository_map" not in text
    assert "<experts>" in text
    assert "`legal`" in text


def test_workflow_section_requires_todo_write() -> None:
    inputs = replace(_inputs(), tools=[("read", "d")])
    names = [s.name for s in build_frozen_prompt_sections(inputs)]
    assert "workflow" not in names


def test_expert_discovery_tools_are_governed_universal_and_core_visible() -> None:
    from prismclaw.engine.toolkit.registry.governance import (
        _CORE_VISIBLE_TOOLS,
        _UNIVERSAL_TOOLS,
    )

    assert {"recommend_experts"} <= _UNIVERSAL_TOOLS
    assert {"recommend_experts"} <= _CORE_VISIBLE_TOOLS
    assert "todo_write" in _UNIVERSAL_TOOLS
    assert "todo_write" in _CORE_VISIBLE_TOOLS


# ---------------------------------------------------------------------------
# register_subagent_tools：启动/刷新共用注册点
# ---------------------------------------------------------------------------
class _FakeCatalog:
    def count_agent_entries(self) -> int:
        return 1

    def list_agent_entries(self) -> list[object]:
        return []


class _FakeSubAgentTool:
    tool_class = "write"

    def __init__(self, **kwargs: object) -> None:
        self.name = "sub_agent"


class _FakeExecutor:
    def __init__(self, **kwargs: object) -> None:
        pass


def _register(monkeypatch: pytest.MonkeyPatch, *, enabled: bool) -> set[str]:
    import prismclaw.engine.subagent as subagent_pkg
    from prismclaw.engine.execution.capabilities.catalog import RuntimeCatalog
    from prismclaw.engine.execution.skills.runtime import SkillRuntime
    from prismclaw.engine.subagent.definition.registry import SubAgentRegistry
    from prismclaw.engine.toolkit.registry.registry import ToolRegistry
    from prismclaw.infra.settings import load_settings
    from prismclaw.runtime.capability_refresh import register_subagent_tools
    from prismclaw.schema.llm.types import LLMClient

    monkeypatch.setattr(subagent_pkg, "SubAgentExecutor", _FakeExecutor)
    monkeypatch.setattr(subagent_pkg, "SubAgentTool", _FakeSubAgentTool)

    settings = load_settings(force_reload=True)
    settings = settings.model_copy(
        update={"subagent": settings.subagent.model_copy(update={"enabled": enabled})}
    )
    registry = ToolRegistry()
    register_subagent_tools(
        registry,
        settings=settings,
        capability_catalog=cast(RuntimeCatalog, _FakeCatalog()),
        subagent_registry=cast(SubAgentRegistry, object()),
        llm_client=cast(LLMClient, object()),
        memory_store=None,
        skill_runtime=cast(SkillRuntime, None),
    )
    return set(registry.names())


def test_register_subagent_tools_installs_only_subagent_tools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    names = _register(monkeypatch, enabled=True)
    assert "sub_agent" in names
    # subagent_control 依赖 collaboration 服务（未注入时不注册），不属于发现链路
    assert not names & {"recommend_experts"}


def test_register_subagent_tools_clears_when_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    names = _register(monkeypatch, enabled=False)
    assert not names & {"sub_agent", "subagent_control"}


class _DiscoveryCatalog:
    def __init__(self, count: int) -> None:
        self._count = count

    def count_agent_entries(self) -> int:
        return self._count


def _register_discovery(*, count: int) -> set[str]:
    from prismclaw.engine.execution.capabilities.catalog import RuntimeCatalog
    from prismclaw.engine.toolkit.registry.registry import ToolRegistry
    from prismclaw.runtime.capability_refresh import register_expert_discovery_tools

    registry = ToolRegistry()
    register_expert_discovery_tools(
        registry,
        capability_catalog=cast(RuntimeCatalog, _DiscoveryCatalog(count)),
    )
    return set(registry.names())


def test_register_expert_discovery_tools_needs_no_subagent_switch() -> None:
    # 与 subagent.enabled 无关：推荐工具只受「有无可派发条目」门控
    # （目录唯一真源是内联 `<experts>`，search_experts 工具已删）
    assert _register_discovery(count=1) == {"recommend_experts"}
    assert _register_discovery(count=0) == set()


def test_register_expert_discovery_tools_is_idempotent() -> None:
    from prismclaw.engine.execution.capabilities.catalog import RuntimeCatalog
    from prismclaw.engine.toolkit.registry.registry import ToolRegistry
    from prismclaw.runtime.capability_refresh import register_expert_discovery_tools

    registry = ToolRegistry()
    for _ in range(2):
        register_expert_discovery_tools(
            registry, capability_catalog=cast(RuntimeCatalog, _DiscoveryCatalog(1))
        )
    assert set(registry.names()) == {"recommend_experts"}


# ---------------------------------------------------------------------------
# _build_shell_snapshot：按本轮可见集构建壳，技能/子代理按披露层级分区
# ---------------------------------------------------------------------------
def test_build_shell_snapshot_partitions_skill_and_subagent_disclosure() -> None:
    """壳构建必须能真实走通，且只把项目技能名放进固定前缀。

    ``<skills>`` / ``<subagents>`` 的存在取决于可见集：项目技能逐个列名，
    专家包技能与专家包子代理只保留在目录中供 ``skill_search`` 检索与派发校验，
    不写入冻结 prompt；专家包目录走 ``<experts>``（包名 + 中文定位）。
    """
    import asyncio
    from types import SimpleNamespace

    from prismclaw.engine.execution.capabilities.catalog import RuntimeCatalog
    from prismclaw.engine.execution.capabilities.view import derive_skill_view
    from prismclaw.engine.execution.loop.deps import AgentRunnerDeps
    from prismclaw.engine.execution.query._static_context_types import (
        StaticTurnShellSnapshot,
    )
    from prismclaw.engine.execution.query.context_preparation import StaticContextBuilder
    from prismclaw.engine.experts.scope import Scope
    from prismclaw.schema.agent.types import RunRequest

    # 假工具条目：llm_name + description
    class _ToolEntry:
        def __init__(self, name: str, desc: str) -> None:
            self.llm_name = name
            self.description = desc

    # 假技能条目
    class _SkillEntry:
        def __init__(self, name: str, expert_name: str | None = None) -> None:
            self.name = name
            self.expert_name = expert_name
            self.expert_description = "测试专家包" if expert_name else ""
            self.manifest = SimpleNamespace()

    # 假子代理条目
    class _AgentEntry:
        def __init__(self, name: str, expert_name: str | None = None) -> None:
            self.name = name
            self.description = f"{name} 描述"
            self.expert_name = expert_name
            self.expert_description = "测试包" if expert_name else None
            self.expert_root = None  # 无包根：`<experts>` 目录行跳过，不臆造

    class _FakeCatalog:
        def list_visible_tool_entries(self, **kwargs: object) -> list[_ToolEntry]:
            return [
                _ToolEntry("read", "读文件"),
                _ToolEntry("skill_search", "检索技能"),
                _ToolEntry("sub_agent", "派生子代理"),
                _ToolEntry("recommend_experts", "推荐专家"),
            ]

        def list_agent_entries(self) -> list[_AgentEntry]:
            return [
                _AgentEntry("architect"),  # 核心子代理
                _AgentEntry("expert-agent", expert_name="test-pkg"),  # 专家包子代理
            ]

        def list_skill_entries(self) -> list[_SkillEntry]:
            return [
                _SkillEntry("project-skill"),  # 项目技能
                _SkillEntry("expert-skill", expert_name="test-pkg"),  # 专家包技能
            ]

    class _FakeTools:
        def get(self, name: str) -> None:
            return None

        def wire_tokens_estimate(self) -> int:
            return 100

        def names(self) -> list[str]:
            return []

    request = SimpleNamespace(
        session_id="sess-1",
        workspace_id="ws-1",
        agent_id="agent-1",
    )

    budget_cfg = SimpleNamespace(
        compute_history_budget=lambda **kw: 8000,
        system_zone_tokens=8192,
        dynamic_zone_tokens=12288,
        context=SimpleNamespace(budget=SimpleNamespace()),
    )
    budget_cfg.context.budget = budget_cfg  # zone_of 读 deps.config.context.budget

    async def _fake_get_bootstrap(sid: str) -> None:
        return None

    deps = SimpleNamespace(
        tools=_FakeTools(),
        context_bootstrap_provider=SimpleNamespace(
            get_bootstrap=_fake_get_bootstrap,
        ),
        config=SimpleNamespace(
            context=SimpleNamespace(
                budget=budget_cfg,
                compaction=SimpleNamespace(),
            ),
        ),
        ports=None,
        session_queue=object(),  # 非 None → headless=False
    )

    builder = StaticContextBuilder()
    catalog = _FakeCatalog()
    skill_view = derive_skill_view(
        Scope(kind="none", tool_owners=frozenset({"test-pkg"})),
        catalog.list_skill_entries(),
    )
    snapshot = asyncio.run(
        builder._build_shell_snapshot(
            request=cast(RunRequest, request),
            deps=cast(AgentRunnerDeps, deps),
            capability_catalog=cast(RuntimeCatalog, catalog),
            skill_view=skill_view,
            tool_workspace_path="/tmp/ws",
            effective_model="test-model",
            subagent_depth=0,
            visible_tool_names={
                "read",
                "skill_search",
                "sub_agent",
                "recommend_experts",
            },
            identity_text="",
            preferences_text="",
        )
    )

    assert isinstance(snapshot, StaticTurnShellSnapshot)
    assert snapshot.model == "test-model"
    # 项目技能名进入 available_skills；专家包技能不进
    assert "project-skill" in snapshot.available_skills
    assert "expert-skill" not in snapshot.available_skills
    # 核心子代理 + 专家包子代理都在目录里（专家包子代理供 `<experts>` 目录聚合）
    agent_names = {a.name for a in snapshot.available_subagents}
    assert "architect" in agent_names
    assert "expert-agent" in agent_names
    # frozen_result 非空
    assert snapshot.frozen_result.text


def test_behavior_boundaries_are_present() -> None:
    """派发后不重复在 delegation 段；澄清门槛由 ask_user_question 描述唯一承担。"""
    from prismclaw.engine.execution.request.system_prompt import delegation_section

    delegation_text = delegation_section(_inputs())
    assert delegation_text is not None
    assert "已派发的任务不由主 Agent 重做" in delegation_text
