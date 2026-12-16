from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from prismclaw.engine.compression.preservation import project_preservation_runtime
from prismclaw.engine.execution.capabilities.catalog import RuntimeCatalog, SkillCatalogEntry
from prismclaw.engine.execution.capabilities.view import derive_skill_view
from prismclaw.engine.experts.scope import Scope
from prismclaw.engine.runtime.agent.executor import RuntimeExecutor
from prismclaw.engine.runtime.in_process_client import InProcessRuntimeClient
from prismclaw.engine.toolkit.builtin.bash import BashTool, _resolve_bash_skill
from prismclaw.engine.toolkit.registry.tool_runtime import ToolContext
from prismclaw.schema.agent.domains import SkillSource
from prismclaw.schema.services.env_types import CommandResult
from prismclaw.schema.services.skills import SkillIdentity, SkillInvocationState, SkillManifest


class _RecordingRuntime:
    def __init__(self) -> None:
        self.command = ""
        self.kwargs: dict[str, object] = {}

    async def bash(self, command: str, **kwargs: object) -> CommandResult:
        self.command = command
        self.kwargs = kwargs
        return CommandResult(exit_code=0, stdout="", stderr="")


@pytest.mark.asyncio
async def test_bash_does_not_create_global_runtime_directories(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    global_runtime = tmp_path / "readonly-runtime"
    monkeypatch.setattr(
        "prismclaw.infra.runtime_root.resolve_runtime_root",
        lambda: global_runtime,
    )
    runtime = _RecordingRuntime()
    context = ToolContext(
        workspace_id="w",
        workspace_path=tmp_path,
        session_id="s1",
        runtime=runtime,
        active_skill_name="pdf",
    )

    result = await BashTool().execute({"command": "true", "_call_id": "c1"}, context)

    assert not result.is_error
    assert str(global_runtime) not in runtime.command
    assert ".work/cache/projects/_default/site-packages" not in runtime.command
    assert runtime.kwargs["skill"] is None
    assert runtime.kwargs["session_id"] == "s1"


def test_preservation_projection_syncs_active_skill_name() -> None:
    invocation = SkillInvocationState(
        skill_name="pdf",
        is_active=True,
        identities=[SkillIdentity(name="pdf")],
    )

    class _Dumpable:
        def model_dump(self, **_kwargs: object) -> dict[str, object]:
            return {}

    invoked_state = _Dumpable()
    snapshot = SimpleNamespace(
        system_prompt_sections=_Dumpable(),
        invoked_skill_state=invoked_state,
    )
    snapshot.invoked_skill_state.active_invocation = invocation
    snapshot.invoked_skill_state.model_dump = lambda **_kwargs: {
        "active_invocation": invocation.model_dump(mode="json"),
        "records": [],
    }
    tool_ctx = SimpleNamespace(active_skill_name=None)

    project_preservation_runtime(
        request=SimpleNamespace(),
        snapshot=snapshot,
        tool_ctx=tool_ctx,
    )

    assert tool_ctx.active_skill_name == "pdf"


def _assert_interpreter_identity(selected: str, python3: str, pip_line: str) -> None:
    import sys

    assert Path(selected).is_file()
    assert Path(python3).resolve() == Path(selected).resolve()
    version = f"{sys.version_info.major}.{sys.version_info.minor}"
    assert f"python {version}" in pip_line


@pytest.mark.asyncio
async def test_executor_uses_same_python_for_python3_and_pip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    executor = RuntimeExecutor(workspace_root=str(tmp_path))
    command = (
        'printf "PRISMCLAW_PYTHON=%s\\n" "$PRISMCLAW_PYTHON"; '
        'python3 -c "import sys; print(sys.executable)"; '
        "python3 -m pip --version"
    )

    result = await executor.bash(command, workspace_root=str(tmp_path))

    assert result["exit_code"] == 0, result["stderr"]
    lines = result["stdout"].splitlines()
    assert lines[0].startswith("PRISMCLAW_PYTHON=")
    selected = lines[0].split("=", 1)[1]
    _assert_interpreter_identity(selected, lines[1], lines[2])


@pytest.mark.asyncio
async def test_executor_rejects_invalid_configured_python_before_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    missing = tmp_path / "missing-python"
    monkeypatch.setenv("PRISMCLAW_PYTHON", str(missing))
    executor = RuntimeExecutor(workspace_root=str(tmp_path))
    marker = tmp_path / "should-not-exist"

    result = await executor.bash(f'touch "{marker}"', workspace_root=str(tmp_path))

    assert result["exit_code"] != 0
    assert "PRISMCLAW_PYTHON" in result["stderr"]
    assert not marker.exists()


def _skill_entry(
    tmp_path: Path,
    name: str,
    owner: str | None = None,
    python_requirements: list[dict[str, str]] | None = None,
) -> SkillCatalogEntry:
    skill_dir = tmp_path / "assets" / (owner or "project") / name
    skill_dir.mkdir(parents=True)
    skill_file = skill_dir / "SKILL.md"
    skill_file.write_text(f"# {name}", encoding="utf-8")
    return SkillCatalogEntry(
        name=name,
        description=name,
        location=str(skill_file),
        instructions="",
        expert_name=owner,
        manifest=SkillManifest(
            name=name,
            body="",
            source=SkillSource.BUNDLED,
            file_path=str(skill_file),
            requirements={"python": python_requirements or []},
        ),
    )


def _skill_context(
    tmp_path: Path, entries: tuple[SkillCatalogEntry, ...], active: SkillInvocationState | None
) -> ToolContext:
    catalog = RuntimeCatalog(skill_entries=entries)
    context = ToolContext(
        workspace_id="w",
        workspace_path=tmp_path,
        capability_catalog=catalog,
        session_scope=Scope(kind="expert", tool_owners=frozenset({"record-med"})),
    )
    context.skill_view = lambda: derive_skill_view(
        context.session_scope, catalog.list_skill_entries()
    )
    context.invoked_skill_state = {
        "active_invocation": active.model_dump(mode="json") if active else None,
        "records": [],
    }
    return context


def test_resolve_bash_skill_unique_switched_none_and_multi(tmp_path: Path) -> None:
    first = _skill_entry(tmp_path, "pdf")
    second = _skill_entry(tmp_path, "record-html", "record-med")
    entries = (first, second)

    no_skill = _skill_context(tmp_path, entries, None)
    assert _resolve_bash_skill(no_skill, None) == (None, False)

    pdf = SkillInvocationState(
        skill_name="pdf", is_active=True, identities=[SkillIdentity(name="pdf")]
    )
    pdf_ctx = _skill_context(tmp_path, entries, pdf)
    resolved = _resolve_bash_skill(pdf_ctx, None)
    assert resolved is not None
    assert resolved[0].ref == "pdf"
    assert resolved[0].source == "workspace"
    assert resolved[0].path == "assets/project/pdf/SKILL.md"

    record = SkillInvocationState(
        skill_name="record-html",
        is_active=True,
        identities=[SkillIdentity(name="record-html", expert_name="record-med")],
    )
    record_ctx = _skill_context(tmp_path, entries, record)
    switched = _resolve_bash_skill(record_ctx, None)
    assert switched[0].ref == "record-med:record-html"
    assert switched[0].path == "assets/record-med/record-html/SKILL.md"

    multi = SkillInvocationState(
        skill_name="pdf, record-html",
        is_active=True,
        identities=[*pdf.identities, *record.identities],
    )
    multi_ctx = _skill_context(tmp_path, entries, multi)
    assert _resolve_bash_skill(multi_ctx, None) == (None, True)
    selected = _resolve_bash_skill(multi_ctx, "record-med:record-html")
    assert selected[0] is not None
    assert selected[0].ref == "record-med:record-html"

    partial_ctx = _skill_context(tmp_path, (first,), multi)
    assert _resolve_bash_skill(partial_ctx, None) == (None, True)


def test_python_requirements_parse_package_and_import_name() -> None:
    from prismclaw.runtime.skills.parser import _parse_requirements

    parsed = _parse_requirements(
        {
            "requires": {
                "bins": ["python3"],
                "python": [
                    {"package": "beautifulsoup4", "import": "bs4"},
                    "openpyxl",
                ],
            }
        }
    )

    assert [(r.package, r.import_name) for r in parsed.python] == [
        ("beautifulsoup4", "bs4"),
        ("openpyxl", "openpyxl"),
    ]


@pytest.mark.parametrize(
    ("raw", "as_requires"),
    [
        ([{"package": "bs4"}], False),
        ([{"import": "bs4"}], False),
        ([42], False),
        ("beautifulsoup4", False),
        ({"package": "bs4", "import": "bs4", "unexpected": True}, False),
        ({"package": 42, "import": "bs4"}, False),
        ("not-a-map", True),
        ([], True),
        ("", True),
        ({}, False),
    ],
)
def test_python_requirements_reject_invalid_entries(raw: object, as_requires: bool) -> None:
    from prismclaw.runtime.skills.parser import _parse_requirements
    from prismclaw.schema.shared.exceptions import SkillParseError

    with pytest.raises(SkillParseError):
        meta = {"requires": raw} if as_requires else {"requires": {"python": raw}}
        _parse_requirements(meta)


def test_python_requirements_reject_duplicates() -> None:
    from prismclaw.runtime.skills.parser import _parse_requirements
    from prismclaw.schema.shared.exceptions import SkillParseError

    with pytest.raises(SkillParseError, match="重复"):
        _parse_requirements(
            {
                "requires": {
                    "python": [
                        {"package": "bs4", "import": "bs4"},
                        {"package": "bs4", "import": "bs4"},
                    ]
                }
            }
        )


def test_resolve_bash_skill_rejects_reference_outside_active_scope(tmp_path: Path) -> None:
    pdf = _skill_entry(tmp_path, "pdf")
    other = _skill_entry(tmp_path, "other", "other-expert")
    invocation = SkillInvocationState(
        skill_name="pdf", is_active=True, identities=[SkillIdentity(name="pdf")]
    )
    context = _skill_context(tmp_path, (pdf, other), invocation)

    with pytest.raises(ValueError, match="PRISMCLAW_SKILL_REF"):
        _resolve_bash_skill(context, "other-expert:other")


@pytest.mark.asyncio
async def test_bash_exports_skill_dir_and_writable_pip_target(tmp_path: Path) -> None:
    skill = _skill_entry(tmp_path, "record-html", "record-med")
    invocation = SkillInvocationState(
        skill_name="record-html",
        is_active=True,
        identities=[SkillIdentity(name="record-html", expert_name="record-med")],
    )
    context = _skill_context(tmp_path, (skill,), invocation)
    context.session_id = "s1"
    context.runtime = InProcessRuntimeClient(workspace_root=str(tmp_path))
    command = (
        'printf "REF=%s\\nDIR=%s\\nSKILL_DIR=%s\\nCACHE=%s\\nPIP_TARGET=%s\\nPYTHONPATH=%s\\n" '
        '"$PRISMCLAW_SKILL_REF" "$PRISMCLAW_SKILL_DIR" "$SKILL_DIR" '
        '"$PRISMCLAW_SKILL_CACHE" "$PIP_TARGET" "$PYTHONPATH"; '
        'test -f "$SKILL_DIR/SKILL.md" && test -d "$PRISMCLAW_SKILL_CACHE"'
    )

    result = await BashTool().execute({"command": command, "_call_id": "c1"}, context)

    text = "".join(getattr(block, "text", "") for block in result.content)
    assert not result.is_error, text
    skill_dir = Path(skill.manifest.file_path).parent
    cache = tmp_path / ".work" / "cache" / "projects" / "record-med__record-html"
    assert "REF=record-med:record-html" in text
    assert f"DIR={skill_dir}" in text
    assert f"SKILL_DIR={skill_dir}" in text
    assert f"CACHE={cache}" in text
    assert f"PIP_TARGET={cache / 'site-packages'}" in text
    assert str(cache / "site-packages") in text
    assert (cache / "site-packages").is_dir()


@pytest.mark.asyncio
async def test_bash_skill_payload_survives_http_transport(tmp_path: Path) -> None:
    import json
    from unittest.mock import AsyncMock, MagicMock

    from prismclaw.engine.runtime.client import WorkspaceRuntimeClient

    skill = _skill_entry(tmp_path, "record-html", "record-med")
    invocation = SkillInvocationState(
        skill_name="record-html",
        is_active=True,
        identities=[SkillIdentity(name="record-html", expert_name="record-med")],
    )
    client = WorkspaceRuntimeClient(agent_urls={"__default__": "http://agent:9001"})
    response = MagicMock()
    response.raise_for_status = MagicMock()
    response.json = MagicMock(return_value={"exit_code": 0, "stdout": "", "stderr": ""})
    http = MagicMock()
    http.is_closed = False
    http.post = AsyncMock(return_value=response)
    client._clients["http://agent:9001"] = http
    spec = _resolve_bash_skill(_skill_context(tmp_path, (skill,), invocation), None)[0]
    assert spec is not None

    await client.bash(
        "true",
        workspace_root=str(tmp_path),
        session_id="web:admin:s:abc",
        run_id="run-1",
        skill=spec,
        multiple_skills=True,
        requested_skill_ref="record-med:record-html",
    )
    body = json.loads(http.post.await_args.kwargs["content"])
    assert body["skill"] == spec.to_payload()
    assert body["multiple_skills"] is True
    assert body["requested_skill_ref"] == "record-med:record-html"
    assert body["run_id"] == "run-1"
    assert body["session_id"] == "web:admin:s:abc"


@pytest.mark.asyncio
async def test_http_bash_endpoint_forwards_skill_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi import Request

    monkeypatch.setenv("PRISMCLAW_SANDBOX_ENFORCE", "false")
    monkeypatch.setattr(
        "prismclaw.infra.deployment_checks.validate_officecli",
        lambda *_args, **_kwargs: None,
    )
    from prismclaw.engine.runtime.agent import server

    captured: dict[str, object] = {}

    async def fake_bash(command: str, **kwargs: object) -> dict[str, object]:
        captured.update(kwargs)
        return {"exit_code": 0, "stdout": "", "stderr": ""}

    monkeypatch.setattr(server.executor, "bash", fake_bash)
    payload = {
        "command": "true",
        "skill": {"ref": "pdf"},
        "multiple_skills": True,
        "requested_skill_ref": "pdf",
        "session_id": "s1",
        "run_id": "run-1",
    }
    request = Request({"type": "http", "method": "POST", "path": "/bash", "headers": []})
    request._json = payload  # type: ignore[attr-defined]

    await server.exec_bash(request)

    assert captured["skill"] == {"ref": "pdf"}
    assert captured["multiple_skills"] is True
    assert captured["requested_skill_ref"] == "pdf"
    assert captured["run_id"] == "run-1"


@pytest.mark.asyncio
async def test_bwrap_shell_uses_workspace_view_and_preserves_pythonpath(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from prismclaw.engine.runtime.agent.shell_env import build_bash_command
    from prismclaw.schema.services.bash_runtime import BashSkillSpec

    monkeypatch.setenv("PYTHONPATH", "/image/backend/src")
    skill_dir = tmp_path / ".work" / "state" / "skills" / "pdf"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("# pdf", encoding="utf-8")
    spec = BashSkillSpec(
        ref="pdf",
        slug="pdf",
        source="workspace",
        path=".work/state/skills/pdf/SKILL.md",
    )

    command = build_bash_command(
        'printf "%s|%s|%s\\n" "$PWD" "$SKILL_DIR" "$PYTHONPATH"',
        workspace_root=str(tmp_path),
        session_id="web:admin:s:abc",
        run_id="run-1",
        skill=spec,
        workspace_view="/workspace",
    )

    assert "export PRISMCLAW_WORKSPACE=/workspace\n" in command
    assert 'cd "$PRISMCLAW_WORKSPACE/sessions/web-admin-s-abc"' in command
    assert "SKILL_DIR=$PRISMCLAW_SKILL_DIR" in command
    assert 'export PRISMCLAW_SKILL_DIR="$PRISMCLAW_WORKSPACE"/.work/state/skills/pdf' in command
    assert str(tmp_path) not in command
    assert "export PYTHONPATH=" in command
    assert "${PYTHONPATH:+:$PYTHONPATH}" in command
    mkdir_line = next(line for line in command.splitlines() if line.startswith("mkdir -p"))
    assert '"$PRISMCLAW_WORKSPACE/sessions/web-admin-s-abc/outbox"' in mkdir_line
    assert not (tmp_path / "sessions").exists()


@pytest.mark.asyncio
async def test_all_shell_paths_expand_to_real_writable_directories(tmp_path: Path) -> None:
    executor = RuntimeExecutor(workspace_root=str(tmp_path))
    session_id = "web:admin:s:with:colon"

    result = await executor.bash(
        'for d in "$PRISMCLAW_SESSION_DIR" "$PRISMCLAW_TMP_DIR" '
        '"$PRISMCLAW_OUTBOX_DIR" "$PRISMCLAW_UPLOADS_DIR" '
        '"$PRISMCLAW_CONTEXT_BLOCKS_DIR" "$PRISMCLAW_TOOL_RESULTS_DIR" '
        '"$PRISMCLAW_SKILL_CACHE" "$PIP_TARGET"; do '
        'test -d "$d" || { printf "MISSING=%s\\n" "$d"; exit 1; }; done; '
        'printf "CACHE=%s\\nREQUEST=%s" "$PRISMCLAW_SKILL_CACHE" "$PRISMCLAW_REQUEST_ID"',
        workspace_root=str(tmp_path),
        session_id=session_id,
        run_id="run-with-'quote",
    )

    expected_session = tmp_path / "sessions" / "web-admin-s-with-colon"
    assert result["exit_code"] == 0, result["stderr"]
    assert f"CACHE={tmp_path / '.work/cache/projects/_default'}" in result["stdout"]
    assert "REQUEST=run-with-'quote" in result["stdout"]
    assert (expected_session / "context_blocks" / "images").is_dir()
    assert (expected_session / ".work" / "cache" / "ocr").is_dir()


@pytest.mark.asyncio
async def test_executor_rejects_skill_symlink_escape(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside_skill = outside / "pdf"
    outside_skill.mkdir(parents=True)
    (outside_skill / "SKILL.md").write_text("# outside", encoding="utf-8")
    workspace = tmp_path / "ws"
    link_parent = workspace / ".work" / "state" / "skills"
    link_parent.mkdir(parents=True)
    (link_parent / "pdf").symlink_to(outside_skill, target_is_directory=True)
    from prismclaw.schema.services.bash_runtime import BashSkillSpec

    spec = BashSkillSpec(
        ref="pdf",
        slug="pdf",
        source="workspace",
        path=".work/state/skills/pdf/SKILL.md",
    )

    result = await RuntimeExecutor(workspace_root=str(workspace)).bash(
        "true", workspace_root=str(workspace), skill=spec.to_payload()
    )

    assert result["exit_code"] == 127
    assert "越出执行端可见根" in result["stderr"]


@pytest.mark.asyncio
async def test_bash_creates_missing_request_root_before_spawn(tmp_path: Path) -> None:
    workspace = tmp_path / "first-use" / "ws"
    result = await RuntimeExecutor(workspace_root=str(tmp_path)).bash(
        "printf ok", workspace_root=str(workspace), session_id="s1"
    )

    assert result["exit_code"] == 0, result["stderr"]
    assert result["stdout"] == "ok"
    assert (workspace / "sessions" / "s1" / "outbox").is_dir()


@pytest.mark.asyncio
async def test_headless_bash_output_dirs_exist(tmp_path: Path) -> None:
    executor = RuntimeExecutor(workspace_root=str(tmp_path))

    result = await executor.bash(
        'test -d "$PRISMCLAW_OUTBOX_DIR" && test -d "$PRISMCLAW_TOOL_RESULTS_DIR" && '
        'test -d "$PRISMCLAW_TMP_DIR" && printf "%s" "$PRISMCLAW_SESSION_DIR"',
        workspace_root=str(tmp_path),
    )

    assert result["exit_code"] == 0, result["stderr"]
    assert result["stdout"] == str(tmp_path / ".work" / "run" / "tmp")


@pytest.mark.asyncio
async def test_missing_python_requirement_warns_with_exact_interpreter(
    tmp_path: Path,
) -> None:
    skill = _skill_entry(
        tmp_path,
        "record-html",
        "record-med",
        python_requirements=[
            {"package": "definitely-missing-pkg", "import_name": "definitely_missing_module"}
        ],
    )
    invocation = SkillInvocationState(
        skill_name="record-html",
        is_active=True,
        identities=[SkillIdentity(name="record-html", expert_name="record-med")],
    )
    context = _skill_context(tmp_path, (skill,), invocation)
    context.session_id = "s1"
    context.runtime = InProcessRuntimeClient(workspace_root=str(tmp_path))

    result = await BashTool().execute({"command": "true", "_call_id": "c1"}, context)

    text = "".join(getattr(block, "text", "") for block in result.content)
    assert not result.is_error, text
    assert "definitely_missing_module" in text
    assert "PRISMCLAW_PYTHON" in text
    assert "definitely-missing-pkg" in text


@pytest.mark.asyncio
async def test_existing_bs4_requirement_passes_without_missing_warning(tmp_path: Path) -> None:
    skill = _skill_entry(
        tmp_path,
        "record-html",
        "record-med",
        python_requirements=[{"package": "beautifulsoup4", "import_name": "bs4"}],
    )
    invocation = SkillInvocationState(
        skill_name="record-html",
        is_active=True,
        identities=[SkillIdentity(name="record-html", expert_name="record-med")],
    )
    context = _skill_context(tmp_path, (skill,), invocation)
    context.session_id = "s1"
    context.runtime = InProcessRuntimeClient(workspace_root=str(tmp_path))

    result = await BashTool().execute({"command": "true", "_call_id": "c1"}, context)

    text = "".join(getattr(block, "text", "") for block in result.content)
    assert not result.is_error, text
    assert "缺少 Python 模块" not in text


def test_session_path_hint_only_for_workspace_root_mixups(tmp_path: Path) -> None:
    from prismclaw.engine.toolkit.builtin.bash import _session_path_hint

    stderr = "ls: cannot access 'tool_results/record-facts.json': No such file or directory"
    hinted = _session_path_hint(
        'cd "$PRISMCLAW_WORKSPACE" && ls tool_results/record-facts.json',
        stderr,
        tmp_path,
    )
    assert "PRISMCLAW_TOOL_RESULTS_DIR" in hinted
    assert _session_path_hint("ls tool_results/record-facts.json", stderr, tmp_path) == ""
    assert (
        _session_path_hint(
            'cd "$PRISMCLAW_WORKSPACE" && run_tool_results_helper',
            "run_tool_results_helper: command not found",
            tmp_path,
        )
        == ""
    )
    assert (
        _session_path_hint(
            'cd "$PRISMCLAW_WORKSPACE" && ls tool_results/',
            "other permission denied",
            tmp_path,
        )
        == ""
    )
    correct_session_path = 'ls "$PRISMCLAW_WORKSPACE/sessions/s1/tool_results/record-facts.json"'
    assert _session_path_hint(correct_session_path, stderr, tmp_path) == ""
    (tmp_path / "tool_results").mkdir()
    assert (
        _session_path_hint(
            'cd "$PRISMCLAW_WORKSPACE" && ls tool_results/record-facts.json',
            stderr,
            tmp_path,
        )
        == ""
    )


@pytest.mark.asyncio
async def test_workspace_mixup_then_session_variable_finds_facts(tmp_path: Path) -> None:
    session = tmp_path / "sessions" / "s1"
    facts = session / "tool_results" / "record-facts.json"
    facts.parent.mkdir(parents=True)
    facts.write_text("{}", encoding="utf-8")
    context = ToolContext(
        workspace_id="w",
        workspace_path=tmp_path,
        session_id="s1",
        runtime=InProcessRuntimeClient(workspace_root=str(tmp_path)),
    )

    wrong = await BashTool().execute(
        {
            "command": ('cd "$PRISMCLAW_WORKSPACE" && cat tool_results/record-facts.json'),
            "_call_id": "wrong",
        },
        context,
    )
    wrong_text = "".join(getattr(block, "text", "") for block in wrong.content)
    assert wrong.is_error
    assert "PRISMCLAW_TOOL_RESULTS_DIR" in wrong_text

    right = await BashTool().execute(
        {
            "command": 'cat "$PRISMCLAW_TOOL_RESULTS_DIR/record-facts.json"',
            "_call_id": "right",
        },
        context,
    )
    right_text = "".join(getattr(block, "text", "") for block in right.content)
    assert not right.is_error, right_text
    assert "{}" in right_text


@pytest.mark.asyncio
async def test_background_ampersand_does_not_background_environment_init(tmp_path: Path) -> None:
    context = ToolContext(
        workspace_id="w",
        workspace_path=tmp_path,
        session_id="s1",
        runtime=InProcessRuntimeClient(workspace_root=str(tmp_path)),
    )
    command = (
        "sleep 0.05 & "
        'printf "PWD=%s\\nWORKSPACE=%s\\nPIP_TARGET=%s\\n" '
        '"$PWD" "$PRISMCLAW_WORKSPACE" "$PIP_TARGET"; wait'
    )

    result = await BashTool().execute({"command": command, "_call_id": "bg"}, context)

    text = "".join(getattr(block, "text", "") for block in result.content)
    assert not result.is_error, text
    assert f"PWD={tmp_path / 'sessions' / 's1'}" in text
    assert f"WORKSPACE={tmp_path}" in text
    assert ".work/cache/projects/_default/site-packages" in text


@pytest.mark.asyncio
async def test_failed_dependency_mkdir_stops_semicolon_following_command(tmp_path: Path) -> None:
    blocker = tmp_path / ".work" / "cache" / "projects" / "_default" / "site-packages"
    blocker.parent.mkdir(parents=True)
    blocker.write_text("not a directory", encoding="utf-8")
    marker = tmp_path / "must-not-exist"
    context = ToolContext(
        workspace_id="w",
        workspace_path=tmp_path,
        session_id="s1",
        runtime=InProcessRuntimeClient(workspace_root=str(tmp_path)),
    )

    result = await BashTool().execute(
        {"command": f"true; touch {marker}", "_call_id": "mkdir-fail"},
        context,
    )

    text = "".join(getattr(block, "text", "") for block in result.content)
    assert result.is_error
    assert "会话/依赖目录创建失败" in text
    assert not marker.exists()


def test_python_requirement_probe_caches_success_after_stamp_write(tmp_path: Path) -> None:
    import os
    import subprocess
    import sys

    from prismclaw.runtime.skills.python_dependencies import _PROBE

    target = tmp_path / "site-packages"
    target.mkdir()
    code = _PROBE
    env = {
        **os.environ,
        "PIP_TARGET": str(target),
        "PRISMCLAW_SKILL_REF": "s",
        "PRISMCLAW_SKILL_REQUIREMENTS": '[{"package":"beautifulsoup4","import":"bs4"}]',
    }
    audit = (
        "import importlib.util\n"
        "original = importlib.util.find_spec\n"
        "calls = []\n"
        "def counted(name, *args, **kwargs):\n"
        "    calls.append(name)\n"
        "    return original(name, *args, **kwargs)\n"
        "importlib.util.find_spec = counted\n"
        "try:\n"
        + "\n".join("    " + line for line in code.splitlines())
        + "\nexcept SystemExit:\n    pass\n"
        "print('FIND_SPEC_CALLS', calls.count('bs4'))\n"
    )
    first = subprocess.run(
        [sys.executable, "-c", audit], env=env, capture_output=True, text=True, check=False
    )
    second = subprocess.run(
        [sys.executable, "-c", audit], env=env, capture_output=True, text=True, check=False
    )
    assert first.returncode == 0, first.stderr
    assert second.returncode == 0, second.stderr
    assert "FIND_SPEC_CALLS 1" in first.stdout, first.stdout
    assert "FIND_SPEC_CALLS 0" in second.stdout, second.stdout
