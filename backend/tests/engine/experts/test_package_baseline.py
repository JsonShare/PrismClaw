"""Shipped expert packages must all validate against the current contract."""

from __future__ import annotations

import json
import logging
import shutil
from pathlib import Path
from typing import Any

import pytest

from prismclaw.assembly.experts.load_wiring import assemble_expert_load_result
from prismclaw.engine.execution.capabilities.extension_manager import ExtensionManager
from prismclaw.engine.experts.manifest.expert_schema import validate_expert_package

BACKEND_ROOT = Path(__file__).resolve().parents[3]
EXPERTS_ROOT = BACKEND_ROOT / ".prismclaw" / "experts"
VALID_EXPERT_FIXTURE = Path(__file__).parents[2] / "fixtures" / "expert_packages" / "valid-agent"
DECLARATIVE_LOGGER = "prismclaw.engine.experts.loading._declarative_load"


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


def _declaration_warnings(
    caplog: pytest.LogCaptureFixture,
) -> list[logging.LogRecord]:
    return [
        record
        for record in caplog.records
        if record.getMessage() == "expert_capability_declaration_incomplete"
    ]


def test_all_shipped_packages_validate() -> None:
    assert EXPERTS_ROOT.is_dir(), f"expert packages missing at {EXPERTS_ROOT}"

    packages = sorted(path for path in EXPERTS_ROOT.iterdir() if path.is_dir())
    validated: list[str] = []
    for package in packages:
        raw: dict[str, Any] = json.loads(
            (package / ".plugin" / "plugin.json").read_text(encoding="utf-8")
        )
        validate_expert_package(package, raw)
        validated.append(package.name)

    assert validated == [package.name for package in packages]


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

    # 数量按真实装配重算：legal-team 整合 4 个推理技能后包内总数已变化，
    # 硬编码快照会把正常内容迁移误报为回归。这里守「身份唯一且装配一致」。
    expected_identities = {
        (loaded.name, skill.name)
        for loaded in result.enabled
        for skill in loaded.skills
    }
    assert descriptors
    assert len(descriptors) == len(identities)
    assert identities == expected_identities
    assert all(":" not in descriptor.manifest.name for descriptor in descriptors)
    assert {
        ("ai-law", "ai-law-playbook"),
        ("legal-team", "ai-law-playbook"),
    } <= identities


@pytest.mark.asyncio
async def test_no_declaration_loads_from_dir(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    package = _copy_valid_expert(tmp_path)
    _write_skill(package / "skills", "alpha")
    _write_skill(package / "skills", "beta")

    with caplog.at_level(logging.WARNING, logger=DECLARATIVE_LOGGER):
        result = await assemble_expert_load_result(
            directories=[tmp_path], data_base_dir=tmp_path / "data"
        )

    assert result.errors == []
    assert len(result.enabled) == 1
    loaded = result.enabled[0]
    assert {skill.name for skill in loaded.skills} == {"alpha", "beta"}
    assert [agent.name for agent in loaded.agents] == ["valid-agent"]
    assert _declaration_warnings(caplog) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("field", "declaration"),
    [
        ("skills", ["./skills/missing"]),
        ("agents", ["./agents/missing.md"]),
    ],
)
async def test_declaration_missing_path_errors(
    field: str, declaration: list[str], tmp_path: Path
) -> None:
    package = _copy_valid_expert(tmp_path)
    _write_declarations(package, **{field: declaration})

    result = await assemble_expert_load_result(
        directories=[tmp_path], data_base_dir=tmp_path / "data"
    )

    assert result.enabled == []
    assert result.disabled == []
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
async def test_incomplete_declaration_warns_once_and_loads_all(
    skill_declaration: list[str],
    agent_declaration: list[str],
    expected_uncovered: dict[str, list[str]],
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    package = _copy_valid_expert(tmp_path)
    _write_skill(package / "skills", "alpha")
    _write_skill(package / "skills", "beta")
    _write_agent(package / "agents", "helper")
    _write_declarations(package, skills=skill_declaration, agents=agent_declaration)

    with caplog.at_level(logging.WARNING, logger=DECLARATIVE_LOGGER):
        result = await assemble_expert_load_result(
            directories=[tmp_path], data_base_dir=tmp_path / "data"
        )

    assert result.errors == []
    assert len(result.enabled) == 1
    loaded = result.enabled[0]
    assert {skill.name for skill in loaded.skills} == {"alpha", "beta"}
    assert {agent.name for agent in loaded.agents} == {"valid-agent", "helper"}
    warnings = _declaration_warnings(caplog)
    assert len(warnings) == 1
    assert warnings[0].__dict__["audit"] == {
        "expert": "valid-agent",
        **expected_uncovered,
    }


@pytest.mark.asyncio
async def test_declarations_do_not_add_capability_scan_roots(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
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

    with caplog.at_level(logging.WARNING, logger=DECLARATIVE_LOGGER):
        result = await assemble_expert_load_result(
            directories=[tmp_path], data_base_dir=tmp_path / "data"
        )

    assert result.errors == []
    assert len(result.enabled) == 1
    loaded = result.enabled[0]
    assert [skill.name for skill in loaded.skills] == ["alpha"]
    assert [agent.name for agent in loaded.agents] == ["valid-agent"]
    warnings = _declaration_warnings(caplog)
    assert len(warnings) == 1
    assert warnings[0].__dict__["audit"] == {
        "expert": "valid-agent",
        "undeclared_skills": ["alpha"],
        "undeclared_agents": ["valid-agent"],
    }
