"""Web 终态错误协议只映射内核事实，不做第二套交付验收。"""

from __future__ import annotations

from prismclaw.app.web.chat.chat_runner import _terminal_error_payload


def test_blocked_no_progress_maps_to_delivery_missing_with_decision_id() -> None:
    payload = _terminal_error_payload(
        error_code="blocked_no_progress",
        message="交付物未通过验收：缺少产物：outbox/report.docx",
        review_decision_id="task:review:abc",
    )

    assert payload == {
        "code": "delivery_missing",
        "message": "交付物未通过验收：缺少产物：outbox/report.docx",
        "review_decision_id": "task:review:abc",
    }


def test_missing_review_record_does_not_fabricate_decision_id() -> None:
    payload = _terminal_error_payload(
        error_code="blocked_no_progress",
        message="任务已终止",
        review_decision_id=None,
    )

    assert payload["code"] == "delivery_missing"
    assert "review_decision_id" not in payload


def test_other_terminal_codes_are_not_delivery_failures() -> None:
    for code in ("aborted", "budget_iterations", "needs_user_input", "internal_error"):
        payload = _terminal_error_payload(
            error_code=code,
            message="终止",
            review_decision_id="must-not-leak",
        )
        assert payload["code"] == code
        assert "review_decision_id" not in payload
