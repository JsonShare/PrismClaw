"""已加载专家包的只读索引：构造后不读盘，不提供修改接口。"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from prismclaw.engine.experts.registry.identity import make_expert_id
from prismclaw.schema.services.experts import ExpertError, ExpertErrorCode, ExpertPackage
from prismclaw.schema.services.skills import SkillManifest, qualified_id


@dataclass(frozen=True, slots=True)
class ExpertRegistryIssue:
    code: str
    expert_id: str
    message: str


class ExpertRegistry:
    """按目录扫描结果构建的专家包索引；构造后不读盘。"""

    def __init__(
        self,
        packages: Iterable[ExpertPackage],
        *,
        global_skills: Iterable[SkillManifest] = (),
        issues: Iterable[ExpertRegistryIssue] = (),
    ) -> None:
        self._packages = tuple(packages)
        self._global_skills = tuple(global_skills)
        self._issues = tuple(issues)

    @property
    def issues(self) -> tuple[ExpertRegistryIssue, ...]:
        return self._issues

    def list_experts(self) -> tuple[ExpertPackage, ...]:
        """返回已加载专家包（保持构造时顺序）。"""
        return self._packages

    def get(self, expert_id: str) -> ExpertPackage | None:
        """按 ``expert.name`` 或 ``expert_id`` 命中专家包；多来源命中视为歧义。"""
        matches = [
            expert
            for expert in self._packages
            if expert_id in (expert.name, make_expert_id(expert.name, expert.source))
        ]
        sources = sorted({expert.source for expert in matches})
        if len(sources) > 1:
            raise ExpertError(
                ExpertErrorCode.EXPERT_ID_AMBIGUOUS,
                f"Expert {expert_id!r} is ambiguous; sources: {', '.join(sources)}.",
                {"expert_id": expert_id, "sources": sources},
            )
        return matches[0] if matches else None

    def issue_for(self, expert_id: str) -> ExpertRegistryIssue | None:
        for issue in self._issues:
            if issue.expert_id == expert_id:
                return issue
        return None

    def known_skill_ids(self) -> tuple[str, ...]:
        """返回已加载的基础技能与专家包技能 ID。"""
        skills = {qualified_id(None, skill.name) for skill in self._global_skills}
        for expert in self._packages:
            skills.update(qualified_id(expert.name, skill.name) for skill in expert.skills)
        return tuple(sorted(skills))
