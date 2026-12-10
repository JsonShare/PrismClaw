"""专家门控到点自动放行。

门控（``ExpertRecommendGateEvent``）在 ``preparer`` 里以 ``EarlyExit`` 收尾：gate
帧发出后 run 立刻 teardown，用户不表态就永远没有下一轮。前端的 30s 倒计时只是
显示——页面一关就没人回答，entry 会一直挂着 ``pending_expert_gate``。

这里在 gate 帧发出后挂一个定时器，到点以 ``timeout`` 语义把原消息重新入队一次。
``preparer`` 的 ``client_message_id`` 复用分支会原地覆写同一条 user entry 并清掉
``pending_expert_gate``，所以既不产生第二条用户消息，也不会再次触发门控。

边界：定时器活在当前 worker 的进程内。worker 重启会丢掉它，entry 保持 pending，
用户下次进入会话仍能手动决策——与澄清等待一致的有界语义，不引入跨 worker 调度。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

logger = logging.getLogger(__name__)

# 与 ``ExpertRecommendGateEvent.timeout_s`` 的默认值同源：前端倒计时按这个数字
# 渲染，服务端放行晚于它才符合「到点即放行」的观感。
GATE_RELEASE_DELAY_S = 30.0

ReleaseCallback = Callable[[], Awaitable[None]]
TaskTracker = Callable[[asyncio.Task[None]], None]


class GateReleaseScheduler:
    """按 (conversation_id, client_message_id) 索引的一次性放行定时器。"""

    def __init__(self, delay_s: float = GATE_RELEASE_DELAY_S) -> None:
        self._delay_s = delay_s
        self._tasks: dict[tuple[str, str], asyncio.Task[None]] = {}

    def schedule(
        self,
        *,
        conversation_id: str,
        client_message_id: str,
        release: ReleaseCallback,
        track: TaskTracker | None = None,
    ) -> None:
        """登记到点放行；同 key 重复登记以最后一次为准。

        ``track`` 用于把任务交给宿主的生命周期管理（SessionQueue.shutdown 会
        cancel 被托管的任务），否则关闭期只剩事件循环收尾。
        """
        self.cancel(conversation_id, client_message_id)
        key = (conversation_id, client_message_id)
        task = asyncio.create_task(
            self._run(key, release),
            name=f"gate-release:{conversation_id}",
        )
        self._tasks[key] = task
        if track is not None:
            track(task)
        task.add_done_callback(lambda done: self._settle(key, done))

    def cancel(self, conversation_id: str, client_message_id: str) -> bool:
        """撤销尚未到点的放行。返回是否真的撤掉了一个任务。"""
        task = self._tasks.pop((conversation_id, client_message_id), None)
        if task is None:
            return False
        task.cancel()
        return True

    async def _run(self, key: tuple[str, str], release: ReleaseCallback) -> None:
        await asyncio.sleep(self._delay_s)
        # 先出索引再回调：release 内部会触发一轮新 run，那轮可能反过来 cancel 同
        # key ——此时该 cancel 必须落空，不能取消正在执行的放行自身。
        self._tasks.pop(key, None)
        await release()

    def _settle(self, key: tuple[str, str], task: asyncio.Task[None]) -> None:
        if self._tasks.get(key) is task:
            del self._tasks[key]
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.warning(
                "gate auto-release failed (conversation=%s, client_message_id=%s)",
                key[0],
                key[1],
                exc_info=exc,
            )


# 与 chat_protocol 的模块级 SessionQueue 同构：进程内单例，无需装配注入。
gate_release = GateReleaseScheduler()
