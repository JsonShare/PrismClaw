from prismclaw.engine.execution.capabilities.catalog import (
    RuntimeCatalog,
    SkillCatalogEntry,
)
from prismclaw.engine.execution.capabilities.view import derive_skill_view
from prismclaw.engine.execution.state.streaming import _route_skill_hints
from prismclaw.engine.experts.scope import Scope
from prismclaw.schema.services.skills import SkillManifest


def _entry(
    name: str,
    owner: str,
) -> SkillCatalogEntry:
    return SkillCatalogEntry(
        name=name,
        description=f"{name} description",
        location=f"/{owner}/{name}/SKILL.md",
        instructions="",
        manifest=SkillManifest(name=name),
        expert_name=owner,
    )


def test_streaming_hints_exclude_other_package() -> None:
    """hints 只携带本作用域包内技能：他包同命中技能不得泄漏名称/描述（跨包隔离）。"""
    entries = [
        # 同包（test-expert-a）：作用域内，命中查询时进入 hints。
        _entry("shared-alpha", "test-expert-a"),
        _entry("shared-beta", "test-expert-a"),
        # 他包 canary：同样命中 "shared" 查询，但 owner 不在 tool_owners 内，
        # 按现实包边界（expert_name + tool_owners，见 test_skill_view.py）应被
        # derive_skill_view 剔除；若 hint 组装绕过 view 搜全目录，此处立刻泄漏。
        _entry("shared-secret", "test-expert-b"),
    ]
    catalog = RuntimeCatalog(skill_entries=tuple(entries))
    view = derive_skill_view(
        Scope(kind="expert", owner="test-expert-a", tool_owners=frozenset({"test-expert-a"})),
        catalog.list_skill_entries(),
    )

    hints = _route_skill_hints(
        user_message="shared",
        capability_catalog=catalog,
        view=view,
        workspace_path="/tmp",
    )

    rendered = "\n".join(hints)
    assert "shared-alpha" in rendered
    assert "shared-beta" in rendered
    assert "shared-secret" not in rendered
