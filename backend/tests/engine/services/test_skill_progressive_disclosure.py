"""技能 / 专家包 / 子代理目录契约单测。

覆盖对象:
* ``skills_section()``：只列项目技能名（专家包技能走 skill_search）
* ``packages_section()``：包名 + 外层描述 + skills/subagents 计数，不列具体能力
* ``subagents_section()``：只列核心子代理 + 编排规则（专家包子代理走 search_plugins）
* ``resolve_skill_reference()`` 单次名称解析契约（无后缀 / 包别名 / 偏好回退）
* ``build_skill_execution()`` 错误消息路由（无自反文案）
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import cast

import pytest

from prismclaw.engine.execution.capabilities.catalog import (
    RuntimeCatalog,
    SkillCatalogEntry,
)
from prismclaw.engine.execution.capabilities.view import SkillSurface, SkillView
from prismclaw.engine.execution.request._prompt_types import (
    AvailableSubagentEntry,
    MarketplaceSummary,
    PromptInputs,
)

# ---------------------------------------------------------------------------
# sys.path
# ---------------------------------------------------------------------------
_REPO_ROOT = Path(__file__).resolve().parent.parent
_SRC = _REPO_ROOT / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))


# ---------------------------------------------------------------------------
# 辅助
# ---------------------------------------------------------------------------
def _make_prompt_inputs(
    *,
    skills: list[str] | None = None,
    tools: list[tuple[str, str]] | None = None,
    summaries: list[MarketplaceSummary] | None = None,
    subagents: list[AvailableSubagentEntry] | None = None,
) -> PromptInputs:
    from prismclaw.engine.execution.request.system_prompt import PromptInputs

    return PromptInputs(
        session_id="test-session",
        workspace_id="test-workspace",
        agent_id="test-agent",
        project_skill_names=tuple(skills or []),
        tools=tools
        or [
            ("skill_search", "search for a skill"),
            ("search_plugins", "search for a subagent"),
            ("sub_agent", "delegate"),
        ],
        available_subagents=subagents or [],
        marketplace_summaries=summaries or [],
    )


def _make_summary(
    name: str, *, description: str = "", skill_count: int = 1
) -> MarketplaceSummary:
    from prismclaw.engine.execution.request._prompt_types import MarketplaceSummary

    return MarketplaceSummary(name=name, description=description, skill_count=skill_count)


def _make_subagent(
    name: str,
    *,
    description: str = "",
    expert_name: str | None = None,
    expert_description: str | None = None,
) -> AvailableSubagentEntry:
    from prismclaw.engine.execution.request._prompt_types import AvailableSubagentEntry

    return AvailableSubagentEntry(
        name=name,
        description=description,
        expert_name=expert_name,
        expert_description=expert_description,
    )


# ---------------------------------------------------------------------------
# 辅助：构造 SkillCatalogEntry（resolve_skill_reference / build_skill_execution 用）
# ---------------------------------------------------------------------------
def _make_catalog_entry(*, name: str, expert_name: str | None = None) -> SkillCatalogEntry:
    from prismclaw.engine.execution.capabilities.catalog import SkillCatalogEntry
    from prismclaw.schema.services.skills import SkillManifest

    manifest = SkillManifest(
        name=name,
        description=f"desc of {name}",
        body=f"instructions for {name}",
        source="skill",
        file_path=f"/tmp/nonexistent-dir/{name}/SKILL.md",
    )
    return SkillCatalogEntry(
        name=name,
        description=f"desc of {name}",
        location="",
        instructions="",
        manifest=manifest,
        expert_name=expert_name,
    )


# ==========================================================================
# 1. skills_section：只列项目技能
# ==========================================================================
class TestSkillsSectionRendering:
    def test_no_skills_returns_none(self) -> None:
        from prismclaw.engine.execution.request.system_prompt import skills_section

        assert skills_section(_make_prompt_inputs(skills=[])) is None

    def test_no_skill_search_tool_returns_none(self) -> None:
        from prismclaw.engine.execution.request.system_prompt import skills_section

        inputs = _make_prompt_inputs(
            skills=["x"],
            tools=[("other_tool", "desc")],
        )
        assert skills_section(inputs) is None

    def test_project_skills_rendered_as_name_index(self) -> None:
        from prismclaw.engine.execution.request.system_prompt import skills_section

        result = skills_section(_make_prompt_inputs(skills=["code_review", "deep_research"]))
        assert result is not None
        assert result.startswith("<skills>")
        assert result.endswith("</skills>")
        assert "`code_review`" in result
        assert "`deep_research`" in result
        assert "`skill_search`" in result
        assert "`activate_skill`" in result

    def test_expert_skills_never_rendered(self) -> None:
        """专家包技能不进 <skills>；包索引由 <packages> 负责。"""
        from prismclaw.engine.execution.request.system_prompt import skills_section

        inputs = _make_prompt_inputs(
            skills=["code_review"],
            summaries=[_make_summary("legal-advisor", skill_count=2)],
        )
        result = skills_section(inputs)
        assert result is not None
        assert "legal-advisor" not in result
        assert "# 专家包" not in result


# ==========================================================================
# 2. packages_section：包索引（不列具体能力）
# ==========================================================================
class TestPackagesSection:
    def test_none_without_discovery_tools(self) -> None:
        from prismclaw.engine.execution.request.system_prompt import packages_section

        inputs = _make_prompt_inputs(
            tools=[("other_tool", "desc")],
            summaries=[_make_summary("mp")],
        )
        assert packages_section(inputs) is None

    def test_none_without_packages(self) -> None:
        from prismclaw.engine.execution.request.system_prompt import packages_section

        assert packages_section(_make_prompt_inputs()) is None

    def test_counts_skills_and_subagents(self) -> None:
        from prismclaw.engine.execution.request.system_prompt import packages_section

        inputs = _make_prompt_inputs(
            summaries=[_make_summary("legal-chineselaw", skill_count=4)],
            subagents=[
                _make_subagent(
                    "docket-watcher", expert_name="legal-chineselaw"
                ),
                _make_subagent(
                    "case-analyst", expert_name="legal-chineselaw"
                ),
            ],
        )
        result = packages_section(inputs)
        assert result is not None
        assert result.startswith("<packages>")
        assert "`legal-chineselaw`" in result
        assert "4 skills" in result
        assert "2 subagents" in result

    def test_agent_only_entry_cannot_expand_skill_view_packages(self) -> None:
        """<packages> 只以 SkillView 为包来源，不能被子代理目录扩张。"""
        from prismclaw.engine.execution.request.system_prompt import packages_section

        inputs = _make_prompt_inputs(
            subagents=[
                _make_subagent(
                    "x",
                    expert_name="agent-only",
                    expert_description="仅有子代理的能力包",
                ),
            ],
        )
        assert packages_section(inputs) is None

    def test_capability_names_never_rendered(self) -> None:
        from prismclaw.engine.execution.request.system_prompt import packages_section

        inputs = _make_prompt_inputs(
            summaries=[_make_summary("legal", skill_count=1)],
            subagents=[
                _make_subagent("docket-watcher", expert_name="legal")
            ],
        )
        result = packages_section(inputs)
        assert result is not None
        assert "docket-watcher" not in result
        assert "litigation" not in result

    def test_description_truncated(self) -> None:
        from prismclaw.engine.execution.request.system_prompt import packages_section

        inputs = _make_prompt_inputs(
            summaries=[_make_summary("legal", description="法律" * 200, skill_count=1)],
        )
        result = packages_section(inputs)
        assert result is not None
        assert "…" in result

    def test_packages_sorted_and_capped(self) -> None:
        from prismclaw.engine.execution.request.system_prompt import (
            _PACKAGE_LIST_LIMIT,
            packages_section,
        )

        inputs = _make_prompt_inputs(
            summaries=[
                _make_summary(f"pkg-{i}", skill_count=1) for i in range(_PACKAGE_LIST_LIMIT + 2)
            ],
        )
        result = packages_section(inputs)
        assert result is not None
        lines = [line for line in result.split("\n") if line.startswith("`pkg-")]
        assert lines == sorted(lines)
        assert len(lines) == _PACKAGE_LIST_LIMIT
        assert "另有 2 个包" in result


# ==========================================================================
# 3. subagents_section：核心子代理 + 规则
# ==========================================================================
class TestSubagentsSection:
    def test_none_without_sub_agent_tool(self) -> None:
        from prismclaw.engine.execution.request.system_prompt import subagents_section

        inputs = _make_prompt_inputs(tools=[("skill_search", "d")])
        assert subagents_section(inputs) is None

    def test_core_only_expert_names_absent(self) -> None:
        from prismclaw.engine.execution.request.system_prompt import subagents_section

        inputs = _make_prompt_inputs(
            subagents=[
                _make_subagent("architect", description="架构规划"),
                _make_subagent(
                    "docket-watcher", expert_name="legal"
                ),
            ]
        )
        result = subagents_section(inputs)
        assert result is not None
        assert result.startswith("<subagents>")
        assert "`architect`" in result
        assert "docket-watcher" not in result
        assert "`search_plugins`" in result

    def test_rules_live_in_delegation_section(self) -> None:
        from prismclaw.engine.execution.request.system_prompt import (
            delegation_section,
            subagents_section,
        )

        inputs = _make_prompt_inputs(subagents=[_make_subagent("architect")])
        index = subagents_section(inputs)
        rules = delegation_section(inputs)
        assert index is not None and rules is not None
        assert "主 Agent 自己规划、拆解和综合" not in index
        assert rules.startswith("<delegation>")
        assert "主 Agent 自己规划、拆解和综合" in rules
        assert "不机械采用全体最低置信度" in rules
        assert "`subagent_control.send`" in rules


# ==========================================================================
# 4. resolve_skill_reference 解析契约
# ==========================================================================
class TestResolveSkillReference:
    def test_unique_member_package_alias_does_not_resolve(self) -> None:
        entries = [_make_catalog_entry(name="tech-mining", expert_name="research-kit")]
        svc = RuntimeCatalog(skill_entries=tuple(entries))

        resolution = svc.resolve_skill_reference("research-kit")

        assert resolution.kind == "not_found"
        assert resolution.entry is None

    def test_unique_short_name_suffix_does_not_resolve(self) -> None:
        entries = [
            _make_catalog_entry(name="officecli-xlsx"),
            _make_catalog_entry(name="officecli-docx"),
        ]
        svc = RuntimeCatalog(skill_entries=tuple(entries))

        resolution = svc.resolve_skill_reference("xlsx")

        assert resolution.kind == "not_found"
        assert resolution.entry is None

    def test_multiple_short_name_suffixes_also_return_not_found(self) -> None:
        entries = [
            _make_catalog_entry(name="a-xlsx"),
            _make_catalog_entry(name="b-xlsx"),
        ]
        svc = RuntimeCatalog(skill_entries=tuple(entries))

        resolution = svc.resolve_skill_reference("xlsx")

        assert resolution.kind == "not_found"
        assert resolution.entry is None

    def test_duplicate_name_requires_skill_view_instead_of_preference(self) -> None:
        entries = [
            _make_catalog_entry(name="xlsx", expert_name="a"),
            _make_catalog_entry(name="xlsx", expert_name="b"),
        ]
        svc = RuntimeCatalog(skill_entries=tuple(entries))

        with pytest.raises(LookupError, match="current SkillView"):
            svc.resolve_skill_reference("xlsx")

    def test_multi_member_package_alias_returns_not_found(self) -> None:
        entries = [
            _make_catalog_entry(name="legal_a", expert_name="legal-advisor"),
            _make_catalog_entry(name="legal_b", expert_name="legal-advisor"),
        ]
        svc = RuntimeCatalog(skill_entries=tuple(entries))

        resolution = svc.resolve_skill_reference("legal-advisor")

        assert resolution.kind == "not_found"
        assert resolution.entry is None

    def test_skill_name_still_resolves_when_package_has_same_name(self) -> None:
        expected = _make_catalog_entry(name="foo")
        entries = [expected, _make_catalog_entry(name="bar", expert_name="foo")]
        svc = RuntimeCatalog(skill_entries=tuple(entries))

        resolution = svc.resolve_skill_reference("foo")

        assert resolution.kind == "resolved"
        assert resolution.entry is expected

    def test_slash_prefix_does_not_enable_package_alias(self) -> None:
        entries = [_make_catalog_entry(name="tech-mining", expert_name="research-kit")]
        svc = RuntimeCatalog(skill_entries=tuple(entries))

        resolution = svc.resolve_skill_reference("/research-kit")

        assert resolution.kind == "not_found"
        assert resolution.entry is None

    def test_get_skill_entry_returns_none_for_package_alias(self) -> None:
        entries = [
            _make_catalog_entry(name="legal_a", expert_name="legal-advisor"),
            _make_catalog_entry(name="legal_b", expert_name="legal-advisor"),
        ]
        svc = RuntimeCatalog(skill_entries=tuple(entries))

        assert svc.get_skill_entry("legal-advisor") is None
        assert svc.get_skill_entry("legal_a") is not None


# ==========================================================================
# 5. build_skill_execution 错误消息路由
# ==========================================================================
class TestBuildSkillExecutionErrors:
    def test_duplicate_name_error_requires_skill_view(self) -> None:
        from prismclaw.engine.execution.capabilities.catalog import RuntimeCatalog
        from prismclaw.engine.execution.skills.runtime import SkillRuntime
        from prismclaw.schema.services.skills import SkillInvocation

        svc = RuntimeCatalog(
            skill_entries=(
                _make_catalog_entry(name="shared", expert_name="research"),
                _make_catalog_entry(name="shared", expert_name="writer"),
            )
        )
        rt = SkillRuntime(capability_catalog=svc)
        invocation = SkillInvocation(skill_name="shared", task_context="", source="model")

        with pytest.raises(LookupError) as exc_info:
            rt.build_skill_execution(invocation, workspace_path=Path("/tmp"))

        msg = str(exc_info.value)
        assert "research" in msg
        assert "writer" in msg
        assert "current SkillView" in msg

    def test_package_name_error_does_not_expand_package_members(self) -> None:
        from prismclaw.engine.execution.capabilities.catalog import RuntimeCatalog
        from prismclaw.engine.execution.skills.runtime import SkillRuntime
        from prismclaw.schema.services.skills import SkillInvocation

        svc = RuntimeCatalog(
            skill_entries=tuple(
                _make_catalog_entry(name=f"skill-{i:02d}", expert_name="medical-healthcare")
                for i in range(60)
            )
        )
        rt = SkillRuntime(capability_catalog=svc)
        invocation = SkillInvocation(
            skill_name="medical-healthcare", task_context="", source="model"
        )

        with pytest.raises(LookupError) as exc_info:
            rt.build_skill_execution(invocation, workspace_path=Path("/tmp"))

        msg = str(exc_info.value)
        assert "该包包含" not in msg
        assert "skill-11" not in msg
        assert "skill_search" in msg
        assert len(msg) < 600

    def test_not_found_error_has_no_reflexive_text(self) -> None:
        """not_found → 近邻指引 + skill_search 提示，无自反文案。"""
        from prismclaw.engine.execution.capabilities.catalog import RuntimeCatalog
        from prismclaw.engine.execution.skills.runtime import SkillRuntime
        from prismclaw.schema.services.skills import SkillInvocation

        entries = [_make_catalog_entry(name="tech-mining", expert_name="research-kit")]
        svc = RuntimeCatalog(skill_entries=tuple(entries))
        rt = SkillRuntime(capability_catalog=svc)
        invocation = SkillInvocation(
            skill_name="totally-unrelated", task_context="", source="model"
        )

        with pytest.raises(LookupError) as exc_info:
            rt.build_skill_execution(invocation, workspace_path=Path("/tmp"))

        msg = str(exc_info.value)
        assert "available_skills" not in msg  # 防自反回归守卫
        assert "skill_search" in msg

    def test_package_alias_activation_is_rejected(self) -> None:
        from prismclaw.engine.execution.capabilities.catalog import RuntimeCatalog
        from prismclaw.engine.execution.skills.runtime import SkillRuntime
        from prismclaw.schema.services.skills import SkillInvocation

        svc = RuntimeCatalog(
            skill_entries=(
                _make_catalog_entry(name="tech-mining", expert_name="research-kit"),
            )
        )
        rt = SkillRuntime(capability_catalog=svc)
        invocation = SkillInvocation(skill_name="research-kit", task_context="", source="model")

        with pytest.raises(LookupError, match="not found"):
            rt.build_skill_execution(invocation, workspace_path=Path("/tmp"))


# ==========================================================================
# 6. 字节稳定性（frozen prefix 缓存约束）
# ==========================================================================
class TestByteStability:
    def test_skills_render_identically(self) -> None:
        inputs = _make_prompt_inputs(skills=["a", "b"])
        from prismclaw.engine.execution.request.system_prompt import skills_section

        assert skills_section(inputs) == skills_section(inputs)

    def test_packages_render_identically(self) -> None:
        inputs = _make_prompt_inputs(
            summaries=[_make_summary("mp", description="包描述", skill_count=2)],
            subagents=[_make_subagent("x", expert_name="mp")],
        )
        from prismclaw.engine.execution.request.system_prompt import packages_section

        assert packages_section(inputs) == packages_section(inputs)


# ==========================================================================
# 7. expert_name 全链路传播验证
# ==========================================================================
class TestMarketplaceNamePropagation:
    def test_skill_catalog_entry_has_expert_name(self) -> None:
        from prismclaw.engine.execution.capabilities.catalog import SkillCatalogEntry

        entry = SkillCatalogEntry(
            name="test_skill",
            description="desc",
            location="/path",
            instructions="",
            manifest=None,
            expert_name="legal-advisor",
            origin="plugin",
        )
        assert entry.expert_name == "legal-advisor"


# ==========================================================================
# 8. workspace 段会话交付目录声明（交付物唯一有效落点）
# ==========================================================================
class TestWorkspaceSectionSessionOutbox:
    # bash 环境变量块只在对模型可见 `bash` 时注入（否则是纯死重）。
    # 这几条断言的是该块的内容，因此夹具必须带 bash。
    _WITH_BASH = [
        ("bash", "run shell"),
        ("read", "read file"),
        ("write", "write file"),
    ]

    def test_renders_session_outbox_dir(self) -> None:
        """有 workspace_path + session_id 时渲染虚拟路径词汇表和会话交付目录契约。"""
        from prismclaw.engine.execution.request.system_prompt import workspace_section

        inputs = _make_prompt_inputs(tools=self._WITH_BASH)
        inputs.workspace_path = "/tmp/ws"
        section = workspace_section(inputs)
        assert section is not None
        assert "outbox/" in section
        assert "虚拟路径前缀契约" in section
        assert "PRISMCLAW_OUTBOX_DIR" in section

    def test_bash_env_block_absent_without_bash_tool(self) -> None:
        """无 `bash` 时不注入环境变量块——模型看不到 bash，用了也没处用。"""
        from prismclaw.engine.execution.request.system_prompt import workspace_section

        inputs = _make_prompt_inputs(tools=[("read", "read file")])
        inputs.workspace_path = "/tmp/ws"
        section = workspace_section(inputs)
        assert section is not None
        assert "### bash 环境变量" not in section
        assert "PRISMCLAW_OUTBOX_DIR" not in section
        # 路径契约本身与 bash 无关，必须仍在。
        assert "虚拟路径前缀契约" in section
        assert "### PrismDoc 文稿" in section

    def test_workspace_contract_is_grouped_and_patch_arguments_match_tool(self) -> None:
        from prismclaw.engine.execution.request.system_prompt import workspace_section

        inputs = _make_prompt_inputs(tools=self._WITH_BASH)
        inputs.workspace_path = "/tmp/ws"
        section = workspace_section(inputs)
        assert section is not None

        headings = [
            "### 路径与写入边界",
            "### PrismDoc 文稿",
            "### 历史材料查找",
            "### bash 环境变量",
        ]
        positions = [section.index(heading) for heading in headings]
        assert positions == sorted(positions)

        # document.patch 的真实 schema：外层 docId/baseRevision，逐项 edits。
        assert "`edits[]`" in section
        assert "`op`、`nodeId`" in section
        assert "`markdown`" in section
        assert "`docId` / `baseRevision`" in section
        assert "按 nodeId 提交本轮要改的 Markdown 片段" not in section

        # 历史检索的结论与故障必须分开，避免把报错当成“文件不存在”。
        assert "零匹配" in section
        assert "检索报错" in section
        assert "不得说成文件不存在" in section

    def test_bash_root_cd_does_not_change_session_dir_contract(self) -> None:
        from prismclaw.engine.execution.request.system_prompt import workspace_section

        inputs = _make_prompt_inputs(tools=self._WITH_BASH)
        inputs.workspace_path = "/tmp/ws"
        section = workspace_section(inputs)
        assert section is not None

        assert "PRISMCLAW_TOOL_RESULTS_DIR" in section
        assert "初始 CWD 是当前会话目录" in section
        assert "`$PRISMCLAW_WORKSPACE` 是工作区根" in section
        assert "不能继续写 `tool_results/...`" in section
        assert "绝对变量" in section

    def test_no_session_id_no_outbox_line(self) -> None:
        from prismclaw.engine.execution.request.system_prompt import workspace_section

        inputs = _make_prompt_inputs(tools=self._WITH_BASH)
        inputs.workspace_path = "/tmp/ws"
        inputs.session_id = ""
        section = workspace_section(inputs)
        assert section is not None
        assert "PRISMCLAW_OUTBOX_DIR" not in section


# ==========================================================================
# 9. 任务级技能路由（§4.10 动态层：_route_skill_hints 三分支）
# ==========================================================================
class _FakeMatch:
    def __init__(self, name: str, description: str = "") -> None:
        self.name = name
        self.description = description


class _FakeDiscovery:
    """SkillDiscoveryRuntime 替身：search 返回预置结果或抛错。"""

    def __init__(
        self, matches: list[_FakeMatch] | None = None, error: Exception | None = None
    ) -> None:
        self._matches = matches or []
        self._error = error

    def search(
        self,
        query: str,
        *,
        surface: SkillSurface,
        workspace_path: Path,
        limit: int,
    ) -> list[_FakeMatch]:
        if self._error is not None:
            raise self._error
        return self._matches[:limit]


def _empty_view() -> SkillView:
    empty = SkillSurface(by_name={}, by_owner={}, by_qualified_id={})
    return SkillView(surface=empty)


def _patch_discovery(monkeypatch: pytest.MonkeyPatch, fake: _FakeDiscovery) -> None:
    monkeypatch.setattr(
        "prismclaw.engine.execution.capabilities.discovery_runtime.SkillDiscoveryRuntime",
        lambda capability_catalog=None: fake,
    )


class TestRouteSkillHints:
    def test_multi_match_produces_hints(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        from prismclaw.engine.execution.state.streaming import _route_skill_hints

        _patch_discovery(
            monkeypatch,
            _FakeDiscovery(
                matches=[
                    _FakeMatch("tech-mining", "跨领域技术创新挖掘"),
                    _FakeMatch("feature-risk-assessment", "功能风险评估"),
                ]
            ),
        )
        hints = _route_skill_hints(
            user_message="研发高强度瓷绝缘子配方",
            # 非 None 即可（runtime 被替换）
            capability_catalog=cast(RuntimeCatalog, object()),
            view=_empty_view(),
            workspace_path=str(tmp_path),
        )
        assert hints == (
            "tech-mining — 跨领域技术创新挖掘",
            "feature-risk-assessment — 功能风险评估",
        )

    def test_single_match_yields_nothing(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """唯一命中交给 _try_auto_activate_skill 自动激活，路由不重复提示。"""
        from prismclaw.engine.execution.state.streaming import _route_skill_hints

        _patch_discovery(monkeypatch, _FakeDiscovery(matches=[_FakeMatch("tech-mining")]))
        hints = _route_skill_hints(
            user_message="瓷绝缘子 配方改进",
            capability_catalog=cast(RuntimeCatalog, object()),
            view=_empty_view(),
            workspace_path=str(tmp_path),
        )
        assert hints == ()

    def test_zero_match_yields_nothing(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        from prismclaw.engine.execution.state.streaming import _route_skill_hints

        _patch_discovery(monkeypatch, _FakeDiscovery(matches=[]))
        hints = _route_skill_hints(
            user_message="继续",
            capability_catalog=cast(RuntimeCatalog, object()),
            view=_empty_view(),
            workspace_path=str(tmp_path),
        )
        assert hints == ()

    def test_no_catalog_or_workspace_yields_nothing(self) -> None:
        from prismclaw.engine.execution.state.streaming import _route_skill_hints

        assert (
            _route_skill_hints(
                user_message="x",
                capability_catalog=None,
                view=_empty_view(),
                workspace_path="/tmp",
            )
            == ()
        )
        assert (
            _route_skill_hints(
                user_message="x",
                capability_catalog=cast(RuntimeCatalog, object()),
            view=_empty_view(),
                workspace_path=None,
            )
            == ()
        )
        assert (
            _route_skill_hints(
                user_message="  ",
                capability_catalog=cast(RuntimeCatalog, object()),
            view=_empty_view(),
                workspace_path="/tmp",
            )
            == ()
        )

    def test_search_error_is_best_effort(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """检索异常返回空——路由是引导，不阻塞回合。"""
        from prismclaw.engine.execution.state.streaming import _route_skill_hints

        _patch_discovery(monkeypatch, _FakeDiscovery(error=RuntimeError("boom")))
        hints = _route_skill_hints(
            user_message="x",
            capability_catalog=cast(RuntimeCatalog, object()),
            view=_empty_view(),
            workspace_path=str(tmp_path),
        )
        assert hints == ()

    def test_hints_capped_at_three(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        from prismclaw.engine.execution.state.streaming import _route_skill_hints

        _patch_discovery(
            monkeypatch, _FakeDiscovery(matches=[_FakeMatch(f"skill_{i}") for i in range(5)])
        )
        hints = _route_skill_hints(
            user_message="x",
            capability_catalog=cast(RuntimeCatalog, object()),
            view=_empty_view(),
            workspace_path=str(tmp_path),
        )
        assert len(hints) == 3
