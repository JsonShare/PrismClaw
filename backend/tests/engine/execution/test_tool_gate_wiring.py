"""gate_tool_call 的写路径接线不变量。

只测 `_outbox_write_reason` / `_registered_pdoc_write_reason` 抓不到「gate 里
漏调或删掉调用」这类回归，更抓不到下面这个真实故障：

`gate_tool_call` 曾在多个分支内部写 `from ...loop.types import
BeforeToolCallResult`。函数体内的 import 会让该名字成为**整个函数的局部变量**
（模块顶部虽有同名导入，却被遮蔽），因此只要正常路径上那几个分支没执行，
走到 pdoc / outbox 拦截分支时就抛 `UnboundLocalError`——门不是拦下工具，而是
把整轮 run 打崩。2026-12-07 由本文件第 3 个用例实测坐实并修复：局部导入全部
删除，统一用模块顶部导入。
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from prismclaw.engine.execution.control.kernel import CompletionState
from prismclaw.engine.execution.dispatch.call_handling import ParsedToolCall
from prismclaw.engine.execution.loop.tools import gate_tool_call
from prismclaw.engine.execution.loop.types import BeforeToolCallContext
from prismclaw.infra.workspace_paths import session_dir_name
from tests.support import review_contract_json

_SESSION_ID = "web:admin:default:s:abc123"


def _runtime(monkeypatch, tmp_path, review_contract=None):
    """构造 gate 所需最小运行时；前置门（归属/冻结/hook）全部放行。"""

    async def _no_hooks(rt, calls, **kwargs):
        return {}, False

    monkeypatch.setattr("prismclaw.engine.execution.dispatch.tools.run_pre_tool_checks", _no_hooks)
    monkeypatch.setattr(
        "prismclaw.engine.execution.dispatch.call_handling.check_frozen_call",
        lambda **kwargs: SimpleNamespace(action="allow", guidance=None),
    )
    workspace = tmp_path / "ws"
    if not workspace.exists():
        workspace.mkdir()
    return SimpleNamespace(
        request=SimpleNamespace(
            session_id=_SESSION_ID,
            workspace_tag=None,
        ),
        completion_state=CompletionState(review_contract=review_contract),
        tool_workspace_path=workspace,
        run_state=SimpleNamespace(loop_state=SimpleNamespace(tool_calls_spent=0)),
        tool_loop_state=SimpleNamespace(),
        deps=SimpleNamespace(tools={}, config=SimpleNamespace(run_loop=None)),
        state_machine=SimpleNamespace(update_tool_loop_state=lambda s: None),
        traj_scope=None,
        tool_ctx=None,
    )


def _before_ctx(name: str, args: dict) -> BeforeToolCallContext:
    return BeforeToolCallContext(
        tool_call=ParsedToolCall(call={"id": "c1"}, name=name, arguments=args),
        args=args,
        state=None,
    )


def test_outbox_write_is_blocked_through_gate(monkeypatch, tmp_path):
    from prismclaw.schema.agent.task_types import DeliveryContract

    contract = DeliveryContract(
            name="e:r", profile_json=review_contract_json()
        )
    rt = _runtime(monkeypatch, tmp_path, review_contract=contract)
    result = asyncio.run(
        gate_tool_call(rt, _before_ctx("write", {"file_path": "outbox/_findings.json"}))
    )
    assert result is not None and result.block is True
    assert "submit_document_review" in (result.reason or "")


def test_tool_results_write_passes_gate(monkeypatch, tmp_path):
    rt = _runtime(monkeypatch, tmp_path)
    result = asyncio.run(
        gate_tool_call(rt, _before_ctx("write", {"file_path": "tool_results/_findings.json"}))
    )
    assert result is None


def test_pdoc_branch_is_reachable_through_gate(monkeypatch, tmp_path):
    """pdoc 分支曾因同一处局部导入遮蔽而 UnboundLocalError。

    这里把门函数本身打桩（不依赖 document 导出链），只验证 gate 的 pdoc 分支
    能真正返回 block，而不是抛异常。
    """
    monkeypatch.setattr(
        "prismclaw.engine.execution.loop.tools._registered_pdoc_write_reason",
        lambda rt, name, args: "请改用 document.patch",
    )
    rt = _runtime(monkeypatch, tmp_path)
    result = asyncio.run(
        gate_tool_call(rt, _before_ctx("write", {"file_path": "outbox/报告.pdoc"}))
    )
    assert result is not None and result.block is True
    assert "document.patch" in (result.reason or "")


def test_non_contract_run_passes_outbox_write(monkeypatch, tmp_path):
    rt = _runtime(monkeypatch, tmp_path)
    result = asyncio.run(gate_tool_call(rt, _before_ctx("write", {"file_path": "outbox/a.md"})))
    assert result is None


def test_physical_session_dir_name_still_blocked_through_gate(monkeypatch, tmp_path):
    """接线层再核一次物理目录名形态（``session_dir_name`` 派生）——防止在门内被短路。"""
    from prismclaw.schema.agent.task_types import DeliveryContract

    rt = _runtime(
        monkeypatch,
        tmp_path,
        review_contract=DeliveryContract(
            name="e:r", profile_json=review_contract_json()
        ),
    )
    physical = session_dir_name(_SESSION_ID)
    assert physical != _SESSION_ID
    result = asyncio.run(
        gate_tool_call(rt, _before_ctx("write", {"file_path": f"sessions/{physical}/outbox/a.md"}))
    )
    assert result is not None and result.block is True
