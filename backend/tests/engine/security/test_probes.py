from __future__ import annotations

from pathlib import Path

from prismclaw.engine.security.gate.probes import (
    run_preflight_probe,
    run_recovery_probe,
)
from prismclaw.schema.agent.task_types import TaskSpec


def _write(root: Path, relative: str, content: str = "x") -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _task_spec(goal: str) -> TaskSpec:
    return TaskSpec(
        task_id="t1",
        session_id="s1",
        goal=goal,
        attachment_refs=[],
        designated_skills=[],
        delivery_contracts=[],
    )


def _signal_codes(result) -> list[str]:
    return [signal.code for signal in result.signals]


def test_preflight_reports_existing_and_critical_paths(tmp_path: Path) -> None:
    _write(tmp_path, "pyproject.toml")
    _write(tmp_path, "src/main.py")

    result = run_preflight_probe(user_message="看一下 src/main.py", workspace_path=tmp_path)

    assert result.mentioned_paths == ["src/main.py"]
    assert result.existing_paths == ["src/main.py"]
    assert "pyproject.toml" in result.critical_workspace_paths
    assert set(result.model_dump()) == {
        "probe_id",
        "workspace_root",
        "mentioned_paths",
        "existing_paths",
        "critical_workspace_paths",
        "signals",
        "summary",
    }


def test_preflight_marks_critical_path_as_warning(tmp_path: Path) -> None:
    """触碰关键路径只是提示级信号：量的是触碰面，不是后果。"""
    _write(tmp_path, "configs/app.yaml")

    result = run_preflight_probe(user_message="改 configs/app.yaml", workspace_path=tmp_path)

    severities = {s.code: s.severity for s in result.signals}
    assert severities["critical_path"] == "warning"


def test_preflight_detects_single_file_adjacent_to_cjk(tmp_path: Path) -> None:
    """中文紧邻的单文件名也必须被识别为关键路径。"""
    _write(tmp_path, "pyproject.toml")

    result = run_preflight_probe(user_message="修改pyproject.toml", workspace_path=tmp_path)

    assert result.mentioned_paths == ["pyproject.toml"]
    assert result.existing_paths == ["pyproject.toml"]
    assert {s.code: s.severity for s in result.signals}["critical_path"] == "warning"


def test_preflight_preserves_dot_directory_paths(tmp_path: Path) -> None:
    _write(tmp_path, ".github/workflows/pages.yml")

    result = run_preflight_probe(
        user_message="更新 .github/workflows/pages.yml",
        workspace_path=tmp_path,
    )

    assert result.mentioned_paths == [".github/workflows/pages.yml"]
    assert result.existing_paths == [".github/workflows/pages.yml"]
    assert {s.code: s.severity for s in result.signals}["critical_path"] == "warning"


def test_path_extraction_ignores_urls_and_versions() -> None:
    from prismclaw.engine.security.gate.probes import _extract_workspace_paths

    assert _extract_workspace_paths("见 https://github.com/a/b/blob/main/README.md") == []
    assert _extract_workspace_paths("版本 v1.2.3 与 Python 3.11") == []
    assert _extract_workspace_paths("调用 os.path.join") == []


def test_workspace_paths_remain_security_mentions_not_completion_targets() -> None:
    from prismclaw.engine.security.gate.probes import _extract_workspace_paths

    message = (
        "请读取 inbox/report.md，生成 outbox/summary.html，"
        "然后运行 check_output.py 校验；最后修改 src/app.ts。"
    )

    assert _extract_workspace_paths(message) == [
        "inbox/report.md",
        "outbox/summary.html",
        "check_output.py",
        "src/app.ts",
    ]


async def test_initial_task_spec_persists_preflight_without_guessing_outputs(
    tmp_path: Path,
) -> None:
    from prismclaw.engine.security.gate.governance import build_initial_task_spec
    from prismclaw.schema.agent.session import SessionHeader
    from prismclaw.schema.session.types import SessionTree

    tree = SessionTree(
        header=SessionHeader(id="session-1", workspace_id="default", agent_id="agent-1")
    )
    message = (
        "生成 outbox/report.html，然后运行 check_output.py；读取 inbox/input.md 但不要修改它。"
    )

    spec = await build_initial_task_spec(
        session_id="session-1",
        user_message=message,
        tree=tree,
        workspace_path=tmp_path,
    )

    assert spec.preflight_probe is not None
    assert "check_output.py" in spec.preflight_probe.mentioned_paths
    assert "inbox/input.md" in spec.preflight_probe.mentioned_paths
    restored = TaskSpec.model_validate(spec.model_dump(mode="json"))
    assert restored.preflight_probe == spec.preflight_probe


def test_task_spec_source_user_entry_survives_serialization() -> None:
    spec = _task_spec("生成讨论单").model_copy(update={"source_user_entry_id": "user-entry-1"})

    restored = TaskSpec.model_validate(spec.model_dump(mode="json"))

    assert restored.source_user_entry_id == "user-entry-1"
    legacy_payload = spec.model_dump(mode="json")
    legacy_payload.pop("source_user_entry_id")
    assert TaskSpec.model_validate(legacy_payload).source_user_entry_id == ""


def test_preflight_without_workspace(tmp_path: Path) -> None:
    result = run_preflight_probe(user_message="你好", workspace_path=tmp_path / "missing")

    assert result.workspace_root is None
    assert result.mentioned_paths == []
    assert result.existing_paths == []
    assert _signal_codes(result) == ["workspace_unavailable"]


def test_preflight_ignores_git_worktree_state(tmp_path: Path) -> None:
    """预检信号不随 Git 工作区脏度变化（git 探查已删除）。"""
    _write(tmp_path, "src/main.py")
    before = run_preflight_probe(user_message="看 src/main.py", workspace_path=tmp_path)

    _write(tmp_path, ".git/HEAD", "ref: refs/heads/main\n")
    _write(tmp_path, "src/untracked.py")
    after = run_preflight_probe(user_message="看 src/main.py", workspace_path=tmp_path)

    assert [s.code for s in after.signals] == [s.code for s in before.signals]


def test_recovery_ready_after_clean_preflight(tmp_path: Path) -> None:
    _write(tmp_path, "pyproject.toml")
    _write(tmp_path, ".github/workflows/pages.yml")
    preflight = run_preflight_probe(user_message="你好", workspace_path=tmp_path)
    assert ".github/workflows/pages.yml" in preflight.critical_workspace_paths

    result = run_recovery_probe(
        task_spec=None,
        workspace_path=tmp_path,
        preflight_probe=preflight,
    )

    assert result.status == "ready"
    assert result.baseline_source == "preflight_probe"
    assert result.missing_paths == []
    assert "preflight_baseline_reused" in _signal_codes(result)


def test_recovery_degraded_when_preflight_target_missing(tmp_path: Path) -> None:
    _write(tmp_path, "src/main.py")
    preflight = run_preflight_probe(user_message="看 src/main.py", workspace_path=tmp_path)
    assert preflight.existing_paths == ["src/main.py"]

    (tmp_path / "src/main.py").unlink()
    result = run_recovery_probe(
        task_spec=None,
        workspace_path=tmp_path,
        preflight_probe=preflight,
    )

    assert result.status == "degraded"
    assert result.missing_paths == ["src/main.py"]
    assert "referenced_paths_missing" in _signal_codes(result)


def test_recovery_blocked_when_critical_path_missing(tmp_path: Path) -> None:
    _write(tmp_path, "pyproject.toml")
    _write(tmp_path, "src/main.py")
    preflight = run_preflight_probe(user_message="你好", workspace_path=tmp_path)
    assert preflight.critical_workspace_paths == ["pyproject.toml"]

    (tmp_path / "pyproject.toml").unlink()
    result = run_recovery_probe(
        task_spec=None,
        workspace_path=tmp_path,
        preflight_probe=preflight,
    )

    assert result.status == "blocked"
    assert result.missing_paths == ["pyproject.toml"]
    assert {s.code: s.severity for s in result.signals}["critical_workspace_drift"] == "high"


def test_recovery_blocked_without_workspace(tmp_path: Path) -> None:
    result = run_recovery_probe(
        task_spec=None,
        workspace_path=tmp_path / "missing",
        preflight_probe=None,
    )

    assert result.status == "blocked"
    assert _signal_codes(result) == ["workspace_missing"]
    assert result.signals[0].severity == "high"


def test_recovery_falls_back_to_task_spec_text(tmp_path: Path) -> None:
    _write(tmp_path, "src/main.py")

    result = run_recovery_probe(
        task_spec=_task_spec("检查 src/main.py"),
        workspace_path=tmp_path,
        preflight_probe=None,
    )

    assert result.baseline_source == "task_spec_text"
    assert result.status == "ready"
    assert "task_spec_target_fallback" in _signal_codes(result)
