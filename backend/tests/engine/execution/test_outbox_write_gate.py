"""交付型运行中结构化写入 outbox 必须被工具门拒绝，工作稿引导到 tool_results/。

写策略归属契约声明（tool_exclusive_outbox），不做全局一刀切：
未声明独占的契约仍允许模型写 outbox。

门的路径判定与文件工具共用 ``WorkspaceResolver``（``_resolved_write_target``），
本文件把三类「复制路径语义」导致的真实绕过钉成回归用例：
  1. 前缀 + ``..`` 回环：``tool_results/../outbox/x``
  2. ``outbox/../outbox/x`` 回环被越界判定放行
  3. 语义 session_id 与磁盘目录名（``:`` → ``-``）不一致
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from prismclaw.engine.execution.delivery import contracts as delivery_contracts
from prismclaw.engine.execution.delivery.contracts import DeliveryContract
from prismclaw.engine.execution.loop.tools import _outbox_write_reason
from prismclaw.infra.workspace_paths import session_dir_name

# web 会话的 session_id 含 ``:``，磁盘目录名会被折叠成 ``-``：两类名字都必须识别。
_SESSION_ID = "web:admin:default:s:abc123"
_SESSION_DIR = session_dir_name(_SESSION_ID)


def _runtime(tmp_path, contract_names: tuple[str, ...] = ("contract-review",)):
    workspace = tmp_path / "ws"
    if not workspace.exists():
        workspace.mkdir()
    return SimpleNamespace(
        request=SimpleNamespace(session_id=_SESSION_ID),
        completion_state=SimpleNamespace(delivery_contracts=contract_names),
        tool_workspace_path=workspace,
    )


def test_contract_run_blocks_outbox_write_with_guidance(tmp_path):
    rt = _runtime(tmp_path)
    reason = _outbox_write_reason(rt, "write", {"file_path": "outbox/_findings.json"})
    assert reason is not None
    assert "submit_review_findings" in reason
    assert "tool_results/" in reason


def test_edit_also_blocked_and_non_outbox_allowed(tmp_path):
    rt = _runtime(tmp_path)
    assert _outbox_write_reason(rt, "edit", {"file_path": "outbox/a.md"}) is not None
    # 工作稿与项目文件不在拒绝面内
    assert _outbox_write_reason(rt, "write", {"file_path": "tool_results/_findings.json"}) is None
    assert _outbox_write_reason(rt, "write", {"file_path": "project/a.docx"}) is None


def test_no_contract_or_shell_tools_not_blocked(tmp_path):
    no_contract = _runtime(tmp_path, contract_names=())
    assert _outbox_write_reason(no_contract, "write", {"file_path": "outbox/a.md"}) is None
    # 只拦结构化写；bash 由工作区提示词纠正（与 pdoc 门同哲学）
    rt = _runtime(tmp_path)
    assert _outbox_write_reason(rt, "bash", {"command": "echo x > outbox/a.md"}) is None
    assert _outbox_write_reason(rt, "read", {"file_path": "outbox/a.md"}) is None


def test_declared_non_exclusive_contract_keeps_outbox_writable(tmp_path, monkeypatch):
    monkeypatch.setitem(
        delivery_contracts._CONTRACTS,
        "demo-artifacts",
        DeliveryContract(name="demo-artifacts", required_artifacts=()),
    )
    rt = _runtime(tmp_path, contract_names=("demo-artifacts",))
    assert _outbox_write_reason(rt, "write", {"file_path": "outbox/a.md"}) is None


def test_submit_tool_name_comes_from_contract_not_hardcoded(tmp_path, monkeypatch):
    monkeypatch.setitem(
        delivery_contracts._CONTRACTS,
        "demo-exclusive",
        DeliveryContract(
            name="demo-exclusive",
            required_artifacts=(),
            tool_exclusive_outbox=True,
            submit_tool="demo_submit_tool",
        ),
    )
    rt = _runtime(tmp_path, contract_names=("demo-exclusive",))
    reason = _outbox_write_reason(rt, "write", {"file_path": "outbox/a.md"})
    assert reason is not None
    assert "demo_submit_tool" in reason
    assert "submit_review_findings" not in reason


def test_path_normalization_delegates_to_file_tools(tmp_path):
    rt = _runtime(tmp_path)
    blocked = [
        # 格式泄漏
        '"outbox/a.md"',
        "./outbox/a.md",
        # 容器挂载点前缀泄漏
        "workspace/outbox/a.md",
        # outbox 内 ../（归一后仍在 outbox）
        "outbox/sub/../a.md",
        # 绕过 1：前缀 + .. 回环（首段不是 outbox，但解析后落在 outbox）
        "tool_results/../outbox/a.md",
        # 绕过 2：outbox/../outbox 回环（越界判定曾把它放行）
        "outbox/../outbox/a.md",
        # 绕过 3：磁盘目录名（语义 id 折叠 `:`→`-`）
        f"sessions/{_SESSION_DIR}/outbox/a.md",
    ]
    for path in blocked:
        assert _outbox_write_reason(rt, "write", {"file_path": path}) is not None, path

    allowed = [
        # 裸文件名会被文件工具自身拒绝（缺虚拟前缀），门不误拦
        "a.md",
        # 归一后仍在 outbox 内的越界尝试由文件工具边界兜底
        "outbox/../a.md",
        "outbox/../../a.md",
        # 语义 session_id 形态：文件工具自己拒绝跨形态写入，门不重复裁决
        f"sessions/{_SESSION_ID}/outbox/a.md",
        # 跨会话写：同理由文件工具拒绝
        "sessions/another-session/outbox/a.md",
    ]
    for path in allowed:
        assert _outbox_write_reason(rt, "write", {"file_path": path}) is None, path


def test_missing_session_context_degrades_to_allow(tmp_path):
    rt = _runtime(tmp_path)
    rt.request.session_id = ""
    assert _outbox_write_reason(rt, "write", {"file_path": "outbox/a.md"}) is None
    rt = _runtime(tmp_path)
    rt.tool_workspace_path = None
    assert _outbox_write_reason(rt, "write", {"file_path": "outbox/a.md"}) is None


def test_unknown_contract_still_raises(tmp_path):
    rt = _runtime(tmp_path, contract_names=("not-registered",))
    with pytest.raises(delivery_contracts.UnknownDeliveryContractError):
        _outbox_write_reason(rt, "write", {"file_path": "outbox/a.md"})
