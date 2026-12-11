from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

from china_law_mcp.upstream import UpstreamPool


class FakeSession:
    def __init__(self, state):
        self.state = state

    async def list_tools(self):
        return ["tool"]

    async def call_tool(self, name, arguments):
        state = self.state
        state["active"] += 1
        state["max_active"] = max(state["max_active"], state["active"])
        if state["active"] >= 2:
            state["two_active"].set()
        try:
            await asyncio.wait_for(state["two_active"].wait(), timeout=1.0)
            await asyncio.sleep(0.01)
            return {"name": name, "arguments": arguments}
        finally:
            state["active"] -= 1


def make_pool(size, state):
    @asynccontextmanager
    async def opener():
        yield FakeSession(state)

    return UpstreamPool(size, opener)


def test_pool_runs_calls_on_multiple_upstream_sessions():
    async def scenario():
        state = {"active": 0, "max_active": 0, "two_active": asyncio.Event()}
        pool = make_pool(2, state)
        await pool.start()
        try:
            results = await asyncio.gather(
                pool.call_tool("a", {"x": 1}),
                pool.call_tool("b", {"x": 2}),
            )
            assert [r["name"] for r in results] == ["a", "b"]
            assert state["max_active"] == 2
        finally:
            await pool.aclose()

    asyncio.run(scenario())


def test_pool_list_tools_and_close_are_supported():
    async def scenario():
        state = {"active": 0, "max_active": 0, "two_active": asyncio.Event()}
        pool = make_pool(1, state)
        await pool.start()
        assert await pool.list_tools() == ["tool"]
        await pool.aclose()
        await pool.aclose()
        assert pool._closing

    asyncio.run(scenario())


def test_start_failure_cancels_worker_and_reports():
    @asynccontextmanager
    async def broken():
        raise RuntimeError("cannot initialize")
        yield  # pragma: no cover

    async def scenario():
        pool = UpstreamPool(2, broken)
        try:
            await pool.start()
        except RuntimeError as exc:
            assert "cannot initialize" in str(exc)
        else:
            raise AssertionError("start() should fail")
        assert all(task.done() for task in pool._tasks)

    asyncio.run(scenario())
