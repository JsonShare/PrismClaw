"""A small pool of independent upstream MCP sessions.

The vendored stdio server answers slow ``tools/call`` requests on one worker
thread.  A single bridge session therefore serializes every legal lookup:
three 60-second searches take 180 seconds and callers time out.  Each pool
worker owns one subprocess/session, so requests run concurrently while the
bridge itself remains async.

This is deliberately not a generic MCP client: only ``list_tools`` and
``call_tool`` are needed by :mod:`china_law_mcp.bridge`.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger("china_law_mcp.upstream")


@dataclass
class _Job:
    method: str
    name: str | None
    arguments: dict[str, Any]
    future: asyncio.Future[Any]


class UpstreamPool:
    def __init__(
        self,
        size: int,
        opener: Callable[[], AbstractAsyncContextManager[Any]],
        *,
        reconnect_delay: float = 0.5,
    ) -> None:
        self._size = max(1, int(size))
        self._opener = opener
        self._reconnect_delay = reconnect_delay
        self._queue: asyncio.Queue[_Job | None] = asyncio.Queue()
        self._tasks: list[asyncio.Task[None]] = []
        self._ready: list[asyncio.Future[None]] = []
        self._closing = False

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        self._ready = [loop.create_future() for _ in range(self._size)]
        self._tasks = [
            asyncio.create_task(self._worker(i), name=f"china-law-upstream-{i}")
            for i in range(self._size)
        ]
        try:
            await asyncio.gather(*self._ready)
        except BaseException:
            await self.aclose()
            raise

    async def _worker(self, index: int) -> None:
        ready = self._ready[index]
        while not self._closing:
            job: _Job | None = None
            try:
                async with self._opener() as session:
                    if not ready.done():
                        ready.set_result(None)
                    while True:
                        job = await self._queue.get()
                        if job is None:
                            return
                        if job.future.cancelled():
                            job = None
                            continue
                        if job.method == "list_tools":
                            result = await session.list_tools()
                        else:
                            result = await session.call_tool(job.name, job.arguments)
                        if not job.future.done():
                            job.future.set_result(result)
                        job = None
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - one bad upstream must not kill the pool
                if not ready.done():
                    ready.set_exception(exc)
                    return
                logger.warning("upstream %s failed; reconnecting: %s", index, exc)
                if job is not None and not job.future.done():
                    job.future.set_exception(exc)
                    job = None
                with contextlib.suppress(asyncio.CancelledError):
                    await asyncio.sleep(self._reconnect_delay)

    async def _submit(
        self, method: str, name: str | None = None, arguments: dict[str, Any] | None = None
    ) -> Any:
        if self._closing or not self._tasks:
            raise RuntimeError("upstream pool is closed")
        loop = asyncio.get_running_loop()
        future: asyncio.Future[Any] = loop.create_future()
        job = _Job(method, name, arguments or {}, future)
        await self._queue.put(job)
        try:
            return await future
        except asyncio.CancelledError:
            # The caller may have timed out while the upstream process keeps
            # running.  Mark the future so the worker drops its late result.
            future.cancel()
            raise

    async def list_tools(self) -> Any:
        return await self._submit("list_tools")

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        return await self._submit("call_tool", name, arguments)

    async def aclose(self) -> None:
        if not self._tasks and self._closing:
            return
        self._closing = True
        for task in self._tasks:
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []
        while not self._queue.empty():
            try:
                job = self._queue.get_nowait()
            except asyncio.QueueEmpty:  # pragma: no cover - race with consumers
                break
            if job is not None and not job.future.done():
                job.future.set_exception(RuntimeError("upstream pool closed"))
