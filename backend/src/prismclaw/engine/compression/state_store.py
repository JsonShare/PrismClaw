from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from prismclaw.engine.state.state_protocol import (
    _RECENT_MESSAGE_LIMIT,
    diff_state_payload,
    extract_message_text,
    extract_state_update,
    render_state_payload_block,
    session_memory_payload_from_state,
    state_payload_from_state,
)
from prismclaw.schema.agent.session import SessionContextState
from prismclaw.schema.content.context import ContextBlock
from prismclaw.schema.session.types import SessionTree


def _snippet(value: str, *, limit: int = 240) -> str:
    text = " ".join(value.split())
    if len(text) <= limit:
        return text
    return text[: limit - 3] + "..."


@dataclass
class SessionStateStore:
    _states: dict[str, SessionContextState] = field(default_factory=dict)

    def get_existing_state(self, session_id: str) -> SessionContextState | None:
        return self._states.get(session_id)

    def get_state(self, session_id: str) -> SessionContextState:
        return self._states.setdefault(session_id, SessionContextState(session_id=session_id))

    def hydrate_state(self, session_id: str, state: SessionContextState) -> SessionContextState:
        copied = state.model_copy(deep=True)
        self._states[session_id] = copied
        return copied

    def ingest_message(self, session_id: str, message: dict[str, Any]) -> SessionContextState:
        state = self.get_state(session_id)
        role = str(message.get("role") or "unknown")
        text = extract_message_text(message)
        if text.strip():
            state.record_recent_message(role, _snippet(text))
        state.apply_update(extract_state_update([message]))
        return state

    def rebuild_from_messages(
        self,
        session_id: str,
        messages: list[dict[str, Any]],
    ) -> SessionContextState:
        existing = self._states.get(session_id)
        state = SessionContextState(session_id=session_id)
        for message in messages[-_RECENT_MESSAGE_LIMIT:]:
            role = str(message.get("role") or "unknown")
            text = extract_message_text(message)
            if text.strip():
                state.record_recent_message(role, _snippet(text))
        state.apply_update(extract_state_update(messages))
        # 清单由 todo_write 运行时写入，历史消息里没有对应事实，重建时必须原样保留。
        if existing is not None:
            state.todo_list = list(existing.todo_list)
        self._states[session_id] = state
        return state

    def build_memory_block(self, session_id: str) -> ContextBlock | None:
        state = self.get_state(session_id)
        payload = session_memory_payload_from_state(state)
        content = render_state_payload_block(wrapper="session_memory", state_payload=payload)
        if not content:
            return None
        return ContextBlock(
            id="session_memory",
            zone="dynamic",
            source="session_memory",
            content=content,
            stability="semi_stable",
            priority="critical",
            cacheable=False,
            truncatable=False,
            metadata={"wrapper": "session_memory"},
            state_payload=payload,
        )

    def build_persisted_memory_block(
        self,
        session_id: str,
        *,
        baseline_state: SessionContextState | None,
    ) -> ContextBlock | None:
        """Run 级持久记忆锚块——检索/profile 的输入，基于持久基线而非滚动状态。

        滚动 state 每消息更新（record_recent_message + apply_update），
        若用它渲染会污染 Run 级缓存键与检索 query（Step 2 归位）。
        基线缺失时回退 ``build_memory_block``（行为与重构前一致）。
        """
        if baseline_state is None or not baseline_state.has_content():
            return self.build_memory_block(session_id)
        payload = session_memory_payload_from_state(baseline_state)
        content = render_state_payload_block(wrapper="session_memory", state_payload=payload)
        if not content:
            return None
        return ContextBlock(
            id="session_memory",
            zone="dynamic",
            source="session_memory",
            content=content,
            stability="semi_stable",
            priority="critical",
            cacheable=False,
            truncatable=False,
            metadata={"wrapper": "session_memory"},
            state_payload=payload,
        )

    def build_context_block(
        self,
        session_id: str,
        *,
        baseline_state: SessionContextState | None = None,
    ) -> ContextBlock | None:
        state = self.get_state(session_id)
        payload = state_payload_from_state(state)
        if baseline_state is not None:
            payload = diff_state_payload(payload, session_memory_payload_from_state(baseline_state))
        content = render_state_payload_block(wrapper="session_state", state_payload=payload)
        if not content:
            return None
        return ContextBlock(
            id="session_state",
            zone="dynamic",
            source="session_state",
            content=content,
            stability="volatile",
            priority="high",
            cacheable=False,
            truncatable=True,
            metadata={
                "wrapper": "session_state",
                "delta_from_session_memory": baseline_state is not None,
            },
            state_payload=payload,
        )


COMPACTION_GATE_POST_RUN = "post_run"
COMPACTION_GATE_PRE_SEND = "pre_send"
"""压缩双闸（SDD §5.4.1）：响应结束后 / 请求提交前。"""

COMPACTION_GATES: frozenset[str] = frozenset({COMPACTION_GATE_POST_RUN, COMPACTION_GATE_PRE_SEND})


@dataclass(frozen=True, slots=True)
class CompactionCheckpointState:
    """检查点携带的压缩状态（SDD §4.3）。

    - ``gate``：哪道闸触发的（post_run / pre_send），非法值直接 ValueError。
    - ``will_retry``：压缩后是否会自动续跑（溢出救援为 True，手动 /compact 为 False）。
      它决定续接语语气（指令式 / 陈述式），所以必须和检查点一起落盘。
    - ``reason``：压缩原因（predictive / working_set / manual / over_window）。

    三个字段都是压缩生命周期事件 ``compaction_start`` / ``compaction_end`` 的必填载荷，
    因此序列化时不接受缺失：``from_dict`` 缺键抛 KeyError，不用默认值掩盖。
    """

    gate: str
    will_retry: bool
    reason: str

    def __post_init__(self) -> None:
        if self.gate not in COMPACTION_GATES:
            raise ValueError(
                f"invalid compaction gate {self.gate!r}; expected one of {sorted(COMPACTION_GATES)}"
            )
        if not self.reason:
            raise ValueError("compaction reason must be non-empty")

    def to_dict(self) -> dict[str, Any]:
        return {"gate": self.gate, "will_retry": self.will_retry, "reason": self.reason}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CompactionCheckpointState:
        """显式失败：缺字段抛 KeyError（旧快照必须补齐，不得静默取默认值）。"""
        missing = [key for key in ("gate", "will_retry", "reason") if key not in data]
        if missing:
            raise KeyError(f"compaction checkpoint state missing fields: {missing}")
        return cls(
            gate=str(data["gate"]),
            will_retry=bool(data["will_retry"]),
            reason=str(data["reason"]),
        )


class CompactionCheckpoint:
    """压缩前快照：树 + 本次压缩的状态载荷。

    树快照只保存在进程内（SessionTree 是 pydantic 读模型，条目本身不在此序列化）；
    ``to_dict()`` 覆盖状态三字段与树的定位信息（header.id / leaf_id / order），
    使一次压缩尝试在事件日志里可被精确定位与复盘。
    """

    def __init__(self, tree: SessionTree, *, state: CompactionCheckpointState) -> None:
        self._snapshot = tree.model_copy(deep=True)
        self.state = state

    def restore_into(self, tree: SessionTree) -> None:
        tree.entries.clear()
        tree.entries.update({k: v.model_copy(deep=True) for k, v in self._snapshot.entries.items()})
        tree.order = list(self._snapshot.order)
        tree.leaf_id = self._snapshot.leaf_id

    @property
    def snapshot(self) -> SessionTree:
        return self._snapshot

    def to_dict(self) -> dict[str, Any]:
        return {
            "state": self.state.to_dict(),
            "session_id": self._snapshot.header.id,
            "leaf_id": self._snapshot.leaf_id,
            "order": list(self._snapshot.order),
        }


def take_checkpoint(
    tree: SessionTree,
    *,
    state: CompactionCheckpointState,
) -> CompactionCheckpoint:
    return CompactionCheckpoint(tree, state=state)
