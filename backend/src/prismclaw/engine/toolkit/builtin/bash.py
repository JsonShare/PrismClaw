from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from prismclaw.engine.toolkit.builtin.file_helpers import (
    BASH_DEFAULT_TIMEOUT_SECONDS,
    _require_runtime,
    _ws_kind,
    _ws_root,
)
from prismclaw.engine.toolkit.registry.tool_runtime import ToolContext, error_result, text_result
from prismclaw.schema.agent.task_runtime import BackgroundJobState
from prismclaw.schema.content.content_types import ToolResult
from prismclaw.schema.content.workspace import SandboxTier
from prismclaw.schema.services.bash_runtime import BashSkillSpec
from prismclaw.schema.services.env_types import CommandResult
from prismclaw.schema.services.skills import SkillInvocationState


def _session_path_hint(command: str, stderr: str, workspace_root: str | Path) -> str:
    """Explain a proven workspace/session path mix-up without rewriting commands."""
    if not any(marker in stderr for marker in ("No such file or directory", "cannot access")):
        return ""
    switched_to_workspace = bool(
        re.search(r'cd\s+"?\$PRISMCLAW_WORKSPACE"?(?:\s|&&|;|\n|$)', command)
    )
    session_dirs = ("tool_results", "outbox", "inbox")
    referenced = [name for name in session_dirs if f"{name}/" in command]
    explicit_workspace_path = any(
        f"$PRISMCLAW_WORKSPACE/{name}/" in command for name in session_dirs
    )
    if not ((switched_to_workspace and referenced) or explicit_workspace_path):
        return ""
    # A missing file inside a legitimate workspace-root directory is not the
    # same defect as addressing a session directory from the wrong cwd.
    try:
        if referenced and all((Path(workspace_root) / name).is_dir() for name in referenced):
            return ""
    except OSError:
        pass
    return (
        "\n[prismclaw 路径提示] `$PRISMCLAW_WORKSPACE` 是工作区根，"
        "而 tool_results/outbox/inbox 属于当前会话。"
        "请改用 `$PRISMCLAW_TOOL_RESULTS_DIR`、`$PRISMCLAW_OUTBOX_DIR`、"
        "`$PRISMCLAW_UPLOADS_DIR`，或先执行 "
        '`cd "$PRISMCLAW_SESSION_DIR"`；不要在 workspace 根新建同名目录。'
    )


def _active_invocation(context: ToolContext) -> SkillInvocationState | None:
    from prismclaw.engine.execution.skills.runtime_state import coerce_active_invocation

    return coerce_active_invocation(getattr(context, "invoked_skill_state", None))


def _skill_location(context: ToolContext, skill_file: str | Path) -> tuple[str, str]:
    """Return a host-independent ``(source, relative SKILL.md path)`` tuple."""
    from prismclaw.engine.security.sandbox.roots import runtime_readonly_roots

    path = Path(skill_file).expanduser().resolve()
    workspace = Path(context.workspace_path).expanduser().resolve()
    try:
        relative = path.relative_to(workspace)
    except ValueError:
        pass
    else:
        return "workspace", relative.as_posix()

    assets_roots = (Path.home() / ".prismclaw" / "assets", *runtime_readonly_roots())
    for root in dict.fromkeys(assets_roots):
        try:
            relative = path.relative_to(root)
        except (OSError, ValueError):
            continue
        if relative.parts and relative.parts[0] in {"skills", "experts"}:
            return "assets", relative.as_posix()
    raise ValueError("技能文件不在当前 workspace 或只读 assets 根下")


def _resolve_bash_skill(
    context: ToolContext, requested_ref: str | None
) -> tuple[BashSkillSpec | None, bool]:
    """Resolve one active skill; never read its host filesystem in the app."""
    from prismclaw.schema.services.skills import qualified_id

    invocation = _active_invocation(context)
    if invocation is None or not invocation.is_active or not invocation.identities:
        return None, False
    view = context.skill_view()
    requested = (requested_ref or "").strip()
    candidates: list[BashSkillSpec] = []
    seen: set[tuple[str, str | None]] = set()
    for identity in invocation.identities:
        key = (identity.name, identity.expert_name)
        if key in seen:
            continue
        seen.add(key)
        qid = qualified_id(identity.expert_name, identity.name)
        if requested and requested not in {identity.name, qid}:
            continue
        manifest = view.surface.by_qualified_id.get(qid)
        if manifest is None and identity.expert_name is None:
            manifest = view.surface.by_name.get(identity.name)
        if manifest is None or not manifest.file_path:
            continue
        try:
            source, relative_path = _skill_location(context, manifest.file_path)
        except (OSError, ValueError):
            continue
        raw = f"{identity.expert_name}__{identity.name}" if identity.expert_name else identity.name
        slug = re.sub(r"[^\w.\-]", "_", raw)[:96] or "_default"
        candidates.append(
            BashSkillSpec(
                ref=qid,
                slug=slug,
                source=source,
                path=relative_path,
                python=tuple(manifest.requirements.python),
            )
        )
    multiple = len(seen) > 1 and not requested
    if multiple:
        return None, True
    if requested and len(candidates) != 1:
        raise ValueError(
            f"PRISMCLAW_SKILL_REF={requested!r} 不是当前活动且可见的唯一技能；"
            "请使用当前已激活技能的名称或 expert:name"
        )
    if len(candidates) == 1:
        return candidates[0], multiple
    return None, multiple


def _bash_description() -> str:
    return (
        "Execute a bash command, return stdout+stderr with exit_code.\n"
        "\n"
        "**Shell model** (do not assume otherwise):\n"
        "  • Each call spawns a fresh `bash -c`. State does NOT persist.\n"
        "  • CWD starts at the current session root; use "
        '`cd "$PRISMCLAW_SESSION_DIR"` after visiting the workspace root.\n'
        "  • `$PRISMCLAW_WORKSPACE` is the workspace root, NOT the session root. "
        "Use `$PRISMCLAW_TOOL_RESULTS_DIR`, `$PRISMCLAW_OUTBOX_DIR` and "
        "`$PRISMCLAW_UPLOADS_DIR` for session files; `tool_results/`, `outbox/` "
        "and `inbox/` are not workspace-root directories.\n"
        "  • `$SKILL_DIR` is the active skill directory. `$PRISMCLAW_PYTHON`, "
        "`python3`, `pip` and `PIP_TARGET` belong to the same runtime environment.\n"
        "\n"
        "**Reading archived context blocks**:\n"
        "  cat $PRISMCLAW_CONTEXT_BLOCKS_DIR/cb_xxx.txt\n"
        "\n"
        "**Output format**: [stdout]... [stderr]... [exit_code=N]. "
        "Non-zero exit = tool error — read stderr before retrying.\n"
        "Do not hardcode `/home/...` or `$HOME/...` paths, use interactive "
        "commands, or assume system Python is the project environment."
    )


def _bash_parameters() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "command": {
                "type": "string",
                "description": (
                    "Shell command to execute. Use `&&` to chain steps. "
                    "Relative paths resolve to the session root."
                ),
            },
            "description": {
                "type": "string",
                "description": "1-sentence explanation shown in the execution trace.",
            },
            "skill_ref": {
                "type": "string",
                "description": (
                    "Optional active skill name or expert:name used to disambiguate "
                    "SKILL_DIR/PIP_TARGET when multiple skills are active."
                ),
            },
            "blocking_budget_ms": {
                "type": "number",
                "description": ("How long to wait before detaching (max 15000ms, default 15000)."),
            },
            "timeout_seconds": {
                "type": "number",
                "description": "Hard kill timeout in seconds (default 120).",
            },
        },
        "required": ["command"],
    }


class BashTool:
    name = "bash"
    description = _bash_description()
    parameters: dict[str, Any] = _bash_parameters()
    side_effect = True
    tool_class = "write"
    effect_class = "unknown_effect"
    is_concurrency_safe = False
    timeout_seconds = 120.0

    async def execute(self, args: dict[str, Any], context: ToolContext) -> ToolResult:
        call_id = args.get("_call_id", "")
        command = args.get("command")
        if not isinstance(command, str) or not command.strip():
            return error_result(call_id, "bash：缺少必填参数 'command'")
        if context.abort.is_set():
            return error_result(call_id, "bash：启动前已中止")

        blocking_budget_ms = float(args.get("blocking_budget_ms", 15000))
        blocking_budget_s = min(blocking_budget_ms / 1000.0, 15.0)
        hard_timeout = float(args.get("timeout_seconds") or BASH_DEFAULT_TIMEOUT_SECONDS)

        requested_ref = args.get("skill_ref")
        if requested_ref is not None and not isinstance(requested_ref, str):
            return error_result(call_id, "bash：skill_ref 必须是字符串")
        try:
            skill, multiple_skills = _resolve_bash_skill(context, requested_ref)
        except ValueError as exc:
            return error_result(call_id, f"bash：{exc}")

        runtime = _require_runtime(context)
        tier = getattr(context, "current_sandbox_tier", SandboxTier.STANDARD)
        ws_kind = _ws_kind(context)
        root = _ws_root(context)
        tag = getattr(context, "workspace_tag", None)
        try:
            result = await runtime.bash(
                command,
                tier=tier,
                soft_timeout=int(blocking_budget_s),
                hard_timeout=int(hard_timeout),
                template_id=ws_kind,
                workspace_id=context.workspace_id,
                workspace_root=root,
                workspace_tag=tag,
                session_id=context.session_id,
                run_id=context.request_id,
                tool_call_id=call_id,
                skill=skill,
                multiple_skills=multiple_skills,
                requested_skill_ref=requested_ref,
            )
        except Exception as exc:
            return error_result(call_id, f"bash：运行时执行失败：{exc}")

        if isinstance(result, dict) and result.get("detached"):
            job_id = result["job_id"]
            completion_state = getattr(context, "completion_state", None)
            if completion_state is not None:
                completion_state.observe_job(
                    BackgroundJobState(
                        job_id=job_id,
                        status="running",
                        kind="read" if result.get("kind") == "read" else "write",
                        run_id=context.request_id,
                        session_id=context.session_id,
                    )
                )
            return text_result(
                call_id,
                f"[命令已转入后台运行]\n命令 `{command[:50]}...` "
                f"执行时间超过 {blocking_budget_s}s。\n"
                f"job_id: {job_id}\n"
                "不要重复执行同一写命令；系统会在后续上下文注入终态。",
                metadata={"job_id": job_id, "job_kind": str(result.get("kind") or "write")},
            )

        assert isinstance(result, CommandResult)
        stdout = result.stdout
        stderr = result.stderr + _session_path_hint(command, result.stderr, root)
        exit_code = result.exit_code
        parts = []
        if stdout:
            parts.append(f"[stdout]\n{stdout}")
        if stderr:
            parts.append(f"[stderr]\n{stderr}")
        parts.append(f"[exit_code={exit_code}]")
        output = "\n".join(parts)
        if exit_code != 0:
            return error_result(call_id, output)
        return text_result(call_id, output)
