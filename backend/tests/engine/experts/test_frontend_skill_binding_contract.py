"""前端硬编码技能绑定与后端 /api/skills 目录的一致性契约。

事故背景：前端交接用 qualified id（owner:name），后端 /api/skills 的 id 取
SKILL.md frontmatter 的 name。当 name 被写成中文时，前端英文 id 全部失配，
交接在校验阶段被取消。本测试从前端源码**动态提取**所有硬编码 qualified id，
断言它们都在后端实际装配的 catalog 中——不写死具体 id，前端绑定期望新增/修改也自动覆盖。
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from prismclaw.assembly.experts.load_wiring import assemble_expert_load_result

BACKEND_ROOT = Path(__file__).resolve().parents[3]
PROJECT_ROOT = BACKEND_ROOT.parent
EXPERTS_ROOT = BACKEND_ROOT / ".prismclaw" / "experts"
FRONTEND_DATA = PROJECT_ROOT / "frontend" / "subpackages" / "legal" / "src" / "data"

# qualified id：owner:name，owner/name 均为英文 kebab（排除中文 name 的旧形态）
_QID_RE = re.compile(r"['\"]([a-z][a-z0-9-]*):([a-z][a-z0-9_-]+)['\"]")


def _frontend_hardcoded_ids() -> set[str]:
    ids: set[str] = set()
    for name in ("expert.ts", "contractReviewExpert.ts"):
        path = FRONTEND_DATA / name
        if not path.is_file():
            continue
        ids.update(f"{owner}:{skill}" for owner, skill in _QID_RE.findall(path.read_text(encoding="utf-8")))
    return ids


@pytest.mark.asyncio
async def test_frontend_hardcoded_skill_ids_exist_in_catalog() -> None:
    hardcoded = _frontend_hardcoded_ids()
    assert hardcoded, "前端未提取到任何硬编码 qualified id（正则可能已过期）"

    loaded = await assemble_expert_load_result(directories=[EXPERTS_ROOT])
    catalog = {
        f"{expert.name}:{skill.name}"
        for expert in loaded.enabled
        for skill in expert.skills
    }
    missing = hardcoded - catalog
    assert not missing, (
        "前端硬编码的技能 id 不在 /api/skills 目录中（交接会被取消）："
        + ", ".join(sorted(missing))
    )
