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

    async def bash(self, command: str, **_kwargs: object) -> CommandResult:
        self.command = command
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
    mkdir_segments = [
        line for line in runtime.command.splitlines() if line.startswith("mkdir -p")
    ]
    assert mkdir_segments
    for segment in mkdir_segments:
        assert str(global_runtime) not in segment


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
        'python3 -m pip --version'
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

    result = await executor.bash(
        f'touch "{marker}"', workspace_root=str(tmp_path)
    )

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
    assert _resolve_bash_skill(no_skill, None) is None

    pdf = SkillInvocationState(
        skill_name="pdf", is_active=True, identities=[SkillIdentity(name="pdf")]
    )
    pdf_ctx = _skill_context(tmp_path, entries, pdf)
    resolved = _resolve_bash_skill(pdf_ctx, None)
    assert resolved is not None
    assert resolved.ref == "pdf"
    assert resolved.dir == Path(first.manifest.file_path).parent

    record = SkillInvocationState(
        skill_name="record-html",
        is_active=True,
        identities=[SkillIdentity(name="record-html", expert_name="record-med")],
    )
    record_ctx = _skill_context(tmp_path, entries, record)
    switched = _resolve_bash_skill(record_ctx, None)
    assert switched is not None
    assert switched.dir == Path(second.manifest.file_path).parent

    multi = SkillInvocationState(
        skill_name="pdf, record-html",
        is_active=True,
        identities=[*pdf.identities, *record.identities],
    )
    multi_ctx = _skill_context(tmp_path, entries, multi)
    assert _resolve_bash_skill(multi_ctx, None) is None
    selected = _resolve_bash_skill(multi_ctx, "record-med:record-html")
    assert selected is not None
    assert selected.dir == Path(second.manifest.file_path).parent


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
        _parse_requirements({"requires": {"python": [
            {"package": "bs4", "import": "bs4"},
            {"package": "bs4", "import": "bs4"},
        ]}})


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
        'printf "REF=%s\\nDIR=%s\\nSKILL_DIR=%s\\nPIP_TARGET=%s\\nPYTHONPATH=%s\\n" '
        '"$PRISMCLAW_SKILL_REF" "$PRISMCLAW_SKILL_DIR" "$SKILL_DIR" '
        '"$PIP_TARGET" "$PYTHONPATH"; test -f "$SKILL_DIR/SKILL.md"'
    )

    result = await BashTool().execute({"command": command, "_call_id": "c1"}, context)

    text = "".join(getattr(block, "text", "") for block in result.content)
    assert not result.is_error, text
    skill_dir = Path(skill.manifest.file_path).parent
    cache = tmp_path / ".work" / "cache" / "projects" / "record-med__record-html"
    assert "REF=record-med:record-html" in text
    assert f"DIR={skill_dir}" in text
    assert f"SKILL_DIR={skill_dir}" in text
    assert f"PIP_TARGET={cache / 'site-packages'}" in text
    assert str(cache / "site-packages") in text
    assert (cache / "site-packages").is_dir()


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
        "s1",
    )
    assert "PRISMCLAW_TOOL_RESULTS_DIR" in hinted
    assert _session_path_hint("ls tool_results/record-facts.json", stderr, "s1") == ""
    assert _session_path_hint(
        'cd "$PRISMCLAW_WORKSPACE" && run_tool_results_helper',
        "run_tool_results_helper: command not found",
        "s1",
    ) == ""
    assert _session_path_hint(
        'cd "$PRISMCLAW_WORKSPACE" && ls tool_results/',
        "other permission denied",
        "s1",
    ) == ""
    correct_session_path = (
        'ls "$PRISMCLAW_WORKSPACE/sessions/s1/tool_results/record-facts.json"'
    )
    assert _session_path_hint(correct_session_path, stderr, "s1") == ""
    (tmp_path / "tool_results").mkdir()
    assert _session_path_hint(
        'cd "$PRISMCLAW_WORKSPACE" && ls tool_results/record-facts.json',
        stderr,
        "s1",
        tmp_path,
    ) == ""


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
            "command": (
                'cd "$PRISMCLAW_WORKSPACE" && '
                "cat tool_results/record-facts.json"
            ),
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
