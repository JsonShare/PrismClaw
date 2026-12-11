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
    SearchPluginsTool,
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
        name="contract-law",
        plugin={
            "name": "contract-law",
            "agentName": "contract-law",
            "expertType": "agent",
            "displayName": {"zh": "合同审查专家", "en": "Contract Law"},
            "displayDescription": {"zh": "审查合同风险条款", "en": "Review contracts"},
            "tags": [{"zh": "合同审查"}, "英文标签", ""],
        },
    )
    team = _write_package(
        root,
        name="legal-team",
        plugin={
            "name": "legal-team",
            "agentName": "legal-team-lead",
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
    ghost = _write_package(
        root, name="ghost", plugin={"name": "ghost", "agentName": "ghost-lead"}
    )

    entries = [
        _agent(single, "contract-law"),
        _agent(team, "legal-team-lead"),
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

    assert [item["id"] for item in results] == ["contract-law:contract-law", "legal-team:legal-team-lead"]
    by_id = {item["id"]: item for item in results}

    single = by_id["contract-law:contract-law"]
    assert single["name"] == "合同审查专家"
    assert single["description"] == "审查合同风险条款"
    assert single["scenarios"] == ["合同审查", "英文标签"]
    assert single["kind"] == "expert"
    assert single["package"] == "contract-law"

    # expertType=team 走 team 分支；displayName 为纯字符串时直接透传。
    team = by_id["legal-team:legal-team-lead"]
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
    tool = SearchPluginsTool(capability_catalog=_Catalog(entries))  # type: ignore[arg-type]

    result = await tool.execute({"_call_id": "call_1"}, _context(tmp_path))

    assert result.is_error is False
    payload = json.loads(result.content[0].text)
    assert set(payload) == {"results"}
    assert [item["id"] for item in payload["results"]] == [
        "contract-law:contract-law",
        "legal-team:legal-team-lead",
    ]


@pytest.mark.asyncio()
async def test_execute_with_empty_catalog_stays_well_formed(tmp_path: Path) -> None:
    tool = SearchPluginsTool(capability_catalog=_Catalog([]))  # type: ignore[arg-type]
    result = await tool.execute({"_call_id": "call_1"}, _context(tmp_path))
    assert json.loads(result.content[0].text) == {"results": []}


def _view(*, description: str | None) -> Any:
    by_name = (
        {} if description is None else {"recommend-experts": SimpleNamespace(description=description)}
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
        view=_view(description="检索并派发专家子代理"),
        tool_summaries=(("search_plugins", "列出专家包"),),
    )
    assert text == "`recommend-experts`：检索并派发专家子代理"
