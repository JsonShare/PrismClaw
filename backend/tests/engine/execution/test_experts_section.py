"""`<experts>` 目录、`expert_discovery` 提示段与推荐工具的行为契约（PR-3）。

这条链路是「专家推荐」的唯一入口：目录行（`<experts>`）给出的包名必须与
``recommend_experts`` 白名单逐字一致，模型复制包名后推荐校验放行——两处名单
漂移会让推荐静默丢候选，界面上表现为「推荐了但没出卡」。故此处按真实包目录
夹具覆盖到目录行渲染、投影、推荐校验与序列化三层（自 test_search_experts.py 迁移，
该文件随 ``search_experts`` 工具一并删除）。
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[3]
SRC = PROJECT_ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import json  # noqa: E402

import pytest  # noqa: E402

from prismclaw.engine.execution.query._catalog_builder import (  # noqa: E402
    _EXPERT_DISCOVERY_BODY,
    _build_expert_discovery,
)
from prismclaw.engine.execution.request._prompt_types import (  # noqa: E402
    MarketplaceSummary,
    PromptInputs,
)
from prismclaw.engine.execution.request.system_prompt import experts_section  # noqa: E402
from prismclaw.engine.experts.scope import PromptMode  # noqa: E402
from prismclaw.engine.toolkit.registry.discovery import (  # noqa: E402
    RecommendExpertsTool,
    _expert_packages,
    expert_package_positioning,
    resolve_package_lead_entry,
)
from prismclaw.engine.toolkit.registry.tool_runtime import ToolContext  # noqa: E402


def _write_package(root: Path, *, name: str, plugin: dict[str, Any] | None) -> Path:
    package = root / name
    if plugin is not None:
        manifest_dir = package / ".plugin"
        manifest_dir.mkdir(parents=True, exist_ok=True)
        (manifest_dir / "plugin.json").write_text(
            json.dumps(plugin, ensure_ascii=False), encoding="utf-8"
        )
    else:
        package.mkdir(parents=True, exist_ok=True)
    return package


def _agent(package: Path, agent: str, description: str = "lead") -> SimpleNamespace:
    return SimpleNamespace(
        name=f"{package.name}:{agent}",
        description=description,
        expert_name=package.name,
        expert_description=f"{package.name} 描述",
        expert_root=package,
    )


class _Catalog:
    def __init__(self, entries: list[SimpleNamespace]) -> None:
        self._entries = entries

    def list_agent_entries(self) -> list[SimpleNamespace]:
        return list(self._entries)


def _context(tmp_path: Path) -> ToolContext:
    return ToolContext(workspace_id="ws", workspace_path=tmp_path)


@pytest.fixture()
def packages(tmp_path: Path) -> tuple[Path, list[SimpleNamespace]]:
    root = tmp_path / "experts"
    root.mkdir()

    single = _write_package(
        root,
        name="contract-review",
        plugin={
            "name": "contract-review",
            "agentName": "contract-review",
            "expertType": "agent",
            "displayName": {"zh": "合同审查专家", "en": "Contract Law"},
            "profession": {"zh": "合同风险审查与条款谈判支持", "en": "Contract Risk Review"},
            "displayDescription": {"zh": "审查合同风险条款", "en": "Review contracts"},
            "tags": [{"zh": "合同审查"}, "英文标签", ""],
        },
    )
    team = _write_package(
        root,
        name="contract-dispute-team",
        plugin={
            "name": "contract-dispute-team",
            "agentName": "contract-team-lead",
            "expertType": "team",
            "displayName": "法律专家团",
        },
    )
    # 无清单：必须静默跳过，不得抛异常。
    no_manifest = _write_package(root, name="broken-pkg", plugin=None)
    # 有清单但缺 agentName：无法定位 lead，跳过。
    no_agent = _write_package(
        root, name="no-agent", plugin={"name": "no-agent", "displayName": "无 lead 包"}
    )
    # 有 agentName 但 catalog 里没有对应条目：跳过，不臆造条目。
    ghost = _write_package(root, name="ghost", plugin={"name": "ghost", "agentName": "ghost-lead"})

    entries = [
        _agent(single, "contract-review"),
        _agent(team, "contract-team-lead"),
        _agent(no_manifest, "broken-pkg"),
        _agent(no_agent, "no-agent"),
    ]
    assert ghost.exists()
    return root, entries


# ---------------------------------------------------------------------------
# 包投影（recommend_experts 白名单）
# ---------------------------------------------------------------------------


def test_projection_keys_are_package_based_and_unresolvable_skipped(
    packages: tuple[Path, list[SimpleNamespace]],
) -> None:
    _root, entries = packages
    results = _expert_packages(_Catalog(entries))  # type: ignore[arg-type]

    assert [item["package"] for item in results] == [
        "contract-dispute-team",
        "contract-review",
    ]
    for item in results:
        assert set(item) == {"package", "name", "description", "scenarios", "kind"}
    by_package = {item["package"]: item for item in results}

    single = by_package["contract-review"]
    assert single["name"] == "合同审查专家"
    assert single["description"] == "审查合同风险条款"
    assert single["scenarios"] == ["合同审查", "英文标签"]
    assert single["kind"] == "expert"

    # expertType=team 走 team 分支；displayName 为纯字符串时直接透传。
    team = by_package["contract-dispute-team"]
    assert team["kind"] == "expert_team"
    assert team["name"] == "法律专家团"
    # displayDescription 缺失时退回 lead 的描述，不允许空串。
    assert team["description"] == "lead"


def test_packages_without_entries_are_not_invented(
    packages: tuple[Path, list[SimpleNamespace]],
) -> None:
    _root, entries = packages
    results = _expert_packages(_Catalog(entries))  # type: ignore[arg-type]
    packages_seen = {item["package"] for item in results}
    assert "ghost" not in packages_seen
    assert "no-agent" not in packages_seen
    assert "broken-pkg" not in packages_seen


def test_resolve_package_lead_entry_locates_lead_without_exposing_it(
    packages: tuple[Path, list[SimpleNamespace]],
) -> None:
    _root, entries = packages
    catalog = _Catalog(entries)  # type: ignore[arg-type]

    lead = resolve_package_lead_entry(catalog, "contract-dispute-team")
    assert lead is not None
    assert lead.name == "contract-dispute-team:contract-team-lead"
    assert lead.expert_name == "contract-dispute-team"

    assert resolve_package_lead_entry(catalog, "ghost") is None
    assert resolve_package_lead_entry(catalog, "no-agent") is None
    assert resolve_package_lead_entry(catalog, "broken-pkg") is None
    assert resolve_package_lead_entry(catalog, "missing-pkg") is None


# ---------------------------------------------------------------------------
# `<experts>` 目录行：定位数据源（Q6）与渲染契约
# ---------------------------------------------------------------------------


def test_positioning_matches_recommend_whitelist(
    packages: tuple[Path, list[SimpleNamespace]],
) -> None:
    """目录行包名与 recommend_experts 白名单逐字一致（单一枚举实现）。

    displayName.zh + profession.zh 取自 plugin.json（Q6 已决，不新增字段、
    不现场翻译）；displayName 缺失退包名，profession 缺失留空串不臆造。
    """
    _root, entries = packages
    catalog = _Catalog(entries)  # type: ignore[arg-type]

    positioning = expert_package_positioning(catalog)
    assert [item[0] for item in positioning] == [
        item["package"] for item in _expert_packages(catalog)
    ]

    by_package = {item[0]: item for item in positioning}
    package, display_zh, profession_zh = by_package["contract-review"]
    assert package == "contract-review"
    assert display_zh == "合同审查专家"
    assert profession_zh == "合同风险审查与条款谈判支持"

    # displayName 为纯字符串时直返；profession 缺失留空。
    _package, team_display, team_profession = by_package["contract-dispute-team"]
    assert team_display == "法律专家团"
    assert team_profession == ""


def _prompt(summaries: tuple[MarketplaceSummary, ...], mode: PromptMode) -> PromptInputs:
    return PromptInputs(
        session_id="s",
        workspace_id="w",
        agent_id="a",
        prompt_mode=mode,
        marketplace_summaries=summaries,
    )


def test_experts_section_renders_one_line_per_package(
    packages: tuple[Path, list[SimpleNamespace]],
) -> None:
    """渲染格式：`` `包名` — displayName.zh：profession.zh ``，一行一专家。"""
    _root, entries = packages
    summaries = tuple(
        MarketplaceSummary(name=package, display_zh=display_zh, profession_zh=profession_zh)
        for package, display_zh, profession_zh in expert_package_positioning(
            _Catalog(entries)  # type: ignore[arg-type]
        )
    )
    section = experts_section(_prompt(summaries, PromptMode.NONE))

    assert section is not None
    assert section.startswith("<experts>\n\n")
    assert section.endswith("\n\n</experts>")
    body = section[len("<experts>\n\n") : -len("\n\n</experts>")]
    lines = body.splitlines()
    assert lines == [
        "- `contract-dispute-team` — 法律专家团",
        "- `contract-review` — 合同审查专家：合同风险审查与条款谈判支持",
    ]


def test_experts_section_lists_all_without_truncation_or_footer() -> None:
    """全量列出、无截断、无溢出提示、无技能计数、无调用 footer。"""
    summaries = tuple(
        MarketplaceSummary(name=f"pkg-{i:02d}", display_zh=f"专家{i:02d}", profession_zh="定位")
        for i in range(20)
    )
    section = experts_section(_prompt(summaries, PromptMode.NONE))

    assert section is not None
    body = section[len("<experts>\n\n") : -len("\n\n</experts>")]
    lines = body.splitlines()
    assert len(lines) == 20
    assert all(line.startswith("- `pkg-") for line in lines)
    for banned in ("另有", "skill", "subagent", "用 `", "…"):
        assert banned not in body


def test_experts_section_gated_by_mode_and_directory() -> None:
    """出现时机：mode=none 与 expert-lead；expert-member / subagent 整块省略；
    目录空时静默（0 专家即 0 噪声）。"""
    summaries = (MarketplaceSummary(name="pkg", display_zh="专家", profession_zh="定位"),)

    assert experts_section(_prompt(summaries, PromptMode.NONE)) is not None
    assert experts_section(_prompt(summaries, PromptMode.EXPERT_LEAD)) is not None
    assert experts_section(_prompt(summaries, PromptMode.EXPERT_MEMBER)) is None
    assert experts_section(_prompt(summaries, PromptMode.SUBAGENT)) is None
    assert experts_section(_prompt((), PromptMode.NONE)) is None
    assert experts_section(_prompt((), PromptMode.EXPERT_LEAD)) is None


# ---------------------------------------------------------------------------
# expert_discovery 提示段
# ---------------------------------------------------------------------------


def test_expert_discovery_gate_is_mode_and_directory() -> None:
    assert _build_expert_discovery(mode=PromptMode.NONE, experts_present=True) == (
        _EXPERT_DISCOVERY_BODY
    )
    assert _build_expert_discovery(mode=PromptMode.NONE, experts_present=False) == ""
    assert _build_expert_discovery(mode=PromptMode.EXPERT_MEMBER, experts_present=True) == ""
    assert _build_expert_discovery(mode=PromptMode.EXPERT_LEAD, experts_present=True) == ""
    assert _build_expert_discovery(mode=PromptMode.SUBAGENT, experts_present=True) == ""


def test_expert_discovery_carries_action_and_prohibition() -> None:
    """prompt 段只写判据 + 动作规则：动作、违反方式、查到后的处置。

    第二课（2026-12-14）：只有正面的「该做什么」实测 30 个会话 0 次触发——模型的
    第一动作永远是读输入，进入「读 → 答」轨迹后不再回头做能力匹配。正面指令无法
    打断既有轨迹，否定式禁令才可以。故本段必须显式把「凭通用知识直接交付专业判断」
    命名为错误行为。
    """
    text = _build_expert_discovery(mode=PromptMode.NONE, experts_present=True)
    assert text == _EXPERT_DISCOVERY_BODY
    # 动作与来源：从 `<experts>` 挑、package 逐字取自 `<experts>`
    assert "从 `<experts>`" in text
    assert "逐字取自 `<experts>`" in text
    assert "recommend_experts" in text
    assert "sub_agent(agent_name=<专家包名>" in text
    # 违反方式必须被命名，否则模型没有理由中断「读 → 答」轨迹
    assert "凭通用知识" in text
    # 未命中必须静默，避免模型报告「没找到专家」污染回答
    assert "未找到专家" in text
    # 反向断言：search_experts 时代文案 0 命中（锁短语变更表；字符串拆接避免 grep 复现）
    for legacy in (
        "先" + "调用",
        "只查" + "不派发",
        "不算扩大范围",
        "逐字取自目录",
        "search" + "_experts",
    ):
        assert legacy not in text, f"expert_discovery 残留旧文案「{legacy}」"
    # 反向断言：不得再抄一份判据。判据在本常量里，抄一份就多一处漂移源。
    for duplicated in ("后果：", "规范：", "核验：", "纯查询"):
        assert duplicated not in text, f"prompt 段重复了判据「{duplicated}」"


def test_criteria_triggers_on_task_shape_not_consequence() -> None:
    """判据按任务形态判定而非后果严重度（单一常量内锁定）。"""
    body = _EXPERT_DISCOVERY_BODY

    for shape in ("专业判断", "深入调研", "专业角色", "多角色协同"):
        assert shape in body, f"判据缺少任务形态：{shape}"

    for legacy in ("后果", "规范", "核验"):
        assert legacy not in body, f"判据仍保留后果型判据「{legacy}」"

    # 语义锚点：判据触发条件锚「任务表面形态」，并显式排除后果型评估
    # （2026-12 提示词全量重写后旧文案「包括但不限于」已消失，锚语义句而非措辞）。
    assert "判断依据是任务的表面形态，不是对产出重要性的评估" in body
    # 结构锚点：判据与反例均为具名枚举（多条「、」分隔项）：纯抽象判据实测落不了地。
    assert body.count("、") >= 5


def test_rules_keep_single_source_and_delegation_is_inline() -> None:
    """单一常量：无占位符残留，委派条并入正文（NONE 模式恒有委派语义）。"""
    assert "{delegation}" not in _EXPERT_DISCOVERY_BODY
    assert "不代表用户已选用" in _EXPERT_DISCOVERY_BODY
    assert "子代理不直接面向用户呈现" in _EXPERT_DISCOVERY_BODY


# ---------------------------------------------------------------------------
# recommend_experts：机械校验（白名单 / 去重 / 截断 / 元数据回填）
# ---------------------------------------------------------------------------


def _recommended(result: Any) -> list[dict[str, Any]]:
    return json.loads(result.content[0].text)["recommended"]


def test_recommend_description_points_to_experts_block() -> None:
    """package 来源描述指向内联 `<experts>`（逐字取自 `<experts>`），无工具残留。"""
    assert "逐字取自 `<experts>`" in RecommendExpertsTool.description
    assert "search" + "_experts" not in RecommendExpertsTool.description
    param_desc = RecommendExpertsTool.parameters["properties"]["candidates"]["items"]["properties"][
        "package"
    ]["description"]
    assert "逐字取自 `<experts>`" in param_desc
    assert "search" + "_experts" not in param_desc


@pytest.mark.asyncio()
async def test_recommend_keeps_order_dedupes_and_drops_unknown(
    packages: tuple[Path, list[SimpleNamespace]],
    tmp_path: Path,
) -> None:
    _root, entries = packages
    tool = RecommendExpertsTool(capability_catalog=_Catalog(entries))  # type: ignore[arg-type]

    result = await tool.execute(
        {
            "_call_id": "c1",
            "candidates": [
                {"package": "contract-review", "reason": "  审查条款  "},
                {"package": "ghost", "reason": "编造的包"},
                {"package": "contract-review"},
                {"package": "contract-dispute-team"},
            ],
        },
        _context(tmp_path),
    )

    recommended = _recommended(result)
    assert [item["package"] for item in recommended] == [
        "contract-review",
        "contract-dispute-team",
    ]
    assert recommended[0]["reason"] == "审查条款"
    assert "reason" not in recommended[1]


@pytest.mark.asyncio()
async def test_recommend_truncates_to_three(
    packages: tuple[Path, list[SimpleNamespace]],
    tmp_path: Path,
) -> None:
    _root, entries = packages
    extra = _write_package(
        Path(entries[0].expert_root).parent,
        name="zz-extra",
        plugin={"name": "zz-extra", "agentName": "zz-lead", "displayName": "多余包"},
    )
    entries = [*entries, _agent(extra, "zz-lead")]
    tool = RecommendExpertsTool(capability_catalog=_Catalog(entries))  # type: ignore[arg-type]

    result = await tool.execute(
        {
            "_call_id": "c1",
            "candidates": [
                {"package": "contract-review"},
                {"package": "contract-dispute-team"},
                {"package": "zz-extra"},
                {"package": "contract-review"},
            ],
        },
        _context(tmp_path),
    )
    assert [item["package"] for item in _recommended(result)] == [
        "contract-review",
        "contract-dispute-team",
        "zz-extra",
    ]


@pytest.mark.asyncio()
async def test_recommend_truncates_at_the_fourth_unique_candidate(
    packages: tuple[Path, list[SimpleNamespace]],
    tmp_path: Path,
) -> None:
    _root, entries = packages
    root = Path(entries[0].expert_root).parent
    extra = _write_package(
        root, name="zz-extra", plugin={"name": "zz-extra", "agentName": "zz-lead"}
    )
    fourth = _write_package(
        root, name="zz-fourth", plugin={"name": "zz-fourth", "agentName": "zz4-lead"}
    )
    catalog = _Catalog([*entries, _agent(extra, "zz-lead"), _agent(fourth, "zz4-lead")])
    tool = RecommendExpertsTool(capability_catalog=catalog)

    result = await tool.execute(
        {
            "_call_id": "c1",
            "candidates": [
                {"package": "contract-review"},
                {"package": "contract-dispute-team"},
                {"package": "zz-extra"},
                {"package": "zz-fourth"},
            ],
        },
        _context(tmp_path),
    )
    # 第 4 个唯一候选触发截断：不进结果，也不报错
    assert [item["package"] for item in _recommended(result)] == [
        "contract-review",
        "contract-dispute-team",
        "zz-extra",
    ]


@pytest.mark.asyncio()
async def test_recommend_skips_malformed_items_without_killing_valid_ones(
    packages: tuple[Path, list[SimpleNamespace]],
    tmp_path: Path,
) -> None:
    _root, entries = packages
    tool = RecommendExpertsTool(capability_catalog=_Catalog(entries))  # type: ignore[arg-type]

    result = await tool.execute(
        {
            "_call_id": "c1",
            "candidates": ["junk", 1, None, {"package": "contract-review"}],
        },
        _context(tmp_path),
    )
    # 语义：坏条目逐条跳过，合法条目照常保留（不是整批作废）
    assert [item["package"] for item in _recommended(result)] == ["contract-review"]


@pytest.mark.asyncio()
async def test_recommend_rejects_subagent_calls(
    packages: tuple[Path, list[SimpleNamespace]],
    tmp_path: Path,
) -> None:
    """root-only：子代理 headless 调用不出卡，必须显式拒绝而不是静默成功。

    静默成功会让子代理以为推荐已送达用户，把推荐写进文本交付，违背
    「推荐候选只能经由卡片到达用户」。
    """
    _root, entries = packages
    tool = RecommendExpertsTool(capability_catalog=_Catalog(entries))  # type: ignore[arg-type]
    ctx = _context(tmp_path)
    ctx.subagent_depth = 1

    result = await tool.execute(
        {"_call_id": "c1", "candidates": [{"package": "contract-review"}]},
        ctx,
    )

    assert result.is_error is True
    assert "仅主代理可用" in result.content[0].text
    assert "recommended" not in result.content[0].text


@pytest.mark.asyncio()
async def test_recommend_empty_or_invalid_candidates_do_not_raise(
    packages: tuple[Path, list[SimpleNamespace]],
    tmp_path: Path,
) -> None:
    _root, entries = packages
    tool = RecommendExpertsTool(capability_catalog=_Catalog(entries))  # type: ignore[arg-type]

    for candidates in ([], "not-a-list", [{"package": "ghost"}], ["str", 1, None]):
        result = await tool.execute(
            {"_call_id": "c1", "candidates": candidates}, _context(tmp_path)
        )
        assert result.is_error is False
        assert _recommended(result) == []


@pytest.mark.asyncio()
async def test_recommend_backfills_metadata_and_truncates_reason(
    packages: tuple[Path, list[SimpleNamespace]],
    tmp_path: Path,
) -> None:
    _root, entries = packages
    tool = RecommendExpertsTool(capability_catalog=_Catalog(entries))  # type: ignore[arg-type]

    result = await tool.execute(
        {
            "_call_id": "c1",
            "candidates": [
                {
                    "package": "contract-review",
                    "reason": "x" * 40,
                    "name": "伪造名字",
                    "description": "伪造描述",
                }
            ],
        },
        _context(tmp_path),
    )

    (item,) = _recommended(result)
    assert item["name"] == "合同审查专家"
    assert item["description"] == "审查合同风险条款"
    assert item["kind"] == "expert"
    assert item["scenarios"] == ["合同审查", "英文标签"]
    assert item["reason"] == "x" * 30
