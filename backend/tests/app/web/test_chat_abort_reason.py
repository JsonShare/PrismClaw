"""chat.abort 的 reason 观测通道：解析兼容 + expert_pick 打点。

方案一（点选即中止重放）的度量锚点：前端专家推荐点选重放发送
``chat.abort`` 带 ``reason='expert_pick'``，后端 ``web.expert_pick.abort``
日志计数 = 「用户点卡片时任务仍在跑」的真实发生率。旧客户端不带
reason 字段（解析按 dataclass 字段过滤，天然兼容）。
"""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace

from prismclaw.app.web.chat.chat_auth import handle_abort
from prismclaw.app.web.chat.chat_protocol import SessionQueue
from prismclaw.app.web.protocol.messages import ChatAbortMessage, parse_client_message


def test_parse_chat_abort_with_reason() -> None:
    msg = parse_client_message(
        {"type": "chat.abort", "conversation_id": "c1", "reason": "expert_pick"}
    )
    assert isinstance(msg, ChatAbortMessage)
    assert msg.reason == "expert_pick"


def test_parse_chat_abort_without_reason_is_backward_compatible() -> None:
    """旧客户端（停止按钮）不带 reason：解析不报错，默认空串。"""
    msg = parse_client_message({"type": "chat.abort", "conversation_id": "c1"})
    assert isinstance(msg, ChatAbortMessage)
    assert msg.reason == ""


def test_expert_pick_reason_emits_observation_log(caplog: logging.LogRecord) -> None:  # type: ignore[type-arg]
    state = SimpleNamespace(
        user_id="u1",
        ws=SimpleNamespace(
            app=SimpleNamespace(state=SimpleNamespace(web_deps=SimpleNamespace(session_queue=SessionQueue())))
        ),
    )
    with caplog.at_level(logging.INFO, logger="prismclaw.app.web.chat.chat_auth"):
        asyncio.run(
            handle_abort(state, ChatAbortMessage(conversation_id="c1", reason="expert_pick"))
        )
    assert any("web.expert_pick.abort" in r.message for r in caplog.records)


def test_no_reason_emits_no_observation_log(caplog: logging.LogRecord) -> None:  # type: ignore[type-arg]
    """停止按钮路径（reason 为空）不得产生 expert_pick 观测日志。"""
    state = SimpleNamespace(
        user_id="u1",
        ws=SimpleNamespace(
            app=SimpleNamespace(state=SimpleNamespace(web_deps=SimpleNamespace(session_queue=SessionQueue())))
        ),
    )
    with caplog.at_level(logging.INFO, logger="prismclaw.app.web.chat.chat_auth"):
        asyncio.run(handle_abort(state, ChatAbortMessage(conversation_id="c1")))
    assert not any("web.expert_pick.abort" in r.message for r in caplog.records)
