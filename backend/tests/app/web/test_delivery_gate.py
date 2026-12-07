"""P2 终态门禁：结果导向判定 + 失败帧 + 反例探针（A4）。"""

from __future__ import annotations

import inspect
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from prismclaw.app.web.chat import chat_runner
from prismclaw.app.web.protocol.messages import SERVER_ERROR
from prismclaw.engine.execution.control.artifacts import ArtifactScanner, Scope
from prismclaw.engine.execution.delivery.contracts import unmet_contracts


def _scope(root: Path) -> Scope:
    return Scope(kind="session", root=str(root), prefixes=("outbox",))


def _write_opinion(root: Path, audit_id: str = "audit_1") -> Path:
    job = root / "outbox" / audit_id
    job.mkdir(parents=True, exist_ok=True)
    path = job / "合同_审查意见书.md"
    path.write_text("# 意见书\n", encoding="utf-8")
    return path


async def _gate(tmp_path, contract_names, baseline=None, send=None):
    send = send or AsyncMock()
    with patch.object(chat_runner, "send_event_reliable", send):
        ok = await chat_runner._assert_delivery_contract(
            state=object(),
            conversation_id="c1",
            contract_names=contract_names,
            session_root=tmp_path,
            scope=_scope(tmp_path),
            baseline=baseline if baseline is not None else {},
        )
    return ok, send


def test_unmet_contracts_three_states():
    assert unmet_contracts((), []) == ()
    assert unmet_contracts(
        ("contract-review",), ["outbox/audit_1/合同_审查意见书.md"]
    ) == ()
    assert unmet_contracts(("contract-review",), []) == ("contract-review",)
    assert unmet_contracts(
        ("contract-review",), ["outbox/a/b/合同_审查意见书.md"]
    ) == ("contract-review",)


@pytest.mark.asyncio
async def test_no_contract_never_triggers_gate(tmp_path):
    ok, send = await _gate(tmp_path, ())
    assert ok is True
    send.assert_not_awaited()


@pytest.mark.asyncio
async def test_reverse_probe_zero_artifact_is_explicit_failure(tmp_path):
    """A4 反例：未调用提交工具、只有长文本 → 不得被当作成功定稿。"""
    ok, send = await _gate(tmp_path, ("contract-review",))
    assert ok is False
    send.assert_awaited_once()
    args = send.await_args.args
    assert args[1] == SERVER_ERROR
    assert args[2] == "c1"
    assert args[3]["code"] == "delivery_missing"
    assert "submit_review_findings" in args[3]["message"]


@pytest.mark.asyncio
async def test_opinion_in_current_delta_passes(tmp_path):
    _write_opinion(tmp_path)
    ok, send = await _gate(tmp_path, ("contract-review",))
    assert ok is True
    send.assert_not_awaited()


@pytest.mark.asyncio
async def test_previous_run_artifact_cannot_satisfy_this_run(tmp_path):
    """上一轮已存在的意见书不算本轮增量，防止旧产物冒充交付。"""
    _write_opinion(tmp_path)
    baseline = ArtifactScanner(tmp_path).scan(_scope(tmp_path))
    ok, _send = await _gate(tmp_path, ("contract-review",), baseline=baseline)
    assert ok is False


@pytest.mark.asyncio
async def test_multiple_contracts_are_deduplicated(tmp_path):
    ok, send = await _gate(
        tmp_path, ("contract-review", "contract-review")
    )
    assert ok is False
    send.assert_awaited_once()


def test_done_branch_terminal_contract_is_wired():
    """结构守卫：门禁必须在 _finalize_artifacts 之前，失败时正文置空且 aborted。"""
    source = inspect.getsource(chat_runner._run_chat)
    gate_pos = source.index("delivery_ok = await _assert_delivery_contract(")
    finalize_pos = source.index("if delivery_ok:", gate_pos)
    done_pos = source.index("await _emit_terminal_done(", finalize_pos)
    assert gate_pos < finalize_pos < done_pos
    assert 'final_message=event.final_message if delivery_ok else ""' in source
    assert "aborted=not delivery_ok" in source
    # 异常终态路径不得触发门禁
    terminated = inspect.getsource(chat_runner._run_chat)
    assert terminated.count("_assert_delivery_contract(") == 1
