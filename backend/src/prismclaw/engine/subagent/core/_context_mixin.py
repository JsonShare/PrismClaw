"""子代理上下文装配：任务信封、系统提示与工具面。"""

from __future__ import annotations

import logging
import uuid
from typing import TYPE_CHECKING, Any

from prismclaw.engine.execution.control.budget import BudgetConfig
from prismclaw.engine.subagent.core._instance_base import _InstanceBase
from prismclaw.engine.subagent.core.constants import TIMEOUT_HARD_CEILING_S
from prismclaw.engine.subagent.core.contract import (
    coerce_context_snapshot,
    render_task_envelope,
)
from prismclaw.engine.subagent.prompting import resolve_preloaded_skill_context
from prismclaw.engine.subagent.shared_types import PreloadedSkillContext
from prismclaw.engine.toolkit.registry.tool_runtime import ToolContext
from prismclaw.schema.content.subagent import SubagentContextSnapshot

if TYPE_CHECKING:
    from prismclaw.engine.subagent.definition.manifest import AgentManifest

logger = logging.getLogger(__name__)


class ContextMixin(_InstanceBase):
    def _build_messages(
        self,
        task: str,
        context_snapshot: SubagentContextSnapshot | dict[str, Any] | None,
    ) -> list[dict[str, Any]]:
        """Build the child session's initial messages: the task envelope only."""
        if context_snapshot in (None, {}):
            snapshot = SubagentContextSnapshot(task_goal=task)
        else:
            snapshot = coerce_context_snapshot(context_snapshot, fallback_task=task)
        enhanced_task = render_task_envelope(task, snapshot)

        return [{"role": "user", "content": enhanced_task}]

    def _build_sub_context(self) -> ToolContext:
        from dataclasses import replace as _replace

        from prismclaw.engine.state.turn_state import TurnState

        run_context = getattr(self, "_run_context", None)
        sub_session_id = (
            run_context.child_session_id
            if run_context is not None
            else f"{self._parent_ctx.session_id}#sub:{uuid.uuid4().hex[:12]}"
        )
        return _replace(
            self._parent_ctx,
            session_id=sub_session_id,
            subagent_depth=self._parent_ctx.subagent_depth + 1,
            subagent_name=self._manifest.name,
            subagent_run_id=self._run_id,
            subagent_manifest=self._manifest,
            parent_session_id=self._parent_ctx.session_id,
            completion_state=self._parent_ctx.completion_state,
            # 每次 child run 从空发现账本与空治理快照开始，不继承父级已解锁工具。
            turn_state=TurnState(),
            callable_tools=None,
            resolved_toolset=None,
        )

    def _resolve_model(self) -> str:
        if self._manifest.model:
            return self._manifest.model
        if self._default_model:
            return self._default_model
        raise RuntimeError(f"sub-agent {self._manifest.name!r}: no model resolved")

    def _resolve_timeout(self) -> float:
        # fork 不另设独立固定时限，但父运行 hard deadline 仍是绝对上限；
        # 非 fork 的孤立派生子代理按 manifest / 默认 timeout_seconds 封顶。
        from prismclaw.engine.execution.control.budget import remaining_seconds

        if getattr(self, "_is_fork", False):
            parent_deadline = getattr(self._parent_ctx, "run_deadline_at", None)
            if parent_deadline is None:
                return 0.0
            return max(1e-6, remaining_seconds(parent_deadline) or 0.0)
        configured = self._manifest.timeout_seconds or self._settings.default_timeout_seconds
        timeout_s = (
            min(configured, TIMEOUT_HARD_CEILING_S) if configured and configured > 0 else 0.0
        )
        parent_deadline = getattr(self._parent_ctx, "run_deadline_at", None)
        if parent_deadline is not None:
            remaining = max(1e-6, remaining_seconds(parent_deadline) or 0.0)
            timeout_s = remaining if timeout_s <= 0 else min(timeout_s, remaining)
        return timeout_s

    def _resolve_budget(self) -> BudgetConfig:
        """步数配置沿用 fork/manifest；墙钟只取自身与父剩余的较小值。"""
        max_turns = None
        if not getattr(self, "_is_fork", False):
            max_turns = self._manifest.max_turns or self._settings.default_max_turns
        return BudgetConfig.from_manifest(
            max_turns=max_turns,
            timeout_seconds=self._resolve_timeout(),
        )

    async def _collect_memory_injection(
        self,
        *,
        parent_ctx: ToolContext,
        task: str,
    ) -> str:
        if self._memory_store is None:
            return ""
        searcher = getattr(self._memory_store, "search", None)
        if searcher is None:
            return ""
        try:
            results = await searcher(parent_ctx.session_id, task)
        except Exception:
            logger.warning(
                "subagent.memory_search_failed session=%s",
                parent_ctx.session_id,
                exc_info=True,
            )
            return ""
        if not results:
            return ""
        return self._render_memory_block(results)

    @staticmethod
    def _render_memory_block(results: object) -> str:
        if isinstance(results, str):
            return results
        if isinstance(results, list):
            try:
                items = "\n".join(f"- {str(r)}" for r in results)
            except Exception:
                return ""
            return f"<memory>\n{items}\n</memory>"
        return ""

    def _resolve_preloaded_skill_context(
        self,
        *,
        parent_ctx: ToolContext,
        manifest: AgentManifest,
    ) -> PreloadedSkillContext:
        return resolve_preloaded_skill_context(
            parent_ctx=parent_ctx,
            manifest=manifest,
            skill_runtime=self._skill_runtime,
        )

    # -- internal: main loop -----------------------------------------------------------
