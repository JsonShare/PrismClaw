from __future__ import annotations

from prismclaw.engine.execution.control.member_facts import aggregate_wait_state


def _member(status: str, outputs: list[str] | None = None) -> dict[str, object]:
    return {
        "submission_status": "accepted",
        "handoff_status": status,
        "affected_outputs": outputs or [],
    }


def test_scoped_wait_does_not_block_unrelated_outputs() -> None:
    members = [
        _member("needs_user_input", ["filing", "forum"]),
        {"submission_status": "accepted", "handoff_status": "complete"},
    ]
    assert aggregate_wait_state(members) is None


def test_unscoped_wait_fails_closed_as_global_needs_input() -> None:
    assert aggregate_wait_state([_member("needs_user_input")]) == "needs_user_input"


def test_scoped_blocked_does_not_become_global_blocked() -> None:
    assert aggregate_wait_state([_member("blocked", ["filing"])]) is None


def test_global_blocked_is_reported() -> None:
    assert aggregate_wait_state([_member("blocked")]) == "blocked"
