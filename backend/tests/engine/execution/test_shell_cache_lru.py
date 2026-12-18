"""壳缓存键与容量（SDD-ARCH-001 步 4 / T8 / G7）。

锁三件事：
- 键由 workspace 事实、本轮可见集与身份/偏好/bootstrap 文本摘要组成，不渗入决策分量；
- 键覆盖 ``<tools>`` 段的直接输入（本轮可见集），可见集变化必须换新壳；
- IDENTITY.md / PREFERENCES.md / bootstrap 文本改动必须换键（缓存必失效）；
- 条目数受 LRU 上限约束，且命中会续期。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import cast

import pytest

from prismclaw.engine.execution.loop.deps import AgentRunnerDeps
from prismclaw.engine.execution.query._static_context_types import (
    ShellCacheKey,
    StaticTurnShellCache,
    StaticTurnShellSnapshot,
    _digest16,
    _shell_cache_key,
)
from prismclaw.schema.agent.types import RunRequest

_VISIBLE = {"read", "tool_search"}


def _snapshot() -> StaticTurnShellSnapshot:
    return cast(StaticTurnShellSnapshot, object())


def _request() -> SimpleNamespace:
    return SimpleNamespace(session_id="sess-1", workspace_id="ws-1")


def _deps(generation: int = 0) -> SimpleNamespace:
    return SimpleNamespace(
        expert=SimpleNamespace(lifecycle_manager=SimpleNamespace(generation=generation))
    )


def _key(
    *,
    generation: int = 0,
    discovered: set[str] | None = None,
    depth: int = 0,
    visible: set[str] | None = None,
    workspace_path: str = "/tmp/ws",
    effective_model: str = "m",
    skill_catalog_fingerprint: str = "",
    subagent_catalog_fingerprint: str = "",
    expert_id: str = "",
    expert_persona_digest: str = "",
    skill_view_fingerprint: str = "",
    identity_digest: str = "",
    preferences_digest: str = "",
    bootstrap_digest: str = "",
    expert_positioning_digest: str = "",
) -> ShellCacheKey:
    return _shell_cache_key(
        request=cast(RunRequest, _request()),
        tool_workspace_path=workspace_path,
        effective_model=effective_model,
        deps=cast(AgentRunnerDeps, _deps(generation)),
        skill_invocation=None,
        discovered_tools=discovered,
        subagent_depth=depth,
        visible_tool_names=set(_VISIBLE if visible is None else visible),
        skill_catalog_fingerprint=skill_catalog_fingerprint,
        subagent_catalog_fingerprint=subagent_catalog_fingerprint,
        expert_id=expert_id,
        expert_persona_digest=expert_persona_digest,
        skill_view_fingerprint=skill_view_fingerprint,
        identity_digest=identity_digest,
        preferences_digest=preferences_digest,
        bootstrap_digest=bootstrap_digest,
        expert_positioning_digest=expert_positioning_digest,
    )


def test_cache_key_is_eighteen_scalar_facts() -> None:
    key = _key()
    assert len(key) == 18
    # 第 7 位是 (skill_name, *allowed_tools)，无技能激活时为单元素空串元组
    assert key[6] == ("",)
    # 尾部四位是 identity / preferences / bootstrap 的文本摘要与包定位摘要
    assert key[14:] == ("", "", "", "")


def test_cache_key_varies_with_facts() -> None:
    base = _key()
    assert _key(generation=1) != base
    assert _key(discovered={"bash"}) != base
    assert _key(depth=1) != base
    # 18 元组逐位变化：workspace_path / effective_model / 两个目录指纹各变一次 → key 变
    assert _key(workspace_path="/tmp/other") != base
    assert _key(effective_model="other-model") != base
    assert _key(skill_catalog_fingerprint="skills-1") != base
    assert _key(subagent_catalog_fingerprint="agents-1") != base


def test_cache_key_varies_with_visible_tools() -> None:
    """``<tools>`` 段按可见集渲染，可见集变化必须取值不同（D14 回归）。"""
    base = _key()
    assert _key(visible={*_VISIBLE, "legal_lookup"}) != base
    assert _key(visible={"read"}) != base
    # 集合元素顺序不影响结果
    assert _key(visible={"tool_search", "read"}) == base


def test_cache_key_varies_with_expert_identity_and_persona() -> None:
    base = _key()
    assert _key(expert_id="writer") != base
    assert _key(expert_persona_digest="new-persona") != base
    assert _key(skill_view_fingerprint="other-view") != base


def test_cache_key_breaks_when_identity_preferences_bootstrap_text_changes() -> None:
    """改 IDENTITY.md / PREFERENCES.md / bootstrap 文本 → key 必须换（缓存失效重建）。

    摘要在调用点由结果文本算出（sha256[:16]，``_digest16``）；文本变 → 摘要变 →
    换键，否则缓存命中会冻结旧身份与旧项目约定。
    """
    base = _key(
        identity_digest=_digest16("身份 A"),
        preferences_digest=_digest16("偏好 A"),
        bootstrap_digest=_digest16("约定 A"),
    )
    assert (
        _key(
            identity_digest=_digest16("身份 B"),
            preferences_digest=_digest16("偏好 A"),
            bootstrap_digest=_digest16("约定 A"),
        )
        != base
    )
    assert (
        _key(
            identity_digest=_digest16("身份 A"),
            preferences_digest=_digest16("偏好 B"),
            bootstrap_digest=_digest16("约定 A"),
        )
        != base
    )
    assert (
        _key(
            identity_digest=_digest16("身份 A"),
            preferences_digest=_digest16("偏好 A"),
            bootstrap_digest=_digest16("约定 B"),
        )
        != base
    )
    # 文本不变 → 同键（摘要相同，缓存照常命中）
    assert (
        _key(
            identity_digest=_digest16("身份 A"),
            preferences_digest=_digest16("偏好 A"),
            bootstrap_digest=_digest16("约定 A"),
        )
        == base
    )


def test_cache_key_breaks_when_expert_positioning_changes() -> None:
    """改包定位（displayName.zh / profession.zh）→ key 必须换（P2-C②）。

    `<experts>` 目录行文案随包升级/改定位变化，只哈希包名的目录指纹盖不住
    ——定位摘要不进键会让壳缓存命中冻结旧目录行。
    """
    base = _key(expert_positioning_digest=_digest16("定位 A"))
    assert _key(expert_positioning_digest=_digest16("定位 B")) != base
    # 定位不变 → 同键
    assert _key(expert_positioning_digest=_digest16("定位 A")) == base


def test_expert_positioning_digest_tracks_positioning_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``_expert_positioning_digest`` 随 positioning 元组内容换值（接线不退化）。"""
    from prismclaw.engine.execution.capabilities.catalog import RuntimeCatalog
    from prismclaw.engine.execution.query import _catalog_builder
    from prismclaw.engine.execution.query._catalog_builder import (
        _expert_positioning_digest,
    )

    catalog = RuntimeCatalog()
    positioning: list[tuple[str, str, str]] = [("pkg", "测试包", "测试定位")]
    monkeypatch.setattr(
        _catalog_builder,
        "expert_package_positioning",
        lambda _catalog: tuple(positioning),
    )

    first = _expert_positioning_digest(catalog)
    assert first  # 非空目录 → 非空摘要（接线传 "" 即红）
    # 改定位文案（profession.zh）→ 换摘要
    positioning[0] = ("pkg", "测试包", "尽调定位")
    second = _expert_positioning_digest(catalog)
    assert second != first
    # 改展示名（displayName.zh）→ 也换摘要
    positioning[0] = ("pkg", "新展示名", "尽调定位")
    assert _expert_positioning_digest(catalog) != second
    # 定位不变 → 同摘要
    assert _expert_positioning_digest(catalog) == _expert_positioning_digest(catalog)
    # 空目录 → 空摘要（与「无此项」同键语义一致）
    monkeypatch.setattr(_catalog_builder, "expert_package_positioning", lambda _c: ())
    assert _expert_positioning_digest(catalog) == ""


def test_skill_catalog_fingerprint_includes_owner_identity() -> None:
    from prismclaw.engine.execution.capabilities.catalog import RuntimeCatalog, SkillCatalogEntry
    from prismclaw.engine.execution.query._static_context_types import (
        _skill_catalog_fingerprint,
    )
    from prismclaw.schema.services.skills import SkillManifest

    def catalog(owner: str) -> RuntimeCatalog:
        manifest = SkillManifest(name="shared")
        return RuntimeCatalog(
            skill_entries=(
                SkillCatalogEntry(
                    name="shared",
                    description="",
                    location="",
                    instructions="",
                    manifest=manifest,
                    expert_name=owner,
                ),
            )
        )

    assert _skill_catalog_fingerprint(catalog("alpha")) != _skill_catalog_fingerprint(
        catalog("beta")
    )


def test_lru_evicts_oldest_beyond_capacity() -> None:
    cache = StaticTurnShellCache(max_entries=3)
    keys = [_key(discovered={name}) for name in ("a", "b", "c", "d")]
    for key in keys:
        cache.put(key, _snapshot())

    assert len(cache.entries) == 3
    assert keys[0] not in cache.entries
    assert keys[3] in cache.entries


def test_lru_get_refreshes_recency() -> None:
    cache = StaticTurnShellCache(max_entries=2)
    k1, k2, k3 = (_key(discovered={name}) for name in ("a", "b", "c"))
    cache.put(k1, _snapshot())
    cache.put(k2, _snapshot())

    assert cache.get(k1) is not None  # k1 续期，k2 成为最旧
    cache.put(k3, _snapshot())

    assert k1 in cache.entries
    assert k2 not in cache.entries
    assert k3 in cache.entries


def test_put_existing_key_does_not_grow() -> None:
    cache = StaticTurnShellCache(max_entries=2)
    k1 = _key(discovered={"a"})
    cache.put(k1, _snapshot())
    cache.put(k1, _snapshot())
    assert len(cache.entries) == 1


def test_identity_or_bootstrap_change_rebuilds_shell_end_to_end(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """StaticContextBuilder.build 端到端：改 identity / bootstrap 文本必换键重建壳。

    仿 ``test_expert_prompt_context`` 的 persona 失效用例（``shell_cache.entries``
    断言），但走 build() 全路径、只换 identity / bootstrap 文本。钉住接线不回退
    传 ""：digest 与壳内容都必须吃 build() 算出的真实文本——若接线退化为传 ""，
    键不变（缓存命中、entries 不涨）或壳内不含新文本，本用例即红。
    """
    import asyncio

    from prismclaw.engine.execution.capabilities.catalog import RuntimeCatalog
    from prismclaw.engine.execution.query.context_preparation import StaticContextBuilder
    from prismclaw.engine.experts.scope import Scope
    from prismclaw.engine.toolkit.registry.registry import ToolRegistry
    from prismclaw.engine.toolkit.registry.tool_runtime import Tool
    from prismclaw.schema.agent.session import SessionHeader
    from prismclaw.schema.session.types import SessionTree

    texts = {"identity": "身份 A", "bootstrap": "项目约定 A"}

    monkeypatch.setattr(
        "prismclaw.engine.execution.query.context_preparation.build_identity_text",
        lambda: texts["identity"],
    )
    monkeypatch.setattr(
        "prismclaw.engine.execution.query.context_preparation.build_preferences_text",
        lambda: "Base preferences",
    )

    class _Tool:
        name = "read"
        description = "Read files"
        parameters = {"type": "object", "properties": {}}
        tool_class = "read"
        effect_class = "pure_read"
        expert_name = None

    registry = ToolRegistry()
    registry.register(cast(Tool, _Tool()))
    catalog = RuntimeCatalog(tool_registry=registry)

    async def get_bootstrap(_session_id: str) -> str:
        return texts["bootstrap"]

    deps = SimpleNamespace(
        tools=registry,
        capability_catalog=catalog,
        context_bootstrap_provider=SimpleNamespace(get_bootstrap=get_bootstrap),
        static_shell_cache=StaticTurnShellCache(),
        expert=SimpleNamespace(lifecycle_manager=SimpleNamespace(generation=0)),
        config=SimpleNamespace(
            context=SimpleNamespace(budget=SimpleNamespace(), compaction=SimpleNamespace())
        ),
        ports=None,
        session_queue=object(),
    )
    request = SimpleNamespace(
        session_id="sess-shell-e2e",
        workspace_id="ws-1",
        agent_id="agent-1",
        task_spec=None,
    )
    tree = SessionTree(
        header=SessionHeader(
            id="sess-shell-e2e",
            workspace_id="ws-1",
            agent_id="agent-1",
            expert_id=None,
        )
    )

    async def _build():
        return await StaticContextBuilder().build(
            request=cast(RunRequest, request),
            deps=cast(AgentRunnerDeps, deps),
            tree=tree,
            tool_workspace_path="/tmp/ws",
            effective_model="shell-e2e-model",
            visible_tool_names={"read"},
            session_scope=Scope(kind="none"),
        )

    first = asyncio.run(_build())
    # 钉住接线不回退传 ""：真实文本必须进壳（传 "" 时这两条断言即红）
    assert "身份 A" in first.frozen_result.text
    assert "项目约定 A" in first.frozen_result.text
    assert len(deps.static_shell_cache.entries) == 1

    # 改 identity 文本 → 换键重建壳
    texts["identity"] = "身份 B"
    second = asyncio.run(_build())
    assert "身份 B" in second.frozen_result.text
    assert "身份 A" not in second.frozen_result.text
    assert second.frozen_result.text != first.frozen_result.text
    assert len(deps.static_shell_cache.entries) == 2

    # 改 bootstrap 文本 → 换键重建壳
    texts["bootstrap"] = "项目约定 B"
    third = asyncio.run(_build())
    assert "项目约定 B" in third.frozen_result.text
    assert "项目约定 A" not in third.frozen_result.text
    assert len(deps.static_shell_cache.entries) == 3

    # 文本不变 → 同键命中，不再增长
    hit = asyncio.run(_build())
    assert hit.frozen_result.text == third.frozen_result.text
    assert len(deps.static_shell_cache.entries) == 3
