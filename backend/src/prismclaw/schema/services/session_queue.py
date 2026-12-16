"""Session queue protocol — for interactive user pauses during agent execution."""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class ApprovalRef(Protocol):
    """交互式暂停记录的最小视图（引擎层只读取 ``approval_id``）。"""

    @property
    def approval_id(self) -> str: ...


@runtime_checkable
class SteeringMessageRef(Protocol):
    """steering 消息的最小视图（引擎落树时只读 ``content``）。

    steering 队列真正的元素是 web 层的 ``ChatSendMessage``（带附件、轨迹、
    回执句柄）。引擎层只需要把用户新插的这句话作为 user 消息落树，因此
    在此只声明正文，避免 schema 层反向依赖 app.web。
    """

    @property
    def content(self) -> str: ...


@runtime_checkable
class SessionQueueProtocol(Protocol):
    """Protocol for the session queue used by AskUserQuestion etc.

    Only available in interactive channels (web). Headless channels
    (scheduler/CLI/test) set this to None.

    引擎需要的面有两条：**澄清面**（``AskUserQuestion`` 的暂停-续跑）与
    **steering 面**（用户在执行中途插话，由引擎消费并落树）。两者都声明
    在这里；其余能力（排队、提升、取消、回执）是 web 层专属，不进协议。

    第二个返回值是 web 层的消息处理句柄（重放时用），引擎不读它。
    """

    def create_pending(
        self,
        conversation_id: str,
        tool_call_id: str,
        tool_name: str,
        *,
        run_id: str,
        turn_id: str,
        questions: list[dict[str, Any]] | None = None,
    ) -> ApprovalRef: ...

    def set_phase(self, phase: str | None) -> None: ...

    async def wait_for_clarification(self, approval_id: str) -> str | None: ...

    def drain_steering(self, conversation_id: str) -> list[tuple[SteeringMessageRef, object]]: ...
