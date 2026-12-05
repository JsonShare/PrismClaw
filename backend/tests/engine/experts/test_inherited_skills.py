"""全局基础技能单次加载与注册的回归测试。

期望契约：
- ``extra_skill_dirs`` 在装配层统一扫描，产物只进入 ``result.global_skills``。
- ``expert.skills`` 只含本包自有技能。
- catalog 中基础技能只注册一次，``expert_name is None``（全局能力）。
- 裸名激活可解析，专家技能仍使用 ``owner:name`` 作为策略身份。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from prismclaw.assembly.experts.load_wiring import assemble_expert_load_result
from prismclaw.engine.execution.capabilities.catalog import (
    RuntimeCatalog,
    SkillCatalogEntry,
)
from prismclaw.engine.execution.capabilities.extension_manager import ExtensionManager
from prismclaw.engine.execution.capabilities.view import derive_skill_view
from prismclaw.engine.experts.loading.load_result import PackageLoadResult
from prismclaw.engine.experts.registry.expert_registry import ExpertRegistry
from prismclaw.engine.experts.scope import Scope
from prismclaw.infra.config.capability_policy import CapabilityPolicySnapshot
from prismclaw.runtime.skills import discovery as skill_discovery
from prismclaw.schema.agent.domains import SkillSource
from prismclaw.schema.services.skills import SkillManifest

BACKEND_ROOT = Path(__file__).resolve().parents[3]
BASE_SKILLS_ROOT = BACKEND_ROOT / ".prismclaw" / "skills"


def _write_skill(skills_dir: Path, name: str) -> None:
    target = skills_dir / name
    target.mkdir(parents=True, exist_ok=True)
    (target / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {name} 描述\n---\n# {name}\n",
        encoding="utf-8",
    )


def _write_expert(experts_dir: Path, name: str, own_skill: str) -> None:
    root = experts_dir / name
    (root / ".plugin").mkdir(parents=True, exist_ok=True)
    (root / "agents").mkdir(parents=True, exist_ok=True)
    manifest = {
        "name": name,
        "version": "1.0.0",
        "description": f"{name} package description",
        "expertType": "agent",
        "agentName": f"{name}-lead",
        "displayName": {"en": name, "zh": name},
        "profession": {"en": name, "zh": name},
        "displayDescription": {
            "en": f"{name} description for testing inherited skill handling",
            "zh": "用于验证基础技能继承行为的中文描述，覆盖专业能力和输出边界。",
        },
        "avatar": "avatars/lead.png",
        "categoryId": "test",
        "categoryName": "测试分组",
        "tags": ["test", "demo", "expert"],
        "quickPrompts": [
            {"en": "Start", "zh": "开始"},
            {"en": "Continue", "zh": "继续"},
            {"en": "Wrap up", "zh": "收尾"},
        ],
        "members": [],
    }
    (root / ".plugin" / "plugin.json").write_text(
        json.dumps(manifest), encoding="utf-8"
    )
    (root / "agents" / f"{name}-lead.md").write_text(
        f"---\nname: {name}-lead\ndescription: {name} lead agent\n---\n"
        f"{name} persona prompt\n",
        encoding="utf-8",
    )
    _write_skill(root / "skills", own_skill)


@pytest.fixture
def loaded(tmp_path: Path) -> tuple[Path, Path]:
    """两个专家包 + 一份全局基础技能，走真实加载与注册链路。"""
    experts_dir = tmp_path / "experts"
    base_skills = tmp_path / "base-skills"
    experts_dir.mkdir()
    base_skills.mkdir()
    _write_expert(experts_dir, "alpha-law", "alpha-playbook")
    _write_expert(experts_dir, "beta-med", "beta-playbook")
    _write_skill(base_skills, "pdf")
    return experts_dir, base_skills


async def _build_catalog(
    experts_dir: Path, base_skills: Path
) -> tuple[PackageLoadResult, RuntimeCatalog]:
    result = await assemble_expert_load_result(
        directories=[experts_dir],
        extra_skill_dirs=[base_skills],
    )
    manager = ExtensionManager()
    manager.load_from_load_result(result)
    entries = [
        SkillCatalogEntry(
            name=d.manifest.name,
            description=d.manifest.description or "",
            location=d.manifest.file_path or "",
            instructions=d.manifest.body or "",
            manifest=d.manifest,
            expert_name=d.expert_name,
        )
        for d in manager.iter_skill_descriptors()
    ]
    return result, RuntimeCatalog(skill_entries=tuple(entries))


@pytest.mark.asyncio
async def test_global_skills_not_listed_as_expert_own_skills(loaded: tuple[Path, Path]) -> None:
    """专家技能清单不得混入全局基础技能。"""
    experts_dir, base_skills = loaded
    result, _catalog = await _build_catalog(experts_dir, base_skills)

    alpha = next(p for p in result.enabled if p.name == "alpha-law")
    own_names = {s.name for s in alpha.skills}
    assert own_names == {"alpha-playbook"}, (
        f"expert.skills 混入了非本包技能: {sorted(own_names)}"
    )


@pytest.mark.asyncio
async def test_global_skills_scan_once_and_register_once(
    loaded: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """两个专家只共享一次基础目录扫描和一份全局描述符。"""
    experts_dir, base_skills = loaded
    scan_roots: list[Path] = []
    original_scanner = skill_discovery._scan_skills_directory_frontmatter_only

    def counted_scanner(root: Path, **kwargs: int) -> list[SkillManifest]:
        scan_roots.append(root)
        return original_scanner(root, **kwargs)

    monkeypatch.setattr(
        skill_discovery,
        "_scan_skills_directory_frontmatter_only",
        counted_scanner,
    )
    result = await assemble_expert_load_result(
        directories=[experts_dir],
        extra_skill_dirs=[base_skills, base_skills],
    )

    assert scan_roots.count(base_skills.resolve()) == 1
    assert len(scan_roots) == 3
    assert [skill.name for skill in result.global_skills] == ["pdf"]
    assert {skill.name for expert in result.enabled for skill in expert.skills} == {
        "alpha-playbook",
        "beta-playbook",
    }

    manager = ExtensionManager()
    manager.load_from_load_result(result)
    global_descriptors = [
        descriptor
        for descriptor in manager.iter_skill_descriptors()
        if descriptor.expert_name is None
    ]
    assert len(global_descriptors) == 1
    assert global_descriptors[0].manifest.name == "pdf"
    assert global_descriptors[0].origin == SkillSource.BUNDLED.value

    registry = ExpertRegistry(result.all_experts, global_skills=result.global_skills)
    assert set(registry.known_ids("skill")) == {
        "pdf",
        "alpha-law:alpha-playbook",
        "beta-med:beta-playbook",
    }


@pytest.mark.asyncio
async def test_base_skill_registered_once_as_global(loaded: tuple[Path, Path]) -> None:
    """基础技能在 catalog 中只应有一份，且不属于任何专家。"""
    experts_dir, base_skills = loaded
    _result, catalog = await _build_catalog(experts_dir, base_skills)

    pdf_entries = [
        e for e in catalog.list_skill_entries() if e.name.split(":")[-1] == "pdf"
    ]
    assert len(pdf_entries) == 1, (
        f"基础技能被复制了 {len(pdf_entries)} 份: {[e.name for e in pdf_entries]}"
    )
    assert pdf_entries[0].expert_name is None, (
        f"基础技能被错误归属到专家: {pdf_entries[0].expert_name}"
    )
    assert pdf_entries[0].name == "pdf", (
        f"基础技能不应拼接专家前缀: {pdf_entries[0].name}"
    )


@pytest.mark.asyncio
async def test_bare_name_activation_is_not_ambiguous(loaded: tuple[Path, Path]) -> None:
    """裸名激活基础技能必须可解析（此前命中多份副本导致 ambiguous）。"""
    experts_dir, base_skills = loaded
    _result, catalog = await _build_catalog(experts_dir, base_skills)

    resolution = catalog.resolve_skill_reference("pdf")
    assert resolution.kind == "resolved", f"裸名激活失败: kind={resolution.kind}"
    assert resolution.entry is not None


@pytest.mark.asyncio
async def test_own_skill_uses_bare_name_with_expert_identity(loaded: tuple[Path, Path]) -> None:
    """自有技能保持裸名，专家归属由 entry 独立携带。"""
    experts_dir, base_skills = loaded
    _result, catalog = await _build_catalog(experts_dir, base_skills)

    resolution = catalog.resolve_skill_reference("alpha-playbook")
    assert resolution.kind == "resolved"
    assert resolution.entry is not None
    assert resolution.entry.name == "alpha-playbook"
    assert resolution.entry.expert_name == "alpha-law"


@pytest.mark.asyncio
async def test_shipped_global_skills_load_and_register_exactly_once() -> None:
    """真实内置技能目录只形成一份全局清单与描述符；数量按装配重算，不写快照。"""
    result = await assemble_expert_load_result(
        directories=[],
        extra_skill_dirs=[BASE_SKILLS_ROOT],
    )

    assert not result.errors
    expected_names = {skill.name for skill in result.global_skills}
    assert len(result.global_skills) == len(expected_names)

    manager = ExtensionManager()
    manager.load_from_load_result(result)
    global_descriptors = [
        descriptor
        for descriptor in manager.iter_skill_descriptors()
        if descriptor.expert_name is None
    ]
    assert {descriptor.manifest.name for descriptor in global_descriptors} == expected_names
    assert len(global_descriptors) == len(expected_names)

    entries = [
        SkillCatalogEntry(
            name=descriptor.manifest.name,
            description=descriptor.manifest.description,
            location=descriptor.manifest.file_path or "",
            instructions=descriptor.manifest.body or "",
            manifest=descriptor.manifest,
        )
        for descriptor in global_descriptors
    ]
    view = derive_skill_view(
        Scope(kind="none"),
        entries,
        policy=CapabilityPolicySnapshot(version=1, states={}),
    )
    assert set(view.surface.by_name) == expected_names
    assert all(":" not in name for name in view.surface.by_name)
