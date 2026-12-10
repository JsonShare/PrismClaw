"""专家推荐门控的判定层：L0 硬门、L1 打分、候选表与决策结构。"""

from __future__ import annotations

import json
import logging
from collections import deque
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from prismclaw.engine.execution.capabilities.discovery_runtime import (
    _score_text,
    _tokenize_query,
)
from prismclaw.engine.experts.avatar import expert_avatar_url
from prismclaw.engine.experts.manifest.expert_schema import (
    ExpertLocalizedText,
    ExpertPackageManifest,
)
from prismclaw.schema.agent.session import MessageEntry, SessionHeader
from prismclaw.schema.session.types import SessionTree

if TYPE_CHECKING:
    from prismclaw.engine.execution.loop.deps import AgentRunnerDeps
    from prismclaw.engine.experts.registry.expert_registry import ExpertRegistry
    from prismclaw.infra.config.capability_policy import CapabilityPolicyRegistry
    from prismclaw.schema.agent.types import ExpertRecommendDecision, RunRequest

logger = logging.getLogger(__name__)

_MID = 0.34
_UNIQUE_RATIO = 1.5
_RETRIGGER_DISTANCE = 10
_EDIT_BOUND = 20
_RECENT_GATE_WINDOW = 3
_AMBIGUOUS_TOP_N = 3


@dataclass(frozen=True, slots=True)
class Candidate:
    id: str
    kind: Literal["expert", "expert_team"]
    name: str
    description: str
    scenarios: list[str]
    # 头像 URL 由 avatar 模块按包内文件算出，随候选一起下发：门控卡片要在候选行
    # 上直接展示头像，而前端只认 URL（包内相对路径会被 SPA 兜底成 index.html）。
    avatar_url: str
    priority: int
    precision: float = 0.0

    def to_wire(self) -> dict[str, object]:
        return {
            "id": self.id,
            "kind": self.kind,
            "name": self.name,
            "description": self.description,
            "scenarios": list(self.scenarios),
            "priority": self.priority,
            "avatar_url": self.avatar_url,
        }


@dataclass(frozen=True, slots=True)
class GateDecision:
    kind: Literal["gate", "none"]
    candidates: list[Candidate]
    timeout_s: int = 30


@dataclass(frozen=True, slots=True, kw_only=True)
class GateInput:
    header: SessionHeader
    request: RunRequest
    deps: AgentRunnerDeps
    recovery_mode: bool
    recommend_decision: ExpertRecommendDecision | None
    last_gated_text: str | None
    shown_ids: frozenset[str]


def _bounded_edit_distance(a: str, b: str, bound: int = _EDIT_BOUND) -> int:
    if abs(len(a) - len(b)) >= bound:
        return bound
    if len(a) > len(b):
        a, b = b, a
    previous = list(range(len(a) + 1))
    for column, char_b in enumerate(b, start=1):
        current = [column] + [bound + 1] * len(a)
        row_min = current[0]
        for row in range(1, len(a) + 1):
            if abs(row - column) >= bound:
                continue
            cost = 0 if a[row - 1] == char_b else 1
            current[row] = min(
                previous[row] + 1,
                current[row - 1] + 1,
                previous[row - 1] + cost,
            )
            if current[row] < row_min:
                row_min = current[row]
        if row_min >= bound:
            return bound
        previous = current
    return min(previous[len(a)], bound)


def should_retrigger(last_gated_text: str | None, new_text: str) -> bool:
    if last_gated_text is None:
        return True
    return _bounded_edit_distance(last_gated_text, new_text) >= _RETRIGGER_DISTANCE


def should_attempt(gate: GateInput) -> bool:
    if gate.header.expert_id is not None:
        return False
    if gate.header.expert_recommend_opt_out:
        return False
    if gate.header.expert_recommend_skip_count >= 2:
        return False
    if gate.request.unattended:
        return False
    if gate.deps.session_queue is None:
        return False
    if gate.recovery_mode:
        return False
    if gate.request.confirmation_decision is not None:
        return False
    if gate.recommend_decision is not None:
        return False
    if gate.header.expert_recommend_skip_count > 0:
        if not should_retrigger(gate.last_gated_text, gate.request.user_message):
            return False
    return True


def collect_recent_gate_context(tree: SessionTree) -> tuple[str | None, frozenset[str]]:
    recent: deque[tuple[str, list[str]]] = deque(maxlen=_RECENT_GATE_WINDOW)
    for entry_id in tree.order:
        entry = tree.entries.get(entry_id)
        if not isinstance(entry, MessageEntry):
            continue
        metadata = entry.metadata or {}
        gated_text = metadata.get("gated_text")
        if not isinstance(gated_text, str):
            continue
        raw_ids = metadata.get("candidate_ids")
        shown = (
            [candidate_id for candidate_id in raw_ids if isinstance(candidate_id, str)]
            if isinstance(raw_ids, list)
            else []
        )
        recent.append((gated_text, shown))
    if not recent:
        return None, frozenset()
    return recent[-1][0], frozenset(
        candidate_id for _, ids in recent for candidate_id in ids
    )


def zh(value: str | ExpertLocalizedText) -> str:
    return value if isinstance(value, str) else value.zh


def build_candidate(
    registry: ExpertRegistry,
    policy: CapabilityPolicyRegistry,
    *,
    tokens: list[str],
    shown_ids: frozenset[str],
) -> list[Candidate]:
    states = policy.snapshot().states
    candidates: list[Candidate] = []
    for package in registry.list_experts():
        kind = "team" if package.manifest is not None and package.manifest.expert_type == "team" else "expert"
        state = states.get((kind, package.name))
        if state is not None and not state.enabled:
            continue
        if package.root_path is None:
            continue
        raw = json.loads(
            (package.root_path / ".plugin" / "plugin.json").read_text(encoding="utf-8")
        )
        manifest = ExpertPackageManifest.model_validate(raw)
        name = zh(manifest.display_name)
        description = zh(manifest.display_description)
        scenarios = [zh(tag) for tag in (manifest.tags or [])] or [manifest.profession.zh]
        precision = float(_score_text(tokens, name, description, *scenarios)) / max(
            1, len(tokens)
        )
        if package.name in shown_ids:
            precision *= 0.5
        candidates.append(
            Candidate(
                id=package.name,
                kind="expert_team" if manifest.expert_type == "team" else "expert",
                name=name,
                description=description,
                scenarios=scenarios,
                avatar_url=expert_avatar_url(package, manifest),
                priority=100,
                precision=precision,
            )
        )
    return candidates


def decide_gate(gate: GateInput) -> GateDecision:
    try:
        if not should_attempt(gate):
            return GateDecision(kind="none", candidates=[])
        tokens = _tokenize_query(gate.request.user_message)
        candidates = build_candidate(
            gate.deps.expert.expert_registry,
            gate.deps.expert.capability_policy_registry,
            tokens=tokens,
            shown_ids=gate.shown_ids,
        )
        ranked = sorted(candidates, key=lambda candidate: (-candidate.precision, -candidate.priority))
        if not ranked or ranked[0].precision < _MID:
            return GateDecision(kind="none", candidates=[])
        top2 = ranked[1] if len(ranked) > 1 else None
        unique = top2 is None or ranked[0].precision >= _UNIQUE_RATIO * top2.precision
        selected = [ranked[0]] if unique else ranked[: _AMBIGUOUS_TOP_N]
        return GateDecision(kind="gate", candidates=selected)
    except Exception:
        logger.exception("expert gate decision failed")
        return GateDecision(kind="none", candidates=[])


__all__ = [
    "Candidate",
    "GateDecision",
    "GateInput",
    "build_candidate",
    "collect_recent_gate_context",
    "decide_gate",
    "should_attempt",
    "should_retrigger",
    "zh",
]
