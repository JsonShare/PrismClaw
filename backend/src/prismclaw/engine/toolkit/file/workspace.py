from __future__ import annotations

import hashlib
import os
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from prismclaw.infra.workspace_paths import (
    WORKBENCH_META_FILENAME,
    clean_rel_path,
    is_remote_url,
    is_workbench_meta_rel,
)
from prismclaw.schema.config.config import WorkspaceConfig
from prismclaw.schema.shared.exceptions import WorkspaceBoundaryError

if TYPE_CHECKING:
    from prismclaw.schema.agent.data_types import AttachmentRef


class WorkspaceResolver:
    def __init__(self, config: WorkspaceConfig) -> None:
        self._config = config

    def resolve(self, workspace_id: str) -> Path:
        return self._config.resolve_path(workspace_id)

    # 虚拟路径前缀 → session 私有子目录（物理目录名 = 前缀名）。
    _SESSION_PREFIXES = frozenset({"inbox", "outbox", "context_blocks", "tool_results"})

    def resolve_within(
        self,
        workspace_path: Path,
        relative: str,
        *,
        session_root: Path | None = None,
        for_write: bool = False,
    ) -> Path:
        """Resolve a workspace-relative path to its absolute location.

        虚拟路径约定（Agent 在 sandbox 里看到的 /workspace/ 前缀）：

          project/<...>             → workspace 根（用户项目文件，读写直达原件）
                                       ⚠ 写入禁止 sessions/、biz_domain/、.work/
                                         子树与根级 workbench-data.json（元数据）
          inbox/<...>              → sessions/<sid>/inbox/      (session 私有)
          context_blocks/<...>      → sessions/<sid>/context_blocks/
          tool_results/<...>        → sessions/<sid>/tool_results/
          outbox/<...>              → sessions/<sid>/outbox/
          sessions/<sid>/<...>      → 物理格式归一：本会话 → 剥前缀按上面规则；
                                       跨会话 → workspace 根直达，只读、禁写
          <无前缀>                  → 读：session_root/outbox/；(有 session_root)
                                       写：必须显式前缀（outbox/、tool_results/
                                       或 project/）；无 session_root →
                                       workspace_root/

        session_root 由调用方通过 workspace_paths.resolve_session_dir 算好传入——
        本函数不依赖任何业务参数（user_id / workspace_id / session_id），只做
        纯路径解析 + 边界检查。

        for_write=True 时，project/ 前缀禁止写入 sessions/.work 子树与根级
        workbench-data.json（写 session 交付物请用 outbox/ 前缀）。read 默认
        False——元数据文件读取保持允许。
        """
        stripped_raw = relative.strip()

        if is_remote_url(stripped_raw):
            raise WorkspaceBoundaryError(
                f"{relative!r} 是远程 URL，不是本地文件路径。"
                "文件工具只接受本地路径；如需网页内容，请先将资源下载到工作区"
                "（如 `outbox/`）再读取。"
            )

        # 文件工具参数是字面量字符串，不做 shell 变量展开。技能文档里
        # `$PRISMCLAW_OUTBOX_DIR/<rel>` 只适用于 bash 通道；模型照抄到文件工具
        # 会生成名为 `$PRISMCLAW_OUTBOX_DIR` 的字面目录（验收 1 明令阻断）。
        if "$" in stripped_raw:
            raise WorkspaceBoundaryError(
                f"路径 {relative!r} 含未展开的 shell 变量；文件工具不做变量展开。"
                "写本会话交付物请用 `outbox/<rel>`（仅 bash 中可用 "
                "`$PRISMCLAW_OUTBOX_DIR/<rel>`）。"
            )

        # ── home-relative (~) 或文件系统绝对 (/Users, /etc) ──────────────────
        # 在 clean_rel_path 之前检测——后者会剥掉 leading '/' 把真绝对路径变相对。
        if stripped_raw.startswith("~") or (
            stripped_raw.startswith("/")
            and len(stripped_raw) > 1
            and stripped_raw[1] != "/"
            and _looks_like_fs_root_path(stripped_raw)
        ):
            pre = Path(stripped_raw).expanduser()
            if pre.is_absolute():
                resolved = pre.resolve() if pre.exists() else _lexical_resolve(pre)
                # 别名纠正只服务读路径：静态能力目录（assets/）是只读区，
                # 写操作若也被改写就会把旧前缀的误写搬进只读目录。
                candidate = resolved if for_write else canonicalize_fs_path(resolved)
                # 绝对路径同样受工作区边界约束：只有静态能力根（assets/）例外，
                # 且仅限读。否则一条 `~/.prismclaw/workspaces/web_bob/...` 就能
                # 直接读到别的用户数据。
                workspace_abs = Path(workspace_path).resolve()
                if _within(candidate, workspace_abs):
                    if for_write:
                        _validate_write_target(
                            candidate,
                            workspace_abs,
                            session_root,
                            raw_path=relative,
                        )
                    return candidate
                if not for_write and _within(candidate, _assets_root()):
                    return candidate
                raise WorkspaceBoundaryError(
                    f"路径 {relative!r} 越出工作区边界 <workspace_root>；"
                    "请使用 inbox/ / context_blocks/ / project/ 等虚拟前缀"
                )

        cleaned = clean_rel_path(relative)
        if cleaned is None:
            raise WorkspaceBoundaryError(f"路径 {relative!r} 清理后为空或无效")

        workspace_abs = workspace_path.resolve()

        # 容器内挂载点 `/workspace/...` 前缀泄漏：模型看到挂载点会照抄。
        # 仅当工作区根下没有真实名为 workspace/ 的目录时剥离，避免吞掉用户项目目录。
        if cleaned.startswith("workspace/"):
            residual = cleaned[len("workspace/") :]
            if residual and not (workspace_abs / "workspace").exists():
                cleaned = residual

        # `sessions/<sid>/...` 物理格式泄漏：present_files 报错与系统提示里
        # 出现的就是这种路径，模型会照抄进文件工具参数。若不做显式归一，它会
        # 落入裸路径分支，被解析到 session_root/outbox/ 造成双重嵌套
        # （outbox/sessions/<sid>/outbox/x.docx）——写新文件时创建垃圾目录。
        # 本会话自引用 → 剥前缀归一后走正常分支；跨会话 → 只读直达、禁止写。
        preset_target: Path | None = None
        # 段比较统一 casefold（与 is_workbench_meta_rel 口径一致）：APFS/Windows
        # 大小写不敏感文件系统上 `Sessions`≡`sessions`，精确大小写比较会让大小写
        # 变体绕过归一与跨会话写禁令。cleaned 在下方分支内可能被重写，比较用的
        # casefold 形态在各比较点现算，不缓存。
        if cleaned.casefold().startswith("sessions/") or cleaned.casefold() == "sessions":
            residual = cleaned[len("sessions/") :] if cleaned.casefold() != "sessions" else ""
            seg, _, rest = residual.partition("/")
            if session_root is not None and seg and seg == session_root.name:
                if rest:
                    cleaned = rest  # 本会话自引用：归一后继续走下方前缀分支
                else:
                    preset_target = session_root.resolve()
            else:
                if for_write:
                    raise WorkspaceBoundaryError(
                        f"路径 {relative!r} 指向会话 {seg!r} 的私有目录，禁止写入。"
                        "写本会话交付物请用 `outbox/<rel>`。"
                    )
                preset_target = workspace_abs / cleaned

        # ── 虚拟路径前缀映射 ────────────────────────────────────────────────
        # project/ → workspace 根（用户项目文件，直达原件）
        # 写入时禁止 sessions/、biz_domain/、.work/ 子树（session 交付物用 outbox/）
        # 墓碑：biz_domain 布局已废弃（业务域不再自建编排）；保留禁令防残留目录
        # 被误用，确认全环境无存量后下一版本移除。
        if cleaned.casefold() == ".refs" or cleaned.casefold().startswith(".refs/"):
            if for_write:
                raise WorkspaceBoundaryError(f"路径 {relative!r} 是 landing 附件引用区，禁止写入。")
            target = workspace_abs / cleaned
        elif preset_target is not None:
            target = preset_target
        elif cleaned.startswith("project/") or cleaned == "project":
            rel_after = cleaned[len("project/") :].lstrip("/") if cleaned != "project" else ""
            if for_write and rel_after:
                # 写禁令段比较统一 casefold（与 is_workbench_meta_rel 口径一致）：
                # `Sessions`/`.Work`/`BIZ_DOMAIN` 等大小写变体在 APFS/Windows 大小写
                # 不敏感文件系统上与系统目录同体，精确大小写比较会被变体绕过。
                head = rel_after.split("/", 1)[0].casefold()
                if head == "sessions":
                    raise WorkspaceBoundaryError(
                        f"project/ 前缀下禁止写入 sessions/ 子树（{relative!r}）。"
                        f"写 session 交付物请改用 outbox/<sid>/..."
                    )
                if head == "biz_domain":
                    raise WorkspaceBoundaryError(
                        f"project/ 前缀下禁止写入 biz_domain/ 子树（{relative!r}）。"
                        f"biz_domain/ 为系统保留名，禁止写入。"
                    )
                if head == ".work":
                    raise WorkspaceBoundaryError(
                        f"project/ 前缀下禁止写入 .work/ 系统子树（{relative!r}）。"
                    )
                if head == ".refs":
                    raise WorkspaceBoundaryError(
                        f"project/ 前缀下的 .refs/ 是附件引用区，禁止写入（{relative!r}）。"
                    )
            target = workspace_abs / rel_after if rel_after else workspace_abs
        else:
            # session 私有前缀（需要 session_root）
            matched_session = False
            for prefix in self._SESSION_PREFIXES:
                if cleaned.startswith(f"{prefix}/") or cleaned == prefix:
                    if session_root is None:
                        raise WorkspaceBoundaryError(
                            f"路径 {relative!r} 需要 session_root（session-scoped 前缀）"
                        )
                    target = session_root.resolve() / prefix / cleaned[len(prefix) :].lstrip("/")
                    matched_session = True
                    break

            if not matched_session:
                if session_root is not None:
                    if for_write:
                        raise WorkspaceBoundaryError(
                            f"写入路径 {relative!r} 缺少虚拟前缀；"
                            "请用 `outbox/<rel>`（本会话交付物）、"
                            "`tool_results/<rel>`（工作稿与中间产物）"
                            "或 `project/<rel>`（用户项目文件）。"
                        )
                    # 读路径：模型可读会话内任意相对路径，但不含系统区。
                    # `.work/` 是解析缓存与运行时副产物，模型可写即等于可伪造缓存。
                    if cleaned.casefold().startswith(".work/") or cleaned.casefold() == ".work":
                        raise WorkspaceBoundaryError(
                            f"路径 {relative!r} 属于会话系统区，不可读写。"
                        )
                    target = session_root.resolve() / "outbox" / cleaned
                else:
                    target = workspace_abs / cleaned

        # ── 展开 + resolve + 边界检查 ────────────────────────────────────────
        target_expanded = Path(str(target)).expanduser()
        resolved = (
            target_expanded.resolve()
            if target_expanded.exists()
            else _lexical_resolve(target_expanded)
        )
        try:
            resolved.relative_to(workspace_abs)
        except ValueError as exc:
            raise WorkspaceBoundaryError(
                f"路径 {relative!r}（清理后：{cleaned!r}）越出工作区边界 {workspace_abs}"
            ) from exc

        # 所有词法分支在 .. 展开后共用最终写策略，不能只检查原始前缀。
        if for_write:
            _validate_write_target(resolved, workspace_abs, session_root, raw_path=relative)
        return resolved


def hash_file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def assert_no_path_symlink(workspace: Path, relative: str | PurePosixPath) -> None:
    """按词法相对路径逐段拒绝符号链接，避免 resolve 后丢失原始链接身份。"""
    root = Path(os.path.abspath(workspace))
    current = root
    for part in PurePosixPath(relative).parts:
        current = current / part
        if current.is_symlink():
            raise WorkspaceBoundaryError(f"路径包含符号链接，拒绝作为附件：{relative!r}")


def resolve_attachment_path(
    workspace_path: Path, raw_path: str, *, reject_symlinks: bool = False
) -> Path:
    """解析 Web 附件协议中的工作区根相对物理路径。

    ``attachments`` 与 ``referenced_files`` 来自上传/文件选择器，不是模型
    工具参数，因此不接受 ``inbox/``、``project/`` 等虚拟前缀或裸路径写语义。
    审查等需要拒绝链接的消费者在规范化前开启 ``reject_symlinks``。
    """
    raw = raw_path.strip()
    path = PurePosixPath(raw)
    if not raw or "\\" in raw or path.is_absolute() or ".." in path.parts:
        raise WorkspaceBoundaryError(f"附件路径必须是规范的工作区相对路径：{raw!r}")
    if reject_symlinks:
        assert_no_path_symlink(workspace_path, path)
    root = Path(os.path.abspath(workspace_path))
    lexical = root / raw
    try:
        lexical.resolve().relative_to(root.resolve())
    except ValueError as exc:
        raise WorkspaceBoundaryError(f"附件路径越出工作区：{raw!r}") from exc
    # 返回词法路径而非 resolve 后的目标：审查等消费者仍需看见并拒绝原始链接。
    return lexical


def to_tool_path(
    target: Path,
    workspace_path: Path,
    session_root: Path | None = None,
) -> str | None:
    """把物理路径转换成可直接传给文件工具的虚拟路径。

    当前会话的 inbox/outbox/context_blocks/tool_results 使用短前缀；其他会话
    使用 ``sessions/<sid>/...``；工作区根下的项目文件使用 ``project/...``。
    工作区与静态能力根之外的路径返回 None，由调用方丢弃。
    """
    resolved = target.resolve()
    workspace_abs = workspace_path.resolve()
    if session_root is not None:
        try:
            session_rel = resolved.relative_to(session_root.resolve())
        except ValueError:
            pass
        else:
            if session_rel.parts and session_rel.parts[0] in WorkspaceResolver._SESSION_PREFIXES:
                return session_rel.as_posix()
            # 当前会话根下的其他文件（.work、.bash_state 等）没有可逆的
            # 虚拟前缀；返回 sessions/<sid>/... 会被 resolver 再次剥前缀。
            return None

    try:
        rel = resolved.relative_to(workspace_abs)
    except ValueError:
        if _within(resolved, _assets_root()):
            return resolved.as_posix()
        return None

    if rel.parts and rel.parts[0] == ".work":
        # 工作区根解析缓存可通过 project/.work 只读访问；会话 .work 不开放。
        return (Path("project") / rel).as_posix()
    if ".work" in rel.parts:
        return None
    if rel.parts and rel.parts[0] == ".refs":
        return rel.as_posix()
    if rel.parts and rel.parts[0] == "sessions":
        return rel.as_posix()
    if session_root is None:
        return rel.as_posix() if rel.parts else None
    return (Path("project") / rel).as_posix() if rel.parts else None


def attachment_tool_path(
    ref: AttachmentRef,
    workspace_path: Path,
    session_root: Path | None = None,
) -> str:
    """由持久化的工作区相对路径派生当前 run 的工具路径。"""
    target = workspace_path / ref.path
    tool_path = to_tool_path(target, workspace_path, session_root)
    if tool_path is None:
        raise WorkspaceBoundaryError(f"附件 {ref.ref_id!r} 无法映射到当前工作区")
    return tool_path


def _validate_write_target(
    target: Path,
    workspace_abs: Path,
    session_root: Path | None,
    *,
    raw_path: str,
) -> None:
    """对最终规范化落点执行统一写策略；调用前必须已确认 target 在 workspace 内。"""
    try:
        rel = target.resolve(strict=False).relative_to(workspace_abs)
    except ValueError as exc:
        raise WorkspaceBoundaryError(f"路径 {raw_path!r} 越出工作区") from exc

    parts = rel.parts
    # 段比较统一 casefold（与 is_workbench_meta_rel 口径一致）：APFS/Windows
    # 大小写不敏感文件系统上 `Sessions`/`.Work`/`BIZ_DOMAIN` 与系统目录同体，
    # 精确大小写比较会让大小写变体绕过写禁令（跨会话写绕过）。会话目录名
    # （parts[1]）仍精确比较：保守拒绝大小写变体，不影响正常自会话写。
    folded = tuple(p.casefold() for p in parts)
    if folded and folded[0] == "sessions":
        current_sid = session_root.name if session_root is not None else None
        if len(parts) < 2 or parts[1] != current_sid:
            raise WorkspaceBoundaryError(f"路径 {raw_path!r} 指向其他会话私有目录，禁止写入。")
    if ".work" in folded or ".refs" in folded:
        raise WorkspaceBoundaryError(f"路径 {raw_path!r} 属于系统/引用目录，禁止写入。")
    if folded and folded[0] == "biz_domain":
        # 墓碑：biz_domain 布局已废弃（业务域不再自建编排）；保留禁令防残留目录
        # 被误用，确认全环境无存量后下一版本移除。
        raise WorkspaceBoundaryError(f"路径 {raw_path!r} 命中系统保留名 biz_domain/，禁止写入。")
    if is_workbench_meta_rel(parts):
        # 工作台元数据（跨域通用信封约定）：根级首段命中即禁写——含
        # workbench-data.json/<sub>，写子路径会在根建同名目录坑死元数据文件。
        # 已知残余：bash 通道不在本保护内（bash 可删改该文件）。
        raise WorkspaceBoundaryError(
            f"路径 {raw_path!r} 是工作台元数据文件（{WORKBENCH_META_FILENAME}），禁止写入。"
        )


_FS_ROOT_SEGMENTS = frozenset(
    {
        "Users",
        "users",
        "etc",
        "private",
        "opt",
        "var",
        "tmp",
        "Library",
        "library",
        "Applications",
        "applications",
        "System",
        "system",
        "Volumes",
        "volumes",
        "home",
        "root",
        "dev",
        "mnt",
        "srv",
    }
)


# ── 能力目录别名纠正 ────────────────────────────────────────────────────────
#
# 静态能力目录收在 ``~/.prismclaw/assets/{experts,skills,agents}``。
# 模型读到这些路径后倾向于复述成省略内部段的 ``~/.prismclaw/experts/...``，
# 该路径已不存在，ls/read 只会得到 not found。这里把省略 ``assets`` 的能力
# 目录收敛回真实位置——只对读路径生效，且仅当原路径不存在时才改写，不覆盖
# 用户真实创建的目录。
_PRISMCLAW_HOME_DIRNAME = ".prismclaw"
_CAPABILITY_SEGMENTS = frozenset({"experts", "skills", "agents"})


def _assets_root() -> Path:
    """静态能力根（只读）：与 ``engine/security/sandbox/roots.py`` 同一定义。"""
    from prismclaw.engine.security.sandbox.roots import runtime_readonly_roots

    roots = runtime_readonly_roots()
    return roots[0] if roots else Path.home() / _PRISMCLAW_HOME_DIRNAME / "assets"


def _within(path: Path, root: Path) -> bool:
    """``path`` 是否位于 ``root`` 之内（纯路径判定，不要求存在）。"""
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def canonicalize_fs_path(path: Path) -> Path:
    """把 ``~/.prismclaw/{experts,skills,agents}/...`` 纠正为 ``.../assets/...``。

    路径已存在、不属于该前缀、或已带 ``assets`` 段时原样返回。
    """
    if path.exists():
        return path
    try:
        rel = path.relative_to(Path.home() / _PRISMCLAW_HOME_DIRNAME)
    except ValueError:
        return path
    parts = rel.parts
    if not parts or parts[0] not in _CAPABILITY_SEGMENTS:
        return path
    return Path.home() / _PRISMCLAW_HOME_DIRNAME / "assets" / Path(*parts)


def resolve_capability_command(path: Path) -> Path | None:
    """``<expert>/skills/<name>/SKILL.md`` 不存在时，回退到 ``<expert>/commands/<name>.md``。

    专家包正文常用 ``/<namespace>:<cmd>`` 引用命令，模型据此误以为每项能力都是技能目录
    （``skills/<cmd>/SKILL.md``）。command 与 skills 在专家包根下同级，正文落在
    ``commands/<cmd>.md``，没有 ``SKILL.md``。仅在 SKILL.md 形状的路径上生效，
    其余路径原样返回 None。
    """
    parts = path.parts
    if len(parts) < 3 or parts[-1] != "SKILL.md" or parts[-3] != "skills":
        return None
    # 只在能力目录内回退，避免把用户工作区里同形的 skills/ 误判成专家包技能
    try:
        path.relative_to(Path.home() / _PRISMCLAW_HOME_DIRNAME)
    except ValueError:
        return None
    candidate = Path(*parts[:-3]) / "commands" / f"{parts[-2]}.md"
    return candidate if candidate.is_file() else None


def _looks_like_fs_root_path(path: str) -> bool:
    """Heuristic: does a leading-``/`` path look like it belongs on the
    filesystem root rather than under the workspace?

    ``/documents/report`` (first segment "documents" — not in the set and
    outside ``Path.home()``) → workspace-scoped, False.

    ``/Users/foo/bar`` (first segment "Users" — in the set)
    → filesystem-absolute, True.

    ``/app/home/.prismclaw/assets/...`` is also True in Docker: the app and
    runtime-agent images set ``HOME=/app/home``, which is not covered by
    ``_FS_ROOT_SEGMENTS``. Without the home check it is stripped to a relative
    path and resolved to ``sessions/<sid>/outbox/app/home/...``. Treat paths
    under the runtime HOME as filesystem-absolute; ``resolve_within`` still
    rejects anything outside the workspace or the read-only assets root.
    """
    # path guaranteed to start with '/' and have no double-slashes (cleaned
    # above already collapses them; we check on raw but that's close enough).
    rest = path[1:]
    first = rest.split("/", 1)[0]
    if first in _FS_ROOT_SEGMENTS:
        return True
    candidate = _lexical_resolve(Path(path))
    home = _lexical_resolve(Path.home())
    try:
        candidate.relative_to(home)
    except ValueError:
        return False
    return True


def _lexical_resolve(path: Path) -> Path:
    import os

    norm_str = os.path.normpath(str(path))
    return Path(norm_str)
