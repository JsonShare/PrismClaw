"""产物事实与证据台账的单元契约。

* ``ArtifactScanner`` 是产物事实的唯一来源，只做 stat / 枚举。
* ``record_tool_evidence`` 只认「成功 + 声明路径真实变更」，不看工具名类别。
"""

from __future__ import annotations

import os
from pathlib import Path

from prismclaw.engine.execution.control.artifacts import ArtifactScanner, Scope
from prismclaw.engine.execution.control.evidence import record_tool_evidence


class _Call:
    def __init__(self, call_id: str, name: str, arguments: dict | None) -> None:
        self.call_id = call_id
        self.name = name
        self.arguments = arguments


class _Result:
    def __init__(self, tool_call_id: str, is_error: bool = False) -> None:
        self.tool_call_id = tool_call_id
        self.is_error = is_error


def _bump(path: Path) -> None:
    stat = path.stat()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))


def test_stat_paths_detects_change_and_missing(tmp_path: Path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    target = workspace / "out.md"
    target.write_text("v1", encoding="utf-8")

    scanner = ArtifactScanner(workspace)
    before = scanner.stat_paths(("out.md", "absent.md"))
    assert before["out.md"] is not None
    assert before["absent.md"] is None

    _bump(target)
    after = scanner.stat_paths(("out.md", "absent.md"))
    assert after["out.md"] != before["out.md"]
    assert after["absent.md"] is None


def test_stat_paths_resolves_relative_against_workspace_root(tmp_path: Path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "rel.md").write_text("x", encoding="utf-8")

    scanner = ArtifactScanner(workspace)
    snapshot = scanner.stat_paths(("rel.md",))
    assert snapshot["rel.md"] is not None


def test_record_tool_evidence_counts_real_write(tmp_path: Path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    target = workspace / "out.md"

    scanner = ArtifactScanner(workspace)
    call = _Call("c1", "write", {"file_path": "out.md"})
    before = scanner.stat_paths((str(target),))
    target.write_text("v1", encoding="utf-8")
    after = scanner.stat_paths((str(target),))

    record = record_tool_evidence(
        task_id="t1",
        run_id="r1",
        session_id="s1",
        call=call,
        result=_Result("c1"),
        before=before,
        after=after,
        workspace_root=str(workspace),
        resolved_paths={"out.md": str(target)},
    )
    assert record.wrote_paths == ["out.md"]
    assert record.status == "ok"
    assert record.origin == "main"


def test_record_tool_evidence_unchanged_file_is_not_a_write(tmp_path: Path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    target = workspace / "out.md"
    target.write_text("v1", encoding="utf-8")

    scanner = ArtifactScanner(workspace)
    call = _Call("c1", "write", {"file_path": "out.md"})
    before = scanner.stat_paths((str(target),))
    after = scanner.stat_paths((str(target),))

    record = record_tool_evidence(
        task_id="t1",
        run_id="r1",
        session_id="s1",
        call=call,
        result=_Result("c1"),
        before=before,
        after=after,
        workspace_root=str(workspace),
        resolved_paths={"out.md": str(target)},
    )
    assert record.wrote_paths == []


def test_record_tool_evidence_read_and_error_have_no_writes(tmp_path: Path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    target = workspace / "out.md"
    target.write_text("v1", encoding="utf-8")

    scanner = ArtifactScanner(workspace)
    read_call = _Call("c1", "read", {"file_path": "out.md"})
    before = scanner.stat_paths((str(target),))
    after = scanner.stat_paths((str(target),))

    read_record = record_tool_evidence(
        task_id="t1",
        run_id="r1",
        session_id="s1",
        call=read_call,
        result=_Result("c1"),
        before=before,
        after=after,
        workspace_root=str(workspace),
        resolved_paths={"out.md": str(target)},
    )
    assert read_record.wrote_paths == []

    target.write_text("v2", encoding="utf-8")
    changed_after = scanner.stat_paths((str(target),))
    error_record = record_tool_evidence(
        task_id="t1",
        run_id="r1",
        session_id="s1",
        call=read_call,
        result=_Result("c1", is_error=True),
        before=before,
        after=changed_after,
        workspace_root=str(workspace),
        resolved_paths={"out.md": str(target)},
    )
    assert error_record.status == "error"
    assert error_record.wrote_paths == []


def test_record_tool_evidence_does_not_attribute_external_change_to_read(tmp_path: Path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    target = workspace / "out.md"
    target.write_text("v1", encoding="utf-8")
    scanner = ArtifactScanner(workspace)
    call = _Call("c1", "read", {"file_path": "out.md"})
    before = scanner.stat_paths((str(target),))
    target.write_text("changed by another call", encoding="utf-8")
    after = scanner.stat_paths((str(target),))

    record = record_tool_evidence(
        task_id="t1",
        run_id="r1",
        session_id="s1",
        call=call,
        result=_Result("c1"),
        before=before,
        after=after,
        workspace_root=str(workspace),
        resolved_paths={"out.md": str(target)},
    )

    assert record.wrote_paths == []


def test_record_tool_evidence_imports_verified_child_artifact(tmp_path: Path):
    from prismclaw.schema.content.content_types import RuntimeControlArtifact

    child_path = "sessions/child/outbox/report.json"
    (tmp_path / child_path).parent.mkdir(parents=True)
    (tmp_path / child_path).write_text("{}", encoding="utf-8")
    result = _Result("c1")
    result.runtime_control = RuntimeControlArtifact(evidence_files=(child_path,))
    call = _Call("c1", "sub_agent", {"agents": []})

    record = record_tool_evidence(
        task_id="root-task",
        run_id="root-run",
        session_id="root-session",
        call=call,
        result=result,
        before={},
        after={},
        workspace_root=str(tmp_path),
        resolved_paths={},
    )

    assert record.task_id == "root-task"
    assert record.run_id == "root-run"
    assert record.origin == "subagent"
    assert record.wrote_paths == [child_path]


def test_record_tool_evidence_sub_agent_origin(tmp_path: Path):
    call = _Call("c1", "sub_agent", None)
    record = record_tool_evidence(
        task_id="t1",
        run_id="r1",
        session_id="s1",
        call=call,
        result=_Result("c1"),
        before={},
        after={},
        workspace_root=str(tmp_path),
        resolved_paths={},
    )
    assert record.origin == "subagent"
    assert record.wrote_paths == []


def test_scan_outbox_scope_keys_are_root_relative(tmp_path: Path):
    workspace = tmp_path / "ws"
    outbox = workspace / "outbox"
    outbox.mkdir(parents=True)
    (outbox / "x.md").write_text("x", encoding="utf-8")
    (workspace / "root.md").write_text("root", encoding="utf-8")

    scanner = ArtifactScanner(workspace)
    snapshot = scanner.scan(Scope(kind="workspace", root=str(workspace), prefixes=("outbox",)))
    assert set(snapshot) == {"outbox/x.md"}
