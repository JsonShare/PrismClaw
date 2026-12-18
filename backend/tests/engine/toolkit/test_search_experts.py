"""目录查询 / 推荐提交工具与 ``expert_discovery`` 提示段的行为契约。

这条链路是「专家推荐」的唯一入口：目录工具一旦抛异常，模型拿到的只有一行
报错，整个专家发现能力在界面上表现为「根本无法推荐专家」，而工具面、技能
目录、日志全部正常——线上曾因此静默失败一整轮（工具被调用 4 次全部报
``NameError``）。故此处按真实包目录夹具覆盖到投影、推荐校验与序列化三层。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[3]
SRC = PROJECT_ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import pytest  # noqa: E402

from prismclaw.engine.execution.query._catalog_builder import (  # noqa: E402
    _EXPERT_DISCOVERY_CRITERIA,
    _EXPERT_DISCOVERY_DELEGATION,
    _EXPERT_DISCOVERY_RULES,
    _build_expert_discovery,
)
from prismclaw.engine.toolkit.registry.discovery import (  # noqa: E402
    RecommendExpertsTool,
    SearchExpertsTool,
    _expert_packages,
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


@pytest.mark.asyncio()
async def test_execute_returns_results_json_without_raising(
    packages: tuple[Path, list[SimpleNamespace]],
    tmp_path: Path,
) -> None:
    _root, entries = packages
    tool = SearchExpertsTool(capability_catalog=_Catalog(entries))  # type: ignore[arg-type]

    result = await tool.execute({"_call_id": "call_1"}, _context(tmp_path))

    assert result.is_error is False
    payload = json.loads(result.content[0].text)
    assert set(payload) == {"results"}
    assert [item["package"] for item in payload["results"]] == [
        "contract-dispute-team",
        "contract-review",
    ]


@pytest.mark.asyncio()
async def test_execute_with_empty_catalog_stays_well_formed(tmp_path: Path) -> None:
    tool = SearchExpertsTool(capability_catalog=_Catalog([]))  # type: ignore[arg-type]
    result = await tool.execute({"_call_id": "call_1"}, _context(tmp_path))
    assert json.loads(result.content[0].text) == {"results": []}


# ---------------------------------------------------------------------------
# recommend_experts：机械校验（白名单 / 去重 / 截断 / 元数据回填）
# ---------------------------------------------------------------------------


def _recommended(result: Any) -> list[dict[str, Any]]:
    return json.loads(result.content[0].text)["recommended"]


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


# ---------------------------------------------------------------------------
# expert_discovery 提示段
# ---------------------------------------------------------------------------


def test_expert_discovery_requires_search_experts_in_turn_toolset() -> None:
    assert _build_expert_discovery(tool_summaries=(("read", "读文件"),)) == ""
    assert _build_expert_discovery(tool_summaries=(("sub_agent", "委派"),)) == ""


def test_expert_discovery_omits_delegation_without_sub_agent() -> None:
    text = _build_expert_discovery(tool_summaries=(("search_experts", "列出专家包"),))
    assert text.startswith(_EXPERT_DISCOVERY_CRITERIA)
    assert "recommend_experts" in text
    assert "sub_agent" not in text
    assert "{delegation}" not in text


def test_expert_discovery_renders_delegation_when_sub_agent_visible() -> None:
    text = _build_expert_discovery(
        tool_summaries=(("search_experts", "列出专家包"), ("sub_agent", "委派")),
    )
    assert "sub_agent(agent_name=<专家包名>" in text
    assert "{delegation}" not in text
    # 委派条逐字来自常量（单一真源）
    assert _EXPERT_DISCOVERY_DELEGATION.strip() in text


def test_expert_discovery_segment_carries_action_and_prohibition() -> None:
    """prompt 段只写判据常量 + 动作规则：动作、违反方式、查到后的处置。

    判据的唯一来源是 `_EXPERT_DISCOVERY_CRITERIA`（本段逐字嵌入），规则不重复判据。
    第二课（2026-12-14）：只有正面的「先调用……」实测 30 个会话 0 次触发——模型的
    第一动作永远是读输入，进入「读 → 答」轨迹后不再回头做能力匹配。正面指令无法
    打断既有轨迹，否定式禁令才可以。故本段必须显式把「不检索就作答」命名为错误行为。
    """
    text = _build_expert_discovery(tool_summaries=(("search_experts", "列出专家包"),))
    assert "先调用 `search_experts`" in text
    assert "只查不派发" in text
    assert "不算扩大范围" in text
    # 违反方式必须被命名，否则模型没有理由中断「读 → 答」轨迹
    assert "凭通用知识" in text
    # 未命中必须静默，避免模型报告「没找到专家」污染回答
    assert "未找到专家" in text
    # 反向断言：不得再抄一份判据。判据在常量里，抄一份就多一处漂移源。
    for duplicated in ("后果：", "规范：", "核验：", "纯查询"):
        assert duplicated not in text, f"prompt 段重复了判据「{duplicated}」"


def test_criteria_triggers_on_task_shape_not_consequence() -> None:
    """判据按任务形态判定而非后果严重度。

    按「后果 / 规范 / 核验」判失败过一次：那要求模型评估自己产出的严重性，而模型
    系统性低估自身产出——13 页 NDA 审查三条判据全中，全程 0 次检索。改成任务形态后，
    判的是任务表面特征，模型一眼可判。
    """
    criteria = _EXPERT_DISCOVERY_CRITERIA

    for shape in ("专业判断", "深入调研", "专业角色", "多角色协同"):
        assert shape in criteria, f"判据缺少任务形态：{shape}"

    for legacy in ("后果", "规范", "核验"):
        assert legacy not in criteria, f"判据仍保留后果型判据「{legacy}」"

    # 领域锚点必须存在且声明不穷尽：纯抽象判据（只有四类形态）实测落不了地。
    assert "包括但不限于" in criteria
    assert criteria.count("、") >= 5

    # 动作句指向查 + 推荐两个工具；委派动作在条件渲染的 _EXPERT_DISCOVERY_DELEGATION
    assert "search_experts" in criteria
    assert "recommend_experts" in criteria
    assert "sub_agent" not in criteria


def test_tool_description_shares_one_criteria_set() -> None:
    """工具描述与判据常量必须同源，不得各说各话。

    工具描述是模型每轮在 ``<tools>`` 段必读的面：判据缺在这一侧，模型只知道手上
    有个「列目录」的工具，不知道当前任务算不算需要专家。此处只锁交集（四类形态），
    不锁领域清单。
    """
    tool = SearchExpertsTool.description

    for shape in ("专业判断", "深入调研", "特定专业角色", "多角色协同"):
        assert shape in tool, f"工具描述缺少任务形态：{shape}"

    # 工具描述必须显式禁止「凭通用知识直接作答」
    assert "凭通用知识" in tool

    # 反向断言：不得回退到后果型判据，否则两侧是两套判据。
    for legacy in ("后果型", "按规范", "需核验"):
        assert legacy not in tool, f"工具描述混入后果型判据「{legacy}」"


def test_rules_template_has_single_placeholder_and_delegation_is_isolated() -> None:
    assert _EXPERT_DISCOVERY_RULES.count("{delegation}") == 1
    assert "{" not in _EXPERT_DISCOVERY_RULES.replace("{delegation}", "")
    assert "sub_agent" in _EXPERT_DISCOVERY_DELEGATION
    assert "不代表用户已选用" in _EXPERT_DISCOVERY_DELEGATION
