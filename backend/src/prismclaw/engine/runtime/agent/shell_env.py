"""Build the runtime-local environment prefix for every bash call.

The app sends only a validated, host-independent skill descriptor. The
execution end creates writable directories in its own filesystem and resolves
skill/global-runtime paths before generating shell statements. In bwrap the
request workspace is mounted at ``/workspace``; read-only assets and the global
runtime keep their absolute paths.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from shlex import quote

from prismclaw.infra.runtime_root import resolve_runtime_root
from prismclaw.infra.workspace_paths import SESSION_SUBDIRS, session_dir_name
from prismclaw.schema.services.bash_runtime import BashSkillSpec


def _assets_root() -> Path:
    from prismclaw.engine.security.sandbox.roots import runtime_readonly_roots

    roots = runtime_readonly_roots()
    return roots[0] if roots else Path.home() / ".prismclaw" / "assets"


def _python_prefix() -> list[str]:
    raw = os.environ.get("PRISMCLAW_PYTHON", "").strip() or sys.executable
    python_bin = Path(raw).expanduser()
    return [
        f"export PRISMCLAW_PYTHON={quote(str(python_bin))}",
        f'export PATH={quote(str(python_bin.parent))}:"${{PATH:-/usr/local/bin:/usr/bin:/bin}}"',
        'if [ ! -x "$PRISMCLAW_PYTHON" ]; then '
        'echo "PRISMCLAW_PYTHON 不存在或不可执行：$PRISMCLAW_PYTHON" >&2; exit 127; fi',
    ]


def _dependency_probe(skill: BashSkillSpec | None) -> str:
    if skill is None or not skill.python:
        return ""
    from prismclaw.engine.runtime.agent.python_dependencies import python_requirement_probe

    return python_requirement_probe(skill.python).rstrip("; ")


def build_bash_command(
    user_command: str,
    *,
    workspace_root: str,
    session_id: str,
    run_id: str,
    skill: BashSkillSpec | None,
    multiple_skills: bool = False,
    requested_skill_ref: str | None = None,
    workspace_view: str | None = None,
) -> str:
    """Prepare writable directories and prefix the untouched user command."""
    root = Path(workspace_root)
    workspace_view = workspace_view or str(root)
    relative_session = (
        Path("sessions") / session_dir_name(session_id) if session_id else Path(".work/run/tmp")
    )
    cache_slug = skill.slug if skill is not None else "_default"
    cache_relative = Path(".work/cache/projects") / cache_slug
    global_root = resolve_runtime_root()
    global_skill = global_root / "skills" / cache_slug

    session_expr = f"$PRISMCLAW_WORKSPACE/{relative_session.as_posix()}"
    session_dirs = [session_expr]
    if session_id:
        session_dirs.extend(f"{session_expr}/{sub}" for sub in SESSION_SUBDIRS)
    session_dirs.extend(
        (
            f"$PRISMCLAW_WORKSPACE/{cache_relative.as_posix()}/site-packages",
            f"$PRISMCLAW_WORKSPACE/{cache_relative.as_posix()}/node_modules",
        )
    )
    quoted_session_dirs = " ".join(f'"{path}"' for path in session_dirs)

    lines = [
        *_python_prefix(),
        f"export PRISMCLAW_WORKSPACE={quote(workspace_view)}",
        f"export PRISMCLAW_REQUEST_ID={quote(run_id)}",
        f"mkdir -p {quoted_session_dirs} || "
        "{ echo 'PRISMCLAW 会话/依赖目录创建失败' >&2; exit 1; }",
        f'cd "{session_expr}" || exit 1',
        'export PRISMCLAW_SESSION_DIR="$PWD"',
    ]
    paths = {
        key: ("$PWD" if not session_id else f"$PWD/{subdir}")
        for key, subdir in (
            ("PRISMCLAW_TMP_DIR", ".work/tmp"),
            ("PRISMCLAW_OUTBOX_DIR", "outbox"),
            ("PRISMCLAW_UPLOADS_DIR", "inbox"),
            ("PRISMCLAW_CONTEXT_BLOCKS_DIR", "context_blocks"),
            ("PRISMCLAW_TOOL_RESULTS_DIR", "tool_results"),
        )
    }
    for key, value in paths.items():
        lines.append(f"export {key}={value}")

    if skill is not None:
        if skill.source == "workspace":
            relative_dir = Path(skill.path).parent.as_posix()
            resolved_root = root.resolve()
            skill_file = (resolved_root / skill.path).resolve()
            try:
                skill_file.relative_to(resolved_root)
            except ValueError as exc:
                raise ValueError(f"技能路径越出执行端可见根：{skill.ref}") from exc
            if not skill_file.is_file():
                raise ValueError(f"技能目录在执行端不可见：{skill.ref}")
            if workspace_view != str(root):
                skill_view = f'"$PRISMCLAW_WORKSPACE"/{quote(relative_dir)}'
            else:
                skill_view = quote(str(root / relative_dir))
        else:
            source_root = _assets_root().resolve()
            skill_file = (source_root / skill.path).resolve()
            try:
                skill_file.relative_to(source_root)
            except ValueError as exc:
                raise ValueError(f"技能路径越出执行端可见根：{skill.ref}") from exc
            if not skill_file.is_file():
                raise ValueError(f"技能目录在执行端不可见：{skill.ref}")
            skill_view = quote(str(skill_file.parent))
        lines.append(f"export PRISMCLAW_SKILL_DIR={skill_view}")
        lines.append("export SKILL_DIR=$PRISMCLAW_SKILL_DIR")
    else:
        lines.extend(("export PRISMCLAW_SKILL_DIR=''", "export SKILL_DIR=''"))

    cache_expr = f"$PRISMCLAW_WORKSPACE/{cache_relative.as_posix()}"
    global_py = [global_skill / "site-packages"]
    global_node = [global_skill / "node_modules"]
    if cache_slug != "_default":
        # Existing shared installs live in _default. Keep them readable after
        # per-skill writable targets were introduced; never write here.
        global_py.append(global_root / "skills" / "_default" / "site-packages")
        global_node.append(global_root / "skills" / "_default" / "node_modules")
    quoted_py = ":".join(quote(str(path)) for path in global_py)
    quoted_node = ":".join(quote(str(path)) for path in global_node)
    lines.extend(
        [
            f'export PRISMCLAW_SKILL_CACHE="{cache_expr}"',
            f"export PRISMCLAW_SKILL_REF={quote(skill.ref if skill is not None else '')}",
            f"export PRISMCLAW_RUNTIME_ROOT={quote(str(global_root))}",
            f"export PRISMCLAW_SKILL_RUNTIME={quote(str(global_skill))}",
            f'export PIP_TARGET="{cache_expr}/site-packages"',
            f'export PYTHONPATH="{cache_expr}/site-packages":{quoted_py}'
            "${PYTHONPATH:+:$PYTHONPATH}",
            f'export NODE_PATH="{cache_expr}/node_modules":{quoted_node}'
            "${NODE_PATH:+:$NODE_PATH}",
            "export OFFICECLI_RESIDENT_FLUSH=each",
        ]
    )
    if skill is None and requested_skill_ref:
        lines.append(
            "echo 'PRISMCLAW_SKILL_REF 未能解析为当前活动技能；"
            "SKILL_DIR/PIP_TARGET 使用 _default。' >&2"
        )
    elif skill is None and multiple_skills:
        lines.append(
            "echo '[prismclaw] 当前激活多个技能，未猜测 SKILL_DIR；"
            "请在 bash 参数 skill_ref 中指定 expert:name。' >&2"
        )
    probe = _dependency_probe(skill)
    if probe:
        lines.append(probe)
    return "\n".join(lines) + "\n" + user_command
