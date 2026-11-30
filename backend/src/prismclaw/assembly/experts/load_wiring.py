from __future__ import annotations

import asyncio
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from prismclaw.engine.experts.loading.load_result import PackageLoadResult


async def assemble_expert_load_result(
    *,
    directories: Sequence[Path],
    data_base_dir: Path | None = None,
    extra_skill_dirs: Sequence[Path] = (),
) -> PackageLoadResult:
    from prismclaw.assembly.experts.agent_manifest_loader import DefaultExpertAgentLoader
    from prismclaw.engine.experts.loading.discovery_engine import (
        ExpertDiscoveryEngine,
        ExpertLoader,
    )
    from prismclaw.engine.experts.loading.load_strategy import default_strategies
    from prismclaw.runtime.skills.discovery import _scan_skills_directory_frontmatter_only

    agent_loader = DefaultExpertAgentLoader()
    strategies = default_strategies(
        agent_loader=agent_loader,
        data_base_dir=data_base_dir,
        skill_scanner=_scan_skills_directory_frontmatter_only,
    )
    discovery = ExpertDiscoveryEngine(directories=directories, strategies=strategies)
    orchestrator = ExpertLoader(
        discovery=discovery,
        strategies=strategies,
        data_base_dir=data_base_dir,
    )
    result = await orchestrator.assemble_expert_load_result()

    seen_dirs: set[Path] = set()
    seen_names: set[str] = set()
    for skills_dir in extra_skill_dirs:
        if not skills_dir.exists() or not skills_dir.is_dir():
            continue
        resolved_dir = skills_dir.resolve()
        if resolved_dir in seen_dirs:
            continue
        seen_dirs.add(resolved_dir)
        scanned = await asyncio.to_thread(
            _scan_skills_directory_frontmatter_only,
            resolved_dir,
            max_file_bytes=256_000,
            max_candidates=500,
            max_skills_loaded=100,
        )
        for skill in scanned:
            if skill.name in seen_names:
                continue
            seen_names.add(skill.name)
            result.global_skills.append(skill)
    return result
