"""Build the runtime-local environment prefix for every bash call.

All filesystem paths are resolved by the execution end. The app only sends a
validated assets-relative skill descriptor, so local development, HTTP runtime
and bwrap do not exchange host-specific absolute paths.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from shlex import quote

from prismclaw.infra.runtime_root import resolve_runtime_root
from prismclaw.infra.workspace_paths import SESSION_SUBDIRS, session_dir_in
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
    from prismclaw.runtime.skills.python_dependencies import python_requirement_probe

    return python_requirement_probe(skill.python).rstrip("; ")


def build_bash_command(
    user_command: str,
    *,
    workspace_root: str,
    session_id: str,
    request_id: str,
    skill: BashSkillSpec | None,
    multiple_skills: bool = False,
    requested_skill_ref: str | None = None,
) -> str:
    """Prepend fail-closed initialization, then the untouched user command."""
    root = Path(workspace_root)
    session_dir = session_dir_in(root, session_id) if session_id else root / ".work" / "run" / "tmp"
    cache_slug = skill.slug if skill is not None else "_default"
    cache = f"$PRISMCLAW_WORKSPACE/.work/cache/projects/{cache_slug}"
    writable_py = f"{cache}/site-packages"
    writable_node = f"{cache}/node_modules"
    global_root = resolve_runtime_root()
    global_skill = f"{global_root}/skills/{cache_slug}"
    global_py = f"{global_skill}/site-packages"
    global_node = f"{global_skill}/node_modules"

    lines = [
        *_python_prefix(),
        f"export PRISMCLAW_WORKSPACE={quote(str(root))}",
        f"export PRISMCLAW_REQUEST_ID={quote(request_id)}",
    ]
    if session_id:
        lines.extend([
            f"mkdir -p {quote(str(session_dir))} || exit 1",
            f"cd {quote(str(session_dir))} || exit 1",
        ])
    lines.append('export PRISMCLAW_SESSION_DIR="$PWD"')
    mkdir_dirs = [session_dir / sub for sub in SESSION_SUBDIRS] if session_id else [session_dir]
    mkdir_dirs.extend([Path(cache.replace("$PRISMCLAW_WORKSPACE", str(root))), Path(writable_py.replace("$PRISMCLAW_WORKSPACE", str(root))), Path(writable_node.replace("$PRISMCLAW_WORKSPACE", str(root)))])
    quoted_dirs = " ".join(quote(str(path)) for path in mkdir_dirs)
    lines.append(
        f"mkdir -p {quoted_dirs} || "
        "{ echo 'PRISMCLAW 会话/依赖目录创建失败' >&2; exit 1; }"
    )

    if session_id:
        pwd = '"$PWD"'
        paths = {
            "PRISMCLAW_TMP_DIR": f"{pwd}/.work/tmp",
            "PRISMCLAW_OUTBOX_DIR": f"{pwd}/outbox",
            "PRISMCLAW_UPLOADS_DIR": f"{pwd}/inbox",
            "PRISMCLAW_CONTEXT_BLOCKS_DIR": f"{pwd}/context_blocks",
            "PRISMCLAW_TOOL_RESULTS_DIR": f"{pwd}/tool_results",
        }
    else:
        safe = quote(str(session_dir))
        paths = {key: safe for key in (
            "PRISMCLAW_TMP_DIR", "PRISMCLAW_OUTBOX_DIR", "PRISMCLAW_UPLOADS_DIR",
            "PRISMCLAW_CONTEXT_BLOCKS_DIR", "PRISMCLAW_TOOL_RESULTS_DIR",
        )}
    for key, value in paths.items():
        lines.append(f"export {key}={value}")

    skill_ref = skill.ref if skill is not None else ""
    skill_dir = ""
    if skill is not None:
        candidate = (_assets_root() / skill.assets_rel).parent
        if not (candidate / "SKILL.md").is_file():
            raise ValueError(f"技能目录在执行端不可见：{skill.ref}")
        skill_dir = str(candidate.resolve())
    lines.extend([
        f"export PRISMCLAW_SKILL_CACHE={quote(cache)}",
        f"export PRISMCLAW_SKILL_REF={quote(skill_ref)}",
        f"export PRISMCLAW_SKILL_DIR={quote(skill_dir)}",
        f"export SKILL_DIR={quote(skill_dir)}",
        f"export PRISMCLAW_RUNTIME_ROOT={quote(str(global_root))}",
        f"export PRISMCLAW_SKILL_RUNTIME={quote(global_skill)}",
        f"export PIP_TARGET={quote(writable_py)}",
        f"export PYTHONPATH={quote(writable_py)}:{quote(global_py)}${{PYTHONPATH:+:$PYTHONPATH}}",
        f"export NODE_PATH={quote(writable_node)}:{quote(global_node)}${{NODE_PATH:+:$NODE_PATH}}",
        "export OFFICECLI_RESIDENT_FLUSH=each",
    ])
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
