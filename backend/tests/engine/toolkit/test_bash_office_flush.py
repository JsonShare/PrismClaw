"""Bash 包装层的 OfficeCLI flush 与通用非零探测语义。"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from prismclaw.engine.toolkit.builtin.bash import BashTool
from prismclaw.engine.toolkit.registry.tool_runtime import ToolContext
from prismclaw.infra import runtime_root as runtime_root_mod
from prismclaw.schema.agent.data_types import TextBlock
from prismclaw.schema.services.env_types import CommandResult


class _CleanEnvRuntime:
    """Run the real executor initialization, then execute in a clean env."""

    def __init__(self, cwd: Path) -> None:
        self.cwd = cwd
        self.commands: list[str] = []

    async def bash(
        self,
        command: str,
        *,
        session_id: str = "",
        run_id: str = "",
        skill: object | None = None,
        multiple_skills: bool = False,
        requested_skill_ref: str | None = None,
        **_kwargs: object,
    ) -> CommandResult:
        from prismclaw.engine.runtime.agent.shell_env import build_bash_command
        from prismclaw.schema.services.bash_runtime import BashSkillSpec

        wrapped = build_bash_command(
            command,
            workspace_root=str(self.cwd),
            session_id=session_id,
            run_id=run_id,
            skill=BashSkillSpec.from_payload(skill),
            multiple_skills=multiple_skills,
            requested_skill_ref=requested_skill_ref,
        )
        self.commands.append(wrapped)
        proc = await asyncio.create_subprocess_exec(
            "/usr/bin/env",
            "-i",
            "PATH=/usr/local/bin:/usr/bin:/bin",
            "/bin/bash",
            "-o",
            "pipefail",
            "-c",
            wrapped,
            cwd=self.cwd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await proc.communicate()
        return CommandResult(
            exit_code=proc.returncode if proc.returncode is not None else -1,
            stdout=stdout.decode("utf-8", errors="replace"),
            stderr=stderr.decode("utf-8", errors="replace"),
        )


def test_clean_env_has_officecli_flush_and_grep_probe_still_works(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        runtime_root_mod,
        "resolve_runtime_root",
        lambda: tmp_path / "runtime",
    )
    monkeypatch.setenv("OFFICECLI_RESIDENT_FLUSH", "never")
    runtime = _CleanEnvRuntime(tmp_path)
    context = ToolContext(
        workspace_id="ws",
        workspace_path=tmp_path,
        runtime=runtime,
        request_id="run-with-'quote",
    )
    command = (
        'printf "run=%s flush=%s\\n" "$PRISMCLAW_REQUEST_ID" "$OFFICECLI_RESIDENT_FLUSH"; '
        "if grep -q definitely-no-match /dev/null; then exit 99; "
        "else printf 'grep-probe-ok\\n'; fi"
    )

    result = asyncio.run(
        BashTool().execute(
            {"command": command, "_call_id": "call-1"},
            context,
        )
    )

    assert not result.is_error
    assert len(runtime.commands) == 1
    wrapped = runtime.commands[0]
    assert "export OFFICECLI_RESIDENT_FLUSH=each" in wrapped
    assert "set -e" not in wrapped
    assert "set -o errexit" not in wrapped
    text = "".join(
        block.text for block in result.content if isinstance(block, TextBlock)
    )
    assert "run=run-with-'quote flush=each" in text
    assert "grep-probe-ok" in text
    assert "[exit_code=0]" in text


def test_session_dir_and_tool_results_survive_cd_to_workspace_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        runtime_root_mod,
        "resolve_runtime_root",
        lambda: tmp_path / "runtime",
    )
    session = tmp_path / "sessions" / "s-1"
    (session / "tool_results").mkdir(parents=True)
    (session / "tool_results" / "record-facts.json").write_text("{}")
    runtime = _CleanEnvRuntime(tmp_path)
    context = ToolContext(
        workspace_id="ws",
        workspace_path=tmp_path,
        session_id="s-1",
        runtime=runtime,
    )
    command = (
        'cd "$PRISMCLAW_WORKSPACE" && '
        'test "$PRISMCLAW_SESSION_DIR" = "$PRISMCLAW_WORKSPACE/sessions/s-1" && '
        'cat "$PRISMCLAW_TOOL_RESULTS_DIR/record-facts.json" && '
        'cd "$PRISMCLAW_SESSION_DIR" && pwd'
    )

    result = asyncio.run(
        BashTool().execute(
            {"command": command, "_call_id": "call-session"},
            context,
        )
    )

    text = "".join(block.text for block in result.content if isinstance(block, TextBlock))
    assert not result.is_error, text
    assert "{}" in text
    assert str(session) in text or "sessions/s-1" in text


def test_pipefail_preserves_upstream_status_without_output_parsing(
    tmp_path: Path,
) -> None:
    runtime = _CleanEnvRuntime(tmp_path)
    context = ToolContext(
        workspace_id="ws",
        workspace_path=tmp_path,
        runtime=runtime,
    )

    failed_pipe = asyncio.run(
        BashTool().execute(
            {
                "command": (
                    "(printf 'Batch complete: 0 succeeded, 1 failed, 1 total\\n'; exit 1) | head -1"
                ),
                "_call_id": "call-fail",
            },
            context,
        )
    )
    assert failed_pipe.is_error
    assert "[exit_code=1]" in "".join(
        block.text for block in failed_pipe.content if isinstance(block, TextBlock)
    )

    success_with_failed_text = asyncio.run(
        BashTool().execute(
            {
                "command": "printf 'Batch complete: 1 succeeded, 0 failed\\n1 failed\\n'",
                "_call_id": "call-text",
            },
            context,
        )
    )
    assert not success_with_failed_text.is_error

    conditional_probe = asyncio.run(
        BashTool().execute(
            {
                "command": "if grep -q absent /dev/null; then exit 9; else printf 'ok\\n'; fi",
                "_call_id": "call-probe",
            },
            context,
        )
    )
    assert not conditional_probe.is_error
