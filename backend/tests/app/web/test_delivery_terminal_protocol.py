"""chat.done 不再携带正文；中断标记只来自消息投影。"""

from __future__ import annotations

from prismclaw.schema.content.streaming import Done


def test_done_protocol_has_no_final_message_field() -> None:
    done = Done(assistant_message_id="a1", usage={"total_tokens": 3})

    assert done.model_dump(mode="json") == {
        "type": "done",
        "assistant_message_id": "a1",
        "usage": {"total_tokens": 3},
    }


def test_done_without_message_id_is_valid() -> None:
    assert Done().assistant_message_id is None
