"""Shipped expert packages must all validate against the current contract."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from prismclaw.assembly.experts.load_wiring import assemble_expert_load_result
from prismclaw.engine.execution.capabilities.extension_manager import ExtensionManager
from prismclaw.engine.experts.manifest.expert_schema import validate_expert_package

BACKEND_ROOT = Path(__file__).resolve().parents[3]
EXPERTS_ROOT = BACKEND_ROOT / ".prismclaw" / "experts"
VALID_EXPERT_FIXTURE = Path(__file__).parents[2] / "fixtures" / "expert_packages" / "valid-agent"


def _copy_valid_expert(tmp_path: Path) -> Path:
    package = tmp_path / "valid-agent"
    shutil.copytree(VALID_EXPERT_FIXTURE, package)
    return package


def _write_skill(skills_dir: Path, name: str) -> None:
    skill_dir = skills_dir / name
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {name} description\n---\n# {name}\n",
        encoding="utf-8",
    )


def _write_agent(agents_dir: Path, name: str) -> None:
    agents_dir.mkdir(parents=True, exist_ok=True)
    (agents_dir / f"{name}.md").write_text(
        f"---\nname: {name}\ndescription: {name} description\n---\n{name} prompt\n",
        encoding="utf-8",
    )


def _write_declarations(package: Path, **declarations: list[str]) -> None:
    manifest_path = package / ".plugin" / "plugin.json"
    raw: dict[str, Any] = json.loads(manifest_path.read_text(encoding="utf-8"))
    raw.update(declarations)
    manifest_path.write_text(json.dumps(raw), encoding="utf-8")


def test_all_shipped_packages_validate() -> None:
    assert EXPERTS_ROOT.is_dir(), f"expert packages missing at {EXPERTS_ROOT}"

    packages = sorted(path for path in EXPERTS_ROOT.iterdir() if path.is_dir())
    validated: list[str] = []
    for package in packages:
        raw: dict[str, Any] = json.loads(
            (package / ".plugin" / "plugin.json").read_text(encoding="utf-8")
        )
        validate_expert_package(package, raw)
        # 头像文件必须真实存在（schema 只查路径形态，此处补文件存在性）
        avatar_rel = raw.get("avatar", "")
        if avatar_rel:
            avatar_path = package / avatar_rel
            assert avatar_path.is_file(), f"{package.name}: 头像文件不存在 {avatar_rel}"
        # 每包至少 1 个技能
        skills_dir = package / "skills"
        skill_count = sum(1 for d in skills_dir.iterdir() if d.is_dir()) if skills_dir.is_dir() else 0
        assert skill_count >= 1, f"{package.name}: 技能数为 {skill_count}"
        validated.append(package.name)

    assert validated == [package.name for package in packages]


def test_personal_team_offline_package_check_has_no_errors() -> None:
    script = EXPERTS_ROOT / "family-team" / "scripts" / "check_package.py"
    completed = subprocess.run(
        [sys.executable, str(script), "--json"],
        check=False,
        capture_output=True,
        text=True,
    )
    payload = json.loads(completed.stdout)

    assert completed.returncode == 0, payload["errors"]
    assert payload["ok"] is True
    assert payload["errors"] == []


def test_personal_team_check_rejects_legacy_member_name(tmp_path: Path) -> None:
    package = tmp_path / "personal-team"
    shutil.copytree(
        EXPERTS_ROOT / "family-team",
        package,
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    manifest_path = package / ".plugin" / "plugin.json"
    raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    raw["members"][0]["name"] = raw["members"][0]["displayName"]
    manifest_path.write_text(json.dumps(raw), encoding="utf-8")
    script = package / "scripts" / "check_package.py"

    completed = subprocess.run(
        [sys.executable, str(script), "--package-root", str(package), "--json"],
        check=False,
        capture_output=True,
        text=True,
    )
    payload = json.loads(completed.stdout)

    assert completed.returncode == 1
    assert any(
        "consultation-lead.name is not a current member field" in error
        for error in payload["errors"]
    )


@pytest.mark.asyncio
async def test_shipped_expert_skills_have_stable_qualified_identities() -> None:
    result = await assemble_expert_load_result(directories=[EXPERTS_ROOT])
    assert not result.errors

    manager = ExtensionManager()
    manager.load_from_load_result(result)
    descriptors = [
        descriptor
        for descriptor in manager.iter_skill_descriptors()
        if descriptor.expert_name is not None and descriptor.manifest is not None
    ]
    identities = {(descriptor.expert_name, descriptor.manifest.name) for descriptor in descriptors}

    # 数量按真实装配重算：contract-dispute-team 整合 4 个推理技能后包内总数已变化，
    # 硬编码快照会把正常内容迁移误报为回归。这里守「身份唯一且装配一致」。
    expected_identities = {
        (loaded.name, skill.name) for loaded in result.enabled for skill in loaded.skills
    }
    assert descriptors
    assert len(descriptors) == len(identities)
    assert identities == expected_identities
    assert all(":" not in descriptor.manifest.name for descriptor in descriptors)


@pytest.mark.asyncio
async def test_no_declaration_loads_all_from_default_dirs(tmp_path: Path) -> None:
    package = _copy_valid_expert(tmp_path)
    _write_skill(package / "skills", "alpha")
    _write_skill(package / "skills", "beta")
    _write_declarations(package, skills=None, agents=None)

    result = await assemble_expert_load_result(
        directories=[tmp_path], data_base_dir=tmp_path / "data"
    )

    assert result.errors == []
    assert len(result.enabled) == 1
    loaded = result.enabled[0]
    assert {skill.name for skill in loaded.skills} == {"alpha", "beta"}
    assert [agent.name for agent in loaded.agents] == ["valid-agent"]


@pytest.mark.asyncio
async def test_missing_declared_skill_is_pruned_but_expert_stays_available(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    package = _copy_valid_expert(tmp_path)
    _write_skill(package / "skills", "alpha")
    _write_skill(package / "skills", "beta")
    _write_declarations(
        package,
        skills=["./skills/alpha", "./skills/beta"],
        agents=["./agents/valid-agent.md"],
    )
    shutil.rmtree(package / "skills" / "beta")
    agent_path = package / "agents" / "valid-agent.md"
    agent_path.write_text(
        agent_path.read_text(encoding="utf-8").replace(
            "max_turns: 150",
            "preload_skills: [alpha, beta]",
        ),
        encoding="utf-8",
    )

    with caplog.at_level("WARNING"):
        result = await assemble_expert_load_result(
            directories=[tmp_path], data_base_dir=tmp_path / "data"
        )

    assert result.errors == []
    assert len(result.enabled) == 1
    loaded_agent = result.enabled[0].agents[0]
    assert {skill.name for skill in result.enabled[0].skills} == {"alpha"}
    assert loaded_agent.preload_skills == ["alpha"]
    assert "beta" in caplog.text
    assert str(package / "skills" / "beta") in caplog.text


@pytest.mark.asyncio
async def test_missing_declared_agent_path_still_rejects_package(tmp_path: Path) -> None:
    package = _copy_valid_expert(tmp_path)
    declaration = ["./agents/missing.md"]
    _write_declarations(package, agents=declaration)

    result = await assemble_expert_load_result(
        directories=[tmp_path], data_base_dir=tmp_path / "data"
    )

    assert result.enabled == []
    assert len(result.errors) == 1
    error = result.errors[0]
    assert error.type == "MANIFEST_INVALID"
    assert str(package / declaration[0]) in (error.message or "")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("skill_declaration", "agent_declaration", "expected_uncovered"),
    [
        (
            ["./skills/alpha"],
            ["./agents/valid-agent.md"],
            {"undeclared_skills": ["beta"], "undeclared_agents": ["helper"]},
        ),
        (
            [],
            ["./agents"],
            {"undeclared_skills": ["alpha", "beta"], "undeclared_agents": []},
        ),
        (
            ["./skills"],
            [],
            {"undeclared_skills": [], "undeclared_agents": ["helper", "valid-agent"]},
        ),
    ],
)
async def test_incomplete_declaration_rejects_package(
    skill_declaration: list[str],
    agent_declaration: list[str],
    expected_uncovered: dict[str, list[str]],
    tmp_path: Path,
) -> None:
    package = _copy_valid_expert(tmp_path)
    _write_skill(package / "skills", "alpha")
    _write_skill(package / "skills", "beta")
    _write_agent(package / "agents", "helper")
    _write_declarations(package, skills=skill_declaration, agents=agent_declaration)

    result = await assemble_expert_load_result(
        directories=[tmp_path], data_base_dir=tmp_path / "data"
    )

    assert result.enabled == []
    assert len(result.errors) == 1
    assert result.errors[0].type == "MANIFEST_INVALID"
    message = result.errors[0].message or ""
    for names in expected_uncovered.values():
        for name in names:
            assert name in message


@pytest.mark.asyncio
async def test_declarations_do_not_add_capability_scan_roots(
    tmp_path: Path,
) -> None:
    package = _copy_valid_expert(tmp_path)
    _write_skill(package / "skills", "alpha")
    _write_skill(package / "elsewhere-skills", "beta")
    _write_agent(package / "elsewhere-agents", "helper")
    _write_agent(package / "elsewhere-agents", "valid-agent")
    _write_declarations(
        package,
        skills=["./elsewhere-skills"],
        agents=["./elsewhere-agents", "./elsewhere-agents/valid-agent.md"],
    )

    result = await assemble_expert_load_result(
        directories=[tmp_path], data_base_dir=tmp_path / "data"
    )

    assert result.enabled == []
    assert len(result.errors) == 1
    assert result.errors[0].type == "MANIFEST_INVALID"
    message = result.errors[0].message or ""
    assert "undeclared skills=['alpha']" in message
    assert "agents=['valid-agent']" in message
