"""archive 的 LLM 摘要路径必须真的走通，不能每次退化成 head+tail。

历史 bug（error.log 排查同批发现）：`chunk_token_budget` 从
``SummaryEngine.__init__`` 搬到 ``summarize_messages``（分块预算改由调用方
按本轮几何派生）后，``_llm_archive_summary`` 仍按旧签名传构造参数，
``TypeError`` 被 ``except Exception`` 吞成一条 warning，于是**每一次**归档
摘要都退回 ``_simple_summary``，长会话中间内容全部丢弃且无任何告警信号。

判据取用户可见结果本身：LLM 成功返回时，函数必须把 LLM 文本交出来。
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from prismclaw.engine.memory.archive import _llm_archive_summary
from prismclaw.schema.agent.session import MessageEntry, SessionHeader
from prismclaw.schema.session.types import SessionTree


class _FakeLLM:
    """只实现 ``complete``：记录调用并把预设文本回吐。"""

    def __init__(self, text: str) -> None:
        self.text = text
        self.requests: list[object] = []

    async def complete(self, *, request: object, model: str | None = None) -> object:
        self.requests.append(request)
        return SimpleNamespace(text=self.text, finish_reason="stop", tool_calls=[])


def _tree() -> SessionTree:
    entries = {
        "u1": MessageEntry(id="u1", parent_id=None, role="user", content="第一轮问题"),
        "a1": MessageEntry(id="a1", parent_id="u1", role="assistant", content="第一轮回答"),
    }
    return SessionTree(
        header=SessionHeader(id="s1", workspace_id="w1", agent_id="a1"),
        entries=dict(entries),
        order=["u1", "a1"],
        leaf_id="a1",
    )


def test_llm_archive_summary_returns_llm_text() -> None:
    llm = _FakeLLM("归档摘要正文")

    result = asyncio.run(_llm_archive_summary(_tree(), llm))  # type: ignore[arg-type]

    assert result == "归档摘要正文"
    assert llm.requests, "没有真正调用 LLM —— 摘要走的是降级路径"


def test_llm_archive_summary_returns_none_when_no_messages() -> None:
    """空树不调 LLM，直接返回 None（由调用方走简单摘要）。"""
    llm = _FakeLLM("不该被使用")
    empty = SessionTree(
        header=SessionHeader(id="s2", workspace_id="w1", agent_id="a1"),
        entries={},
        order=[],
        leaf_id=None,
    )

    assert asyncio.run(_llm_archive_summary(empty, llm)) is None  # type: ignore[arg-type]
    assert not llm.requests
