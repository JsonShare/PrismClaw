"""流程 B（专家包委派）的解析与派发作用域契约。

覆盖 spec2 §6 的解析层断言：
- `agent_name` 填专家包名 → `resolve_package_lead_entry` 当次解析 lead 条目；
- 派发作用域 `build_dispatch_scope` 按 lead `preload_skills` 收窄 allowlist；
- 流程 A（scope.kind != "none"）下包名寻址仍受归属闸门约束；
- 不可解析（缺 plugin.json / 缺 agentName / 无匹配 lead）→ 未知名报错，不降级；
- 核心子代理与 canonical `pkg:lead` 解析不受影响。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from prismclaw.engine.experts.scope import UNRESTRICTED_SURFACE, Scope, build_dispatch_scope
from prismclaw.engine.subagent.definition.manifest import AgentManifest
from prismclaw.engine.subagent.tool import SubAgentTool
from prismclaw.engine.toolkit.registry.tool_runtime import ToolContext
from prismclaw.schema.config.config import SubAgentConfig


def _write_package(
    root: Path,
    *,
    name: str,
    agent_name: str,
    expert_type: str = "agent",
    preload: tuple[str, ...] = (),
) -> Path:
    package = root / name
    manifest_dir = package / ".plugin"
    manifest_dir.mkdir(parents=True)
    (manifest_dir / "plugin.json").write_text(
        json.dumps({"name": name, "agentName": agent_name, "expertType": expert_type}),
        encoding="utf-8",
    )
    return package


def _entry(package: Path, agent: str, *, preload: tuple[str, ...] = ()) -> SimpleNamespace:
    return SimpleNamespace(
        name=f"{package.name}:{agent}",
        description="d",
        expert_name=package.name,
        expert_root=package,
        manifest=AgentManifest(name=agent, description="d", skills=list(preload)),
    )


class _Catalog:
    def __init__(self, entries: list[SimpleNamespace]) -> None:
        self._entries = entries

    def get_agent_entry(self, name: str, *, expert_name: str | None = None) -> object | None:
        return next((e for e in self._entries if e.name == name), None)

    def list_agent_entries(self) -> list:
        return self._entries

    def count_agent_entries(self) -> int:
        return len(self._entries)


def _ctx(scope: Scope | None = None) -> ToolContext:
    return ToolContext(
        workspace_id="w",
        workspace_path=Path("/tmp"),
        session_scope=scope,
        capability_catalog=None,
    )


def _tool(entries: list[SimpleNamespace]) -> SubAgentTool:
    # executor 为 stub：本文件只验证解析与派发作用域，放行后的执行不在范围内。
    return SubAgentTool(
        executor=SimpleNamespace(),
        registry=SimpleNamespace(),
        settings=SubAgentConfig(),
        capability_catalog=_Catalog(entries),
    )


def _spawn(tool: SubAgentTool, agent_name: str, scope: Scope | None) -> object:
    try:
        return asyncio.run(
            tool.execute(
                {"_call_id": "c1", "agents": [{"agent_name": agent_name, "task": "t"}]},
                _ctx(scope),
            )
        )
    except Exception as exc:  # noqa: BLE001 - 放行后的执行失败不是被测目标
        return SimpleNamespace(
            is_error=True,
            content=[SimpleNamespace(text=f"execution-stage: {exc!r}")],
        )


def _text(res: object) -> str:
    return res.content[0].text if getattr(res, "content", None) else ""


@pytest.fixture()
def _spy_dispatch(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, object]]:
    captured: list[dict[str, object]] = []
    original = build_dispatch_scope

    def spy(**kwargs: object) -> object:
        captured.append(kwargs)
        return original(**kwargs)

    monkeypatch.setattr("prismclaw.engine.experts.scope.build_dispatch_scope", spy)
    return captured


def test_package_name_resolves_and_dispatches_with_lead_preloads(
    tmp_path: Path,
    _spy_dispatch: list[dict[str, object]],
) -> None:
    package = _write_package(tmp_path, name="pkg-x", agent_name="lead-x")
    tool = _tool([_entry(package, "lead-x", preload=("技能A", "技能B"))])

    res = _spawn(tool, "pkg-x", Scope(kind="none", tool_surface=UNRESTRICTED_SURFACE))

    assert "未找到子代理" not in _text(res)
    assert "agent_scope_denied" not in _text(res)
    assert _spy_dispatch, "包名寻址必须走到 build_dispatch_scope"
    kwargs = _spy_dispatch[-1]
    assert kwargs["owner"] == "pkg-x"
    assert kwargs["expert_type"] == "agent"
    assert kwargs["allowlist"] == frozenset({"技能A", "技能B"})
    assert kwargs["member"] is False


def test_canonical_expert_agent_name_still_resolves(
    tmp_path: Path,
    _spy_dispatch: list[dict[str, object]],
) -> None:
    package = _write_package(tmp_path, name="pkg-y", agent_name="lead-y")
    tool = _tool([_entry(package, "lead-y", preload=("技能C",))])

    res = _spawn(tool, "pkg-y:lead-y", Scope(kind="none", tool_surface=UNRESTRICTED_SURFACE))

    assert "未找到子代理" not in _text(res)
    assert _spy_dispatch and _spy_dispatch[-1]["owner"] == "pkg-y"


def test_flow_a_foreign_package_denied_at_dispatch(tmp_path: Path) -> None:
    # 流程 A（kind=expert）下包名寻址命中后仍受归属闸门约束，不放行到别的包。
    package = _write_package(tmp_path, name="pkg-z", agent_name="lead-z")
    tool = _tool([_entry(package, "lead-z")])
    scope = Scope(
        kind="expert",
        owner="other-pkg",
        tool_surface=UNRESTRICTED_SURFACE,
        tool_owners=frozenset({"other-pkg"}),
    )
    res = _spawn(tool, "pkg-z", scope)
    assert "agent_scope_denied:pkg-z" in _text(res)


def test_unresolvable_package_reports_unknown_without_fallback(tmp_path: Path) -> None:
    # 缺 plugin.json：无法定位 lead → 未知名报错；不得降级到别的包。
    broken = tmp_path / "broken-pkg"
    broken.mkdir()
    # 有 plugin.json 但 catalog 里的条目名后缀与 agentName 对不上：同样不可解析。
    ghost = _write_package(tmp_path, name="ghost", agent_name="ghost-lead")
    tool = _tool([_entry(broken, "broken-pkg"), _entry(ghost, "not-the-lead")])

    res = _spawn(tool, "broken-pkg", Scope(kind="none", tool_surface=UNRESTRICTED_SURFACE))
    assert "未找到子代理 'broken-pkg'" in _text(res)

    res2 = _spawn(tool, "ghost", Scope(kind="none", tool_surface=UNRESTRICTED_SURFACE))
    assert "未找到子代理 'ghost'" in _text(res2)


def test_core_agent_resolution_unchanged(_spy_dispatch: list[dict[str, object]]) -> None:
    core = SimpleNamespace(
        name="explorer",
        description="d",
        expert_name=None,
        expert_root=None,
        manifest=AgentManifest(name="explorer", description="d"),
    )
    tool = _tool([core])

    res = _spawn(tool, "explorer", None)

    assert "未找到子代理" not in _text(res)
    assert "agent_scope_denied" not in _text(res)
