"""展示消息 seq 的单测。

前端做增量对账时，一条展示消息可能由多条 entry 聚合而成（assistant 的
多轮迭代 + 其工具结果），所以展示 seq 必须是组内最大值——取错会让
"后到的工具结果/更新"被客户端 last_seq 永久跳过。
"""

from __future__ import annotations

from prismclaw.app.web.routers._message_helpers import _build_display_messages
from prismclaw.schema.agent.session import SessionHeader
from prismclaw.schema.agent.task_runtime import AcceptanceEvaluation, ReviewDecisionRecord
from prismclaw.schema.session.types import (
    REVIEW_DECISION_CUSTOM_TYPE,
    CustomEntry,
    MessageEntry,
    SessionTree,
)


def _tree(entries: list[MessageEntry]) -> SessionTree:
    return SessionTree(
        header=SessionHeader(id="s1", workspace_id="w1", agent_id="a1"),
        entries={entry.id: entry for entry in entries},
        order=[entry.id for entry in entries],
        leaf_id=entries[-1].id if entries else None,
    )


def _user(entry_id: str, seq: int, content: str = "hi") -> MessageEntry:
    return MessageEntry(id=entry_id, parent_id=None, role="user", content=content, seq=seq)


def _assistant(
    entry_id: str, seq: int, content: str, tool_calls: list[dict] | None = None
) -> MessageEntry:
    return MessageEntry(
        id=entry_id,
        parent_id=None,
        role="assistant",
        content=content,
        seq=seq,
        tool_calls=tool_calls,
    )


def _tool(entry_id: str, seq: int, tool_call_id: str = "tc1") -> MessageEntry:
    return MessageEntry(
        id=entry_id,
        parent_id=None,
        role="tool",
        content="ok",
        seq=seq,
        tool_call_id=tool_call_id,
        tool_name="read_file",
    )


def test_assistant_group_takes_max_seq() -> None:
    tree = _tree(
        [
            _user("u1", 1),
            _assistant("a1", 2, "第一步"),
            _assistant("a2", 5, "完成"),
        ]
    )
    messages = _build_display_messages(tree)
    assert [m["role"] for m in messages] == ["user", "assistant"]
    assert messages[1]["seq"] == 5


def test_tool_entry_seq_participates_in_group_max() -> None:
    tree = _tree(
        [
            _user("u1", 1),
            _assistant("a1", 3, "调用工具", [{"id": "tc1", "function": {"name": "read_file"}}]),
            _tool("t1", 9),
        ]
    )
    messages = _build_display_messages(tree)
    assert messages[1]["seq"] == 9


def test_user_message_uses_own_seq() -> None:
    tree = _tree([_user("u1", 7), _assistant("a1", 8, "答")])
    messages = _build_display_messages(tree)
    assert messages[0]["seq"] == 7


def test_group_seq_resets_between_turns() -> None:
    tree = _tree(
        [
            _user("u1", 1),
            _assistant("a1", 5, "第一轮"),
            _user("u2", 8),
            _assistant("a2", 9, "第二轮"),
        ]
    )
    messages = _build_display_messages(tree)
    assert [m["seq"] for m in messages] == [1, 5, 8, 9]


def test_only_assistant_reference_block_is_stripped() -> None:
    user_text = '用户示例\n<!--references\n[{"title":"用户字面值"}]\n-->\n后续正文'
    tree = _tree(
        [
            _user("u1", 1, user_text),
            _assistant(
                "a1",
                2,
                '答案\n<!--references\n[{"title":"内部来源","url":"https://example.com"}]\n-->',
            ),
        ]
    )

    messages = _build_display_messages(tree)

    assert messages[0]["content"] == user_text
    assert messages[1]["content"] == "答案"


def _review(
    decision_id: str,
    source_id: str,
    seq: int,
    *,
    task_id: str = "task-1",
    verdict: str = "blocked",
    terminal_reason: str = "blocked_no_progress",
    decision_verdict: str = "TERMINATE",
    status: str = "unmet",
) -> CustomEntry:
    record = ReviewDecisionRecord(
        decision_id=decision_id,
        task_id=task_id,
        source_user_entry_id=source_id,
        verdict=verdict,  # type: ignore[arg-type]
        reason="交付物未通过验收：缺少产物：outbox/report.docx",
        terminal_reason=terminal_reason,
        decision_verdict=decision_verdict,  # type: ignore[arg-type]
        acceptance_evaluation=[
            AcceptanceEvaluation(
                criterion="outbox/report.docx",
                status=status,  # type: ignore[arg-type]
                note="缺少产物",
            )
        ],
    )
    return CustomEntry(
        id=f"review-entry-{seq}",
        parent_id=None,
        seq=seq,
        custom_type=REVIEW_DECISION_CUSTOM_TYPE,
        data=record.model_dump(mode="json"),
    )


def test_blocked_review_is_attached_to_source_turn_and_updates_seq() -> None:
    tree = _tree([_user("u1", 1), _assistant("a1", 2, "正在处理")])
    review = _review("review-final", "u1", 20)
    tree.entries[review.id] = review

    messages = _build_display_messages(tree)

    assistant = messages[1]
    assert assistant["seq"] == 20
    assert assistant["turn_order"] == 0
    assert assistant["delivery_error"] == {
        "decision_id": "review-final",
        "message": "交付物未通过验收：缺少产物：outbox/report.docx",
    }


def test_later_repair_clears_previous_delivery_failure() -> None:
    tree = _tree([_user("u1", 1), _assistant("a1", 2, "正在处理")])
    final = _review("review-terminal", "u1", 20)
    repair = _review(
        "review-repair",
        "u1",
        21,
        verdict="repair",
        terminal_reason=None,
        decision_verdict="REPAIR",
    )
    for entry in (final, repair):
        tree.entries[entry.id] = entry

    messages = _build_display_messages(tree)

    assert "delivery_error" not in messages[1]
    assert messages[1]["seq"] == 21


def test_other_terminal_reason_is_not_delivery_failure() -> None:
    tree = _tree([_user("u1", 1), _assistant("a1", 2, "已停止")])
    review = _review("review-budget", "u1", 20, terminal_reason="budget_iterations")
    tree.entries[review.id] = review

    messages = _build_display_messages(tree)

    assert "delivery_error" not in messages[1]


def test_turn_order_does_not_follow_late_meta_seq() -> None:
    tree = _tree(
        [
            _user("u1", 1),
            _assistant("a1", 2, "第一轮"),
            _user("u2", 8),
            _assistant("a2", 9, "第二轮"),
        ]
    )
    review = _review("review-final", "u1", 100)
    tree.entries[review.id] = review

    messages = _build_display_messages(tree)

    assert messages[1]["seq"] == 2
    assert messages[1]["turn_order"] == 0
    assert messages[3]["seq"] == 100
    assert messages[3]["turn_order"] == 2


def test_steering_user_does_not_steal_task_delivery_review() -> None:
    from prismclaw.schema.session.types import TASK_SPEC_CUSTOM_TYPE, CustomEntry

    tree = _tree(
        [
            _user("u-source", 1),
            _assistant("a-tool", 2, "工具执行中", [{"id": "tc1"}]),
            _user("u-steer", 3, "补充：继续"),
            _assistant("a-final", 4, "最终阶段答复"),
        ]
    )
    spec = CustomEntry(
        id="task-spec-1",
        parent_id=None,
        seq=5,
        custom_type=TASK_SPEC_CUSTOM_TYPE,
        data={
            "task_id": "task-1",
            "session_id": "s1",
            "goal": "生成讨论单",
            "source_user_entry_id": "u-source",
            "attachment_refs": [],
            "designated_skills": [],
            "delivery_contracts": [],
        },
    )
    review = _review("review-final", "u-source", 20)
    tree.entries[spec.id] = spec
    tree.entries[review.id] = review

    messages = _build_display_messages(tree)
    failed = [m for m in messages if m.get("delivery_error")]

    assert len(failed) == 1
    assert failed[0]["id"] == "a-final"
    assert failed[0]["turn_order"] == 2


def test_new_user_after_terminal_review_does_not_inherit_old_task() -> None:
    from prismclaw.schema.session.types import TASK_SPEC_CUSTOM_TYPE

    tree = _tree(
        [
            _user("u1", 1),
            _assistant("a1", 2, "第一轮"),
            _user("u2", 21, "第二轮提前退出"),
            _assistant("a2", 22, "hook 阻断"),
        ]
    )
    spec = CustomEntry(
        id="spec-1",
        parent_id=None,
        seq=5,
        custom_type=TASK_SPEC_CUSTOM_TYPE,
        data={"task_id": "task-1", "session_id": "s1", "goal": "g", "source_user_entry_id": "u1"},
    )
    review = _review("r1", "u1", 20)
    tree.entries[spec.id] = spec
    tree.entries[review.id] = review

    messages = _build_display_messages(tree)
    by_id = {m["id"]: m for m in messages if m.get("id")}

    assert "delivery_error" in by_id["a1"]
    assert "delivery_error" not in by_id["a2"]


def test_many_steering_groups_do_not_share_review_seq() -> None:
    from prismclaw.schema.session.types import TASK_SPEC_CUSTOM_TYPE

    entries = [_user("u1", 1), _assistant("a0", 2, "处理中")]
    for i in range(1, 101):
        entries.append(_user(f"u{i + 1}", i * 2 + 1, "继续"))
        entries.append(_assistant(f"a{i}", i * 2 + 2, f"阶段{i}"))
    tree = _tree(entries)
    spec = CustomEntry(
        id="spec-1",
        parent_id=None,
        seq=299,
        custom_type=TASK_SPEC_CUSTOM_TYPE,
        data={"task_id": "task-1", "session_id": "s1", "goal": "g", "source_user_entry_id": "u1"},
    )
    review = _review("r1", "u1", 300)
    tree.entries[spec.id] = spec
    tree.entries[review.id] = review

    messages = _build_display_messages(tree)
    assistants = [m for m in messages if m["role"] == "assistant"]
    raised = [m["id"] for m in assistants if m["seq"] == 300]

    assert raised == ["a100"]
    assert sum(1 for m in assistants if m.get("delivery_error")) == 1


def test_repair_after_assistant_group_migration_raises_old_group_for_clear() -> None:
    tree = _tree(
        [
            _user("u1", 1),
            _assistant("a1", 2, "失败时回答"),
            _user("u2", 11, "继续"),
            _assistant("a2", 12, "修复中"),
        ]
    )
    failed = _review("r-failed", "u1", 10)
    repair = _review(
        "r-repair",
        "u1",
        20,
        verdict="repair",
        terminal_reason=None,
        decision_verdict="REPAIR",
        status="met",
    )
    for review in (failed, repair):
        tree.entries[review.id] = review

    messages = _build_display_messages(tree)
    by_id = {m["id"]: m for m in messages if m.get("id")}
    assert "delivery_error" not in by_id["a1"]
    assert by_id["a1"]["seq"] == 20
    assert by_id["a2"]["seq"] == 20


def test_different_tasks_same_source_do_not_overwrite() -> None:
    from prismclaw.schema.session.types import TASK_SPEC_CUSTOM_TYPE

    tree = _tree([_user("u1", 1), _assistant("a1", 2, "答复")])
    for task_id, seq in (("task-1", 10), ("task-2", 20)):
        spec = CustomEntry(
            id=f"spec-{task_id}",
            parent_id=None,
            seq=seq - 2,
            custom_type=TASK_SPEC_CUSTOM_TYPE,
            data={
                "task_id": task_id,
                "session_id": "s1",
                "goal": "同一源消息的两个 task",
                "source_user_entry_id": "u1",
            },
        )
        review = _review(f"review-{task_id}", "u1", seq, task_id=task_id)
        tree.entries[spec.id] = spec
        tree.entries[review.id] = review

    messages = _build_display_messages(tree)
    assistant = next(m for m in messages if m["role"] == "assistant")

    # task_by_source 对同 source 的多个快照保留最后一个 task；它必须精确命中
    # task-2，不能因为 task-1 的 seq 较旧或跨 task 合并而串记录。
    assert assistant["delivery_error"]["decision_id"] == "review-task-2"


def test_missing_assistant_group_gets_nonpersistent_system_failure() -> None:
    tree = _tree([_user("u1", 1)])
    review = _review("review-final", "u1", 20)
    tree.entries[review.id] = review

    messages = _build_display_messages(tree)

    assert messages[1]["role"] == "system"
    assert messages[1]["id"] == "delivery_failure:review-final"
    assert messages[1]["seq"] == 20
    assert messages[1]["projection_only"] is True
    assert len(tree.order) == 1


def test_complete_review_without_assistant_emits_clear_tombstone_only_for_sync() -> None:
    tree = _tree([_user("u1", 1)])
    failed = _review("r-failed", "u1", 20)
    complete = _review(
        "r-complete",
        "u1",
        21,
        verdict="complete",
        terminal_reason=None,
        decision_verdict="COMPLETE",
        status="met",
    )
    tree.entries[failed.id] = failed
    tree.entries[complete.id] = complete

    history = _build_display_messages(tree)
    assert [m["role"] for m in history] == ["user"]

    sync_messages = _build_display_messages(tree, include_tombstones=True)
    tombstone = sync_messages[1]
    assert tombstone["id"] == "delivery_failure:r-failed"
    assert tombstone["projection_tombstone"] is True
    assert tombstone["content"] == ""
    assert tombstone["seq"] == 21


def test_user_unclosed_reference_block_does_not_swallow_tail() -> None:
    user_text = "请原样保留 <!--references\n这只是用户输入的后续正文"
    tree = _tree([_user("u1", 1, user_text)])

    messages = _build_display_messages(tree)

    assert messages[0]["content"] == user_text
