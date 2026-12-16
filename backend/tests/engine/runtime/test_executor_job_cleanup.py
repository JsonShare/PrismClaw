"""Detached bash job：身份、作用域、输出泵、进程组与结果保留。"""

from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path

import pytest

from prismclaw.engine.runtime.agent.executor import RuntimeExecutor
from prismclaw.engine.runtime.in_process_client import InProcessRuntimeClient


def _executor(root: Path) -> RuntimeExecutor:
    return RuntimeExecutor(workspace_root=str(root))


async def _detach(
    executor: RuntimeExecutor,
    root: Path,
    command: str,
    *,
    run_id: str = "run-1",
    session_id: str = "session-1",
    soft_timeout: float = 0.05,
    hard_timeout: float | None = 5,
) -> str:
    result = await executor.bash(
        command,
        soft_timeout=soft_timeout,
        hard_timeout=hard_timeout,
        workspace_root=str(root),
        run_id=run_id,
        session_id=session_id,
        tool_call_id="call-1",
    )
    assert result.get("detached") is True, result
    job_id = result["job_id"]
    assert isinstance(job_id, str) and not job_id.isdigit()
    return job_id


async def _wait_status(
    executor: RuntimeExecutor,
    root: Path,
    job_id: str,
    *,
    run_id: str = "run-1",
    session_id: str = "session-1",
) -> dict:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        status = executor.job_status(
            job_id,
            workspace_root=str(root),
            run_id=run_id,
            session_id=session_id,
        )
        assert status is not None
        if status["status"] != "running":
            return status
        await asyncio.sleep(0.01)
    raise AssertionError(f"job did not finish: {status}")


@pytest.mark.asyncio
async def test_completed_job_keeps_drained_result_until_ack_and_ttl(tmp_path: Path) -> None:
    executor = _executor(tmp_path)
    job_id = await _detach(
        executor,
        tmp_path,
        "printf 'before'; sleep 0.1; printf 'after' >&2",
    )

    status = await _wait_status(executor, tmp_path, job_id)

    assert status["status"] == "completed"
    assert status["exit_code"] == 0
    assert status["stdout_tail"] == "before"
    assert status["stderr_tail"] == "after"
    assert status["result_acked"] is False
    assert (
        executor.list_jobs(workspace_root=str(tmp_path), run_id="run-1", session_id="session-1")[0][
            "job_id"
        ]
        == job_id
    )
    job = executor._jobs[job_id]
    assert job.job_dir.exists()

    acked = executor.job_status(
        job_id,
        workspace_root=str(tmp_path),
        run_id="run-1",
        session_id="session-1",
        ack=True,
    )
    assert acked is not None and acked["result_acked"] is True
    job.expires_at = time.monotonic() - 1
    executor._expire_jobs()
    assert job_id not in executor._jobs
    assert not job.job_dir.exists()


@pytest.mark.asyncio
async def test_failed_job_and_ttl_without_ack_are_retained(tmp_path: Path) -> None:
    executor = _executor(tmp_path)
    job_id = await _detach(executor, tmp_path, "sleep 0.1; printf 'bad' >&2; exit 7")

    status = await _wait_status(executor, tmp_path, job_id)
    assert status["status"] == "failed"
    assert status["exit_code"] == 7
    assert status["stderr_tail"] == "bad"

    job = executor._jobs[job_id]
    assert job.expires_at is not None
    job.expires_at = time.monotonic() - 1
    listed = executor.list_jobs(
        workspace_root=str(tmp_path), run_id="run-1", session_id="session-1"
    )
    assert listed == []
    assert job_id not in executor._jobs
    assert not job.job_dir.exists()


@pytest.mark.asyncio
async def test_group_wait_is_bounded_when_pgid_never_disappears(tmp_path: Path) -> None:
    executor = _executor(tmp_path)
    job_id = await _detach(
        executor,
        tmp_path,
        "nohup sleep 5 >/dev/null 2>&1 & exit 0",
        soft_timeout=0.05,
        hard_timeout=5,
    )
    job = executor._jobs[job_id]
    executor._group_alive = lambda proc: True  # type: ignore[method-assign]

    status = await _wait_status(executor, tmp_path, job_id)

    assert status["status"] == "unknown"
    assert job.done.is_set()
    assert job.expires_at is not None
    assert job.timeout_task is not None and job.timeout_task.cancelled()
    assert executor.job_kill(job_id, workspace_root=str(tmp_path), run_id="run-1") is False
    executor._signal_group(job.proc, 9)


@pytest.mark.asyncio
async def test_timeout_still_kills_group_after_leader_exits_with_grandchild_alive(
    tmp_path: Path,
) -> None:
    executor = _executor(tmp_path)
    late_file = tmp_path / "grandchild-late.txt"
    # leader 立即退出，孙辈继承进程组；不能用 leader.returncode 判定结束。
    command = f"nohup sh -c 'sleep 0.5; printf late > \"{late_file}\"' >/dev/null 2>&1 & exit 0"
    job_id = await _detach(
        executor,
        tmp_path,
        command,
        soft_timeout=0.05,
        hard_timeout=0.15,
    )

    status = await _wait_status(executor, tmp_path, job_id)
    assert status["status"] == "timeout"
    assert status["exit_code"] == 0
    await asyncio.sleep(0.8)
    assert not late_file.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("soft_timeout", [5, 0.05])
async def test_hard_timeout_starts_at_spawn_and_kills_host_process_group(
    tmp_path: Path, soft_timeout: float
) -> None:
    executor = _executor(tmp_path)
    pid_file = tmp_path / "child.pid"
    late_file = tmp_path / "late.txt"
    command = (
        f"(sleep 5; printf late > '{late_file}') & "
        f"child=$!; printf '%s' \"$child\" > '{pid_file}'; wait \"$child\""
    )

    # hard <= soft 也必须注册 killer；0.2s 包含进程启动后的全部耗时。
    result = await executor.bash(
        command,
        soft_timeout=soft_timeout,
        hard_timeout=0.2,
        workspace_root=str(tmp_path),
        run_id="run-1",
        session_id="session-1",
    )
    if result.get("detached"):
        status = await _wait_status(executor, tmp_path, result["job_id"])
        assert status["status"] == "timeout"
        assert status["exit_code"] not in (None, 0)
    else:
        assert result["timed_out"] is True
        assert result["exit_code"] not in (0, None)
    child_pid = int(pid_file.read_text())
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        try:
            os.kill(child_pid, 0)
        except ProcessLookupError:
            break
        await asyncio.sleep(0.02)
    else:
        pytest.fail(f"child process {child_pid} survived group kill")
    assert not late_file.exists()


@pytest.mark.asyncio
async def test_job_scope_rejects_cross_workspace_run_and_session(tmp_path: Path) -> None:
    alice = tmp_path / "alice"
    bob = tmp_path / "bob"
    alice.mkdir()
    bob.mkdir()
    executor = _executor(tmp_path)
    job_id = await _detach(executor, alice, "sleep 5", run_id="run-1")

    assert executor.job_status(job_id, workspace_root=str(bob), run_id="run-1") is None
    assert executor.job_status(job_id, workspace_root=str(alice), run_id="run-2") is None
    assert (
        executor.job_status(
            job_id,
            workspace_root=str(alice),
            run_id="run-1",
            session_id="other-session",
        )
        is None
    )
    assert executor.job_kill(job_id, workspace_root=str(bob), run_id="run-1") is False
    assert executor.job_kill(job_id, workspace_root=str(alice), run_id="run-2") is False
    assert executor.list_jobs(workspace_root=str(bob), run_id="run-1") == []
    assert executor.list_jobs(workspace_root=str(alice), run_id="run-2") == []
    assert executor.list_jobs(workspace_root=str(alice), run_id="") == []

    assert executor.job_kill(
        job_id, workspace_root=str(alice), run_id="run-1", session_id="session-1"
    )
    await _wait_status(executor, alice, job_id)


@pytest.mark.asyncio
async def test_new_runtime_generation_cannot_query_previous_executor(tmp_path: Path) -> None:
    first = InProcessRuntimeClient(workspace_root=str(tmp_path))
    second = InProcessRuntimeClient(workspace_root=str(tmp_path))
    detached = await first.bash(
        "sleep 5",
        soft_timeout=0.05,
        hard_timeout=5,
        workspace_root=str(tmp_path),
        run_id="run-1",
        session_id="session-1",
    )
    job_id = detached["job_id"]

    assert (
        await second.job_status(
            job_id,
            workspace_root=str(tmp_path),
            run_id="run-1",
            session_id="session-1",
        )
        is None
    )
    assert (
        await second.job_kill(
            job_id,
            workspace_root=str(tmp_path),
            run_id="run-1",
            session_id="session-1",
        )
        is False
    )

    assert await first.job_kill(
        job_id,
        workspace_root=str(tmp_path),
        run_id="run-1",
        session_id="session-1",
    )


def test_shell_classification_fails_closed_for_compound_or_redirected_reads() -> None:
    classify = RuntimeExecutor._command_may_write
    assert classify("cat report.md") is False
    assert classify("grep -n pattern file.txt") is False
    assert classify("cat report.md > outbox/report.md") is True
    assert classify("cat report.md | sh") is True
    assert classify("find . -delete") is True
    assert classify("echo $(touch outbox/x)") is True


@pytest.mark.asyncio
async def test_bash_job_pipes_do_not_follow_workspace_work_symlink(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    outside = tmp_path / "outside-work"
    outside.mkdir()
    (workspace / ".work").symlink_to(outside, target_is_directory=True)

    result = await _executor(workspace).bash(
        "printf ok", workspace_root=str(workspace), run_id="run-1"
    )

    assert result["exit_code"] == 0, result["stderr"]
    assert result["stdout"] == "ok"
    assert list(outside.rglob("stdout")) == []
    assert list(outside.rglob("stderr")) == []
    assert not (outside / "run" / "jobs").exists()


@pytest.mark.asyncio
async def test_sync_command_cleans_job_directory_and_does_not_register(tmp_path: Path) -> None:
    executor = _executor(tmp_path)
    result = await executor.bash(
        "printf ok",
        soft_timeout=5,
        hard_timeout=5,
        workspace_root=str(tmp_path),
        run_id="run-1",
    )

    assert result["exit_code"] == 0
    assert result["stdout"] == "ok"
    assert executor._jobs == {}
    jobs_root = tmp_path / ".work" / "run" / "jobs"
    assert not jobs_root.exists()
