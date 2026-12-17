"""``search_plugins`` 与 ``expert_discovery`` 提示段的行为契约。

这条链路是「专家推荐」的唯一入口：``search_plugins`` 一旦抛异常，模型拿到的
只有一行报错，整个专家发现能力在界面上表现为「根本无法推荐专家」，而工具面、
技能目录、日志全部正常——线上曾因此静默失败一整轮（工具被调用 4 次全部报
``NameError``）。故此处按真实包目录夹具覆盖到投影、跳过与序列化三层。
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
    _build_expert_discovery,
)
from prismclaw.engine.toolkit.registry.discovery import (  # noqa: E402
    SearchExpertsTool,
    _expert_candidates,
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
    # 有 agentName 但 catalog 里没有对应条目：跳过，不臆造 id。
    ghost = _write_package(root, name="ghost", plugin={"name": "ghost", "agentName": "ghost-lead"})

    entries = [
        _agent(single, "contract-review"),
        _agent(team, "contract-team-lead"),
        _agent(no_manifest, "broken-pkg"),
        _agent(no_agent, "no-agent"),
    ]
    assert ghost.exists()
    return root, entries


def test_projections_use_canonical_ids_and_skip_unresolvable_packages(
    packages: tuple[Path, list[SimpleNamespace]],
) -> None:
    _root, entries = packages
    results = _expert_candidates(_Catalog(entries))  # type: ignore[arg-type]

    assert [item["id"] for item in results] == [
        "contract-review:contract-review",
        "contract-dispute-team:contract-team-lead",
    ]
    by_id = {item["id"]: item for item in results}

    single = by_id["contract-review:contract-review"]
    assert single["name"] == "合同审查专家"
    assert single["description"] == "审查合同风险条款"
    assert single["scenarios"] == ["合同审查", "英文标签"]
    assert single["kind"] == "expert"
    assert single["package"] == "contract-review"

    # expertType=team 走 team 分支；displayName 为纯字符串时直接透传。
    team = by_id["contract-dispute-team:contract-team-lead"]
    assert team["kind"] == "expert_team"
    assert team["name"] == "法律专家团"
    # displayDescription 缺失时退回 lead 的描述，不允许空串。
    assert team["description"] == "lead"


def test_packages_without_entries_are_not_invented(
    packages: tuple[Path, list[SimpleNamespace]],
) -> None:
    _root, entries = packages
    results = _expert_candidates(_Catalog(entries))  # type: ignore[arg-type]
    packages_seen = {item["package"] for item in results}
    assert "ghost" not in packages_seen
    assert "no-agent" not in packages_seen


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
    assert [item["id"] for item in payload["results"]] == [
        "contract-review:contract-review",
        "contract-dispute-team:contract-team-lead",
    ]


@pytest.mark.asyncio()
async def test_execute_with_empty_catalog_stays_well_formed(tmp_path: Path) -> None:
    tool = SearchExpertsTool(capability_catalog=_Catalog([]))  # type: ignore[arg-type]
    result = await tool.execute({"_call_id": "call_1"}, _context(tmp_path))
    assert json.loads(result.content[0].text) == {"results": []}


def _view(*, description: str | None) -> Any:
    by_name = (
        {}
        if description is None
        else {"recommend-experts": SimpleNamespace(description=description)}
    )
    return SimpleNamespace(surface=SimpleNamespace(by_name=by_name))


def test_expert_discovery_requires_search_plugins_in_turn_toolset() -> None:
    assert (
        _build_expert_discovery(
            capability_catalog=object(),  # type: ignore[arg-type]
            view=_view(description="检索并派发专家"),
            tool_summaries=(("read", "读文件"),),
        )
        == ""
    )


def test_expert_discovery_requires_catalog() -> None:
    assert (
        _build_expert_discovery(
            capability_catalog=None,
            view=_view(description="检索并派发专家"),
            tool_summaries=(("search_plugins", "列出专家包"),),
        )
        == ""
    )


def test_expert_discovery_requires_skill_in_scope() -> None:
    # 技能未部署 / 被作用域排除 / description 为空：段整体消失，不得留下空壳标签。
    for view in _view(description=None), _view(description=""):
        assert (
            _build_expert_discovery(
                capability_catalog=object(),  # type: ignore[arg-type]
                view=view,
                tool_summaries=(("search_plugins", "列出专家包"),),
            )
            == ""
        )


def test_expert_discovery_renders_name_and_description() -> None:
    text = _build_expert_discovery(
        capability_catalog=object(),  # type: ignore[arg-type]
        view=_view(description="检索并推荐匹配的专家包"),
        tool_summaries=(("search_plugins", "列出专家包"),),
    )
    assert text.startswith("`recommend-experts`：检索并推荐匹配的专家包")


def test_expert_discovery_segment_carries_action_and_prohibition() -> None:
    """prompt 段只写 description 装不下的东西：动作、违反方式、查到后的处置。

    历史教训（2026-12-14）：同一套判据曾在技能 description、SKILL.md 正文、
    本常量里各写一份，改一处漂两处；而 SKILL.md 正文的判据在激活前根本不可见，
    对触发毫无作用。判据的唯一来源是 description（本段逐字嵌入），此处不重复。

    第二课（同日）：只有正面的「先调用……」实测 30 个会话激活 0 次——模型的第一动作
    永远是读输入，进入「读 → 答」轨迹后不再回头做能力匹配。正面指令无法打断既有轨迹，
    否定式禁令才可以。故本段必须显式把「不检索就作答」命名为错误行为。
    """
    text = _build_expert_discovery(
        capability_catalog=object(),  # type: ignore[arg-type]
        view=_view(description="检索并推荐匹配的专家包"),
        tool_summaries=(("search_plugins", "列出专家包"),),
    )
    # 动作必须明确：先查、只查不派发、不算扩大范围
    assert "先调用 `search_plugins`" in text
    assert "只查不派发" in text
    assert "不算扩大范围" in text
    # 违反方式必须被命名，否则模型没有理由中断「读 → 答」轨迹
    assert "凭通用知识" in text
    # 未命中必须静默，避免模型报告「没找到专家」污染回答
    assert "未找到专家" in text
    # 反向断言：本段不得再抄一份判据。判据在 description 里，抄一份就多一处漂移源。
    for duplicated in ("后果：", "规范：", "核验：", "纯查询"):
        assert duplicated not in text, f"prompt 段重复了 description 的判据「{duplicated}」"
    # 注：此处曾有一条「不得出现领域词」的反向断言，已删除。它把唯一被验证有效的写法
    # （WorkBuddy 的 "This spans investment and finance, legal and compliance, ..."，
    # 即不完全枚举给具体锚点）挡在门外，等于用一个自造约束否掉了外部实证。领域锚点
    # 只属于 description，本段不列举即可——这是分工，不是禁令。


SKILL_PATH = PROJECT_ROOT / ".prismclaw" / "skills" / "recommend-experts" / "SKILL.md"


def _deployed_description() -> str:
    text = SKILL_PATH.read_text(encoding="utf-8")
    front = text.split("---", 2)[1]
    for line in front.splitlines():
        if line.startswith("description:"):
            return line.split(":", 1)[1].strip()
    raise AssertionError("recommend-experts/SKILL.md frontmatter 缺少 description")


def test_deployed_description_triggers_on_task_shape() -> None:
    """技能 description 是触发的唯一判据来源，按任务形态判定而非后果严重度。

    按「后果 / 规范 / 核验」判失败过一次：那要求模型评估自己产出的严重性，而模型
    系统性低估自身产出——13 页 NDA 审查三条判据全中，全程 0 次 ``search_plugins``。
    改成任务形态后，判的是任务表面特征，模型一眼可判。
    """
    description = _deployed_description()

    # 四类任务形态齐备：缺任意一类，整类任务都不会触发
    for shape in ("专业判断", "深入调研", "专业角色", "多角色协同"):
        assert shape in description, f"description 缺少任务形态：{shape}"

    # 反向断言：旧的后果型判据必须已经消失，不得两种判据并存
    for legacy in ("后果", "规范", "核验"):
        assert legacy not in description, f"description 仍保留后果型判据「{legacy}」"

    # 必须有领域锚点，且必须声明是「不完全」的。WorkBuddy 的实证写法是
    # "This spans investment and finance, legal and compliance, ..."：给具体锚点让模型
    # 对号入座，同时用 "spans" 表明列举不穷尽。纯抽象判据（只有四类形态）实测落不了地。
    assert "包括但不限于" in description, "description 缺少领域锚点或未声明列举不穷尽"
    assert description.count("、") >= 5, "description 的领域锚点过少，起不到对号入座的作用"


def test_tool_and_skill_descriptions_share_one_criteria_set() -> None:
    """工具描述与技能描述的判据必须同源，不得各说各话。

    工具描述是模型每轮在 ``<tools>`` 段必读的面：判据缺在这一侧，模型只知道手上有个
    「检索专家」的工具，不知道当前任务算不算需要专家——它不会因为别处写了判据就回头去看。
    所以四类形态必须在两侧同时出现。

    但两侧承载的重不同，不要求逐字相同：技能描述是判据的**完整**来源（四类形态 +
    领域锚点，供 skill_search 匹配与 <expert_discovery> 逐字嵌入）；工具描述要简洁干脆，
    只留判据骨架 + 动作。故此处只锁交集（四类形态），不锁领域清单。
    """
    skill = _deployed_description()
    tool = SearchExpertsTool.description

    for shape in ("专业判断", "深入调研", "特定专业角色", "多角色协同"):
        assert shape in skill, f"技能描述缺少任务形态：{shape}"
        assert shape in tool, f"工具描述缺少任务形态：{shape}，与技能描述不同源"

    # 工具描述必须显式禁止「凭通用知识直接作答」——这是唯一被打断过的错误行为，
    # 正面的「先查这里」拦不住已经在读输入的模型。
    assert "凭通用知识" in tool, "工具描述缺少禁令，模型没有理由中断「读 → 答」轨迹"

    # 反向断言：工具描述也不得回退到后果型判据，否则两侧并存的是两套判据。
    for legacy in ("后果型", "按规范", "需核验"):
        assert legacy not in tool, f"工具描述混入后果型判据「{legacy}」"
