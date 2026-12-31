"""activate_skill 旁路转正：包名指称失败 → 专家推荐候选（metadata 卡片通道）。

被测行为（skill_activate._activation_failure_result）：
1. 模型拿专家包名/展示名当技能名激活时，错误结果携带
   ``metadata.expert_recommendation.recommended``（由
   ``matching_expert_package_candidates`` 精确指称判定产出），
   错误文本告知模型已推送候选；
2. 子代理不推卡（卡片是根代理交互面），保持纯错误；
3. 非包名指称失败不产生 metadata，不臆造推荐。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from prismclaw.engine.execution.capabilities.catalog import (
    AgentCatalogEntry,
    RuntimeCatalog,
    SkillCatalogEntry,
)
from prismclaw.engine.execution.skills.runtime import SkillRuntime
from prismclaw.engine.experts.scope import UNRESTRICTED_SURFACE, Scope
from prismclaw.engine.toolkit.builtin.skill_activate import ActivateSkillTool
from prismclaw.engine.toolkit.registry.discovery import matching_expert_package_candidates
from prismclaw.engine.toolkit.registry.tool_runtime import ToolContext
from prismclaw.schema.services.skills import SkillManifest

_PACKAGE = "criminal-defense"
_DISPLAY_NAME = "刑辩专家"


def _expert_root(tmp_path: Path) -> Path:
    """最小专家包根：plugin.json 只需 agentName 供 lead 定位。"""
    root = tmp_path / _PACKAGE
    (root / ".plugin").mkdir(parents=True)
    (root / ".plugin" / "plugin.json").write_text(
        json.dumps(
            {
                "agentName": "lead",
                "displayName": {"zh": _DISPLAY_NAME, "en": "Criminal Defense"},
                "displayDescription": {"zh": "刑事辩护专家"},
                "profession": {"zh": "刑事律师"},
                "tags": [],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return root


def _catalog(root: Path) -> RuntimeCatalog:
    skill = SkillCatalogEntry(
        name="consult",
        description="consult",
        location="",
        instructions="",
        manifest=SkillManifest(name="consult", body="BODY"),
        expert_name=_PACKAGE,
    )
    agent = AgentCatalogEntry(
        name=f"{_PACKAGE}:lead",
        description="lead",
        manifest=object(),
        expert_name=_PACKAGE,
        expert_root=root,
    )
    return RuntimeCatalog(skill_entries=(skill,), agent_entries=(agent,))


def _ctx(catalog: RuntimeCatalog, *, subagent: bool = False) -> ToolContext:
    return ToolContext(
        workspace_id="w",
        workspace_path=Path("/tmp"),
        session_scope=Scope(
            kind="expert",
            tool_surface=UNRESTRICTED_SURFACE,
            tool_owners=frozenset({_PACKAGE}),
            member=False,
        ),
        subagent_depth=1 if subagent else 0,
        capability_catalog=catalog,
    )


def _run(catalog: RuntimeCatalog, context: ToolContext, requested: str) -> object:
    tool = ActivateSkillTool(skill_runtime=SkillRuntime(capability_catalog=catalog))
    return asyncio.run(tool.execute({"skill_name": requested}, context))


def test_package_name_failure_pushes_recommendation(tmp_path: Path) -> None:
    catalog = _catalog(_expert_root(tmp_path))
    res = _run(catalog, _ctx(catalog), _PACKAGE)
    assert res.is_error
    recommended = res.metadata["expert_recommendation"]["recommended"]
    assert len(recommended) == 1
    assert recommended[0]["package"] == _PACKAGE
    assert recommended[0]["name"] == _DISPLAY_NAME
    text = res.content[0].text
    assert "已把专家包「" + _DISPLAY_NAME + "」" in text
    assert "不要重复尝试激活该包" in text
    # 错误文本仍保留归属校验可读信息（可见技能清单）
    assert f"{_PACKAGE}:consult" in text


def test_display_name_failure_also_matches(tmp_path: Path) -> None:
    catalog = _catalog(_expert_root(tmp_path))
    res = _run(catalog, _ctx(catalog), _DISPLAY_NAME)
    assert res.is_error
    recommended = res.metadata["expert_recommendation"]["recommended"]
    assert recommended[0]["package"] == _PACKAGE


def test_subagent_failure_keeps_pure_error(tmp_path: Path) -> None:
    catalog = _catalog(_expert_root(tmp_path))
    res = _run(catalog, _ctx(catalog, subagent=True), _PACKAGE)
    assert res.is_error
    assert res.metadata is None or "expert_recommendation" not in res.metadata
    # 错误文本仍保留包名澄清，只是不带推送话术
    assert f"{_PACKAGE} 是专家包" in res.content[0].text


def test_non_package_name_failure_keeps_pure_error(tmp_path: Path) -> None:
    catalog = _catalog(_expert_root(tmp_path))
    res = _run(catalog, _ctx(catalog), "totally-unknown-skill")
    assert res.is_error
    assert res.metadata is None or "expert_recommendation" not in res.metadata


def test_matching_is_exact_reference_only(tmp_path: Path) -> None:
    """精确指称判定：包名/展示名（大小写不敏感）命中；前缀/子串不命中。"""
    catalog = _catalog(_expert_root(tmp_path))
    matched = matching_expert_package_candidates(_PACKAGE.upper(), catalog)
    assert [c["package"] for c in matched] == [_PACKAGE]
    assert matching_expert_package_candidates("刑辩", catalog) == []
    assert matching_expert_package_candidates("criminal", catalog) == []
    assert matching_expert_package_candidates("  ", catalog) == []
    assert matching_expert_package_candidates(_PACKAGE, RuntimeCatalog()) == []
