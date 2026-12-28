"""工作区目录的单一权威源。

布局：

  {workspace_base}/web_{user_id}/
  └── <workspace_id>/                     # 工作区（default 亦落成 default/）
      ├── workbench-data.json             # 工作台元数据（跨域通用信封约定，受保护禁删改）
      ├── <用户项目文件>                   # 用户项目区（project/ 前缀直达原件）
      ├── sessions/s-<会话后缀>/           # 对话任务（跑 agent loop，目录名见 session_dir_name）
      │   ├── inbox/                      # session 私有输入
      │   ├── outbox/                     # session 私有产出（本 session 读写）
      │   ├── context_blocks/             # session prompt 组装归档（本 session 只读）
      │   │   └── images/                 # 文档抽取出的图片（7 天 TTL，删会话即回收）
      │   ├── tool_results/               # session 大 tool result 归档（本 session 读写）
      │   ├── documents/                  # PrismDoc 事件存储（docId/meta/events/head 缓存）
      │   └── .work/                      # session 私有系统区
      │       ├── tmp/                    # 临时文件
      │       └── cache/ocr/              # 会话内文件（inbox/ 图片等）的 OCR 缓存
      └── .work/                          # workspace 系统区（引擎私有，用户不触碰）
          ├── state/                      # 删了丢功能：configs/ skills/
          ├── audit/                      # 删了丢撤销：edits/{blobs,log.jsonl,review_events.jsonl}
          ├── cache/                      # 删了重算：ocr/ extracted/(旧布局) previews/ projects/
          └── run/                        # tmp/ spills/；bash job 输出在执行端临时目录

约定（有意为之）：
  * ``user_id`` 直接拼进目录名、不做重命名——认证层已保证可信。
  * ``session_id`` 是语义标识（``web:{user}:{workspace}:s:{suffix}``），但磁盘
    目录名只保留会话自身标识（见 :func:`session_dir_name`），不重复路径里
    已有的用户/工作区前缀。
  * 本模块只解析路径，**不创建目录**；创建由调用方按需负责。
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from pathlib import Path

from prismclaw.infra.settings import load_settings
from prismclaw.infra.workspace_ids import (
    RESERVED_WORKSPACE_ROOT_NAMES,
    WORKSPACE_ID_ALLOWED_RE,
    InvalidWorkspaceIdError,
    clean_workspace_id,
)

__all__ = [
    "USER_DIR_GLOB",
    "WORK_DIR",
    "WORKBENCH_META_FILENAME",
    "is_workbench_meta_rel",
    "iter_workspace_dirs",
    "work_dir",
    "resolve_user_root",
    "resolve_workspace_dir",
    "resolve_session_dir",
    "session_dir_in",
    "session_dir_name",
    "normalize_session_rel_path",
    "clean_rel_path",
    "is_remote_url",
    "DOCUMENTS_DIR_NAME",
    "SESSION_SUBDIRS",
    "ensure_session_layout",
    "resolve_session_inbox_dir",
]

_DEFAULT_WORKSPACE_ID = "default"

#: PrismDoc 事件存储目录名：布局 / 文件树隔离 / 路由 / GC 共用的单一权威源。
DOCUMENTS_DIR_NAME = "documents"

#: 工作台元数据文件名（工作区根，跨域通用信封约定，不含任何业务字段）。
#: 信封 schema 由核心 ``schema/content/workbench.py`` 统一维护，域只定义
#: ``data`` 载荷；本模块只保护文件名本身（防删改）。
#: 文件名布局的单一权威源——任何层判定"是否命中保护文件"一律引用本常量。
#: 已知残余：bash 通道不在本保护内（bash 可删改该文件），硬拦截只覆盖
#: 文件工具与文件 API 的写/删/移通道。
WORKBENCH_META_FILENAME = "workbench-data.json"


def is_workbench_meta_rel(rel: str | Sequence[str]) -> bool:
    """工作区相对路径是否命中根级工作台元数据文件名（首段 casefold 比较）。

    入参是相对路径字符串或已拆好的路径段序列，但**必须是 normalize +
    resolve 折叠后的形态**：``docs/../workbench-data.json`` 词法首段是
    ``docs``，折叠后才命中。``workbench-data.json/sub`` 同样命中——在根
    建同名目录会把元数据文件坑成不可写（IsADirectoryError DoS）。子目录
    同名文件（``docs/workbench-data.json``）不命中，是普通用户文件。
    """
    parts = rel.replace("\\", "/").split("/") if isinstance(rel, str) else rel
    return bool(parts) and parts[0].casefold() == WORKBENCH_META_FILENAME.casefold()


# 工作区系统区四组（判定依据只有一条：删了会怎样）。
#   state/ 删了丢功能 | audit/ 删了丢撤销 | cache/ 删了重算 | run/ 删了无所谓
# 组名变更必须同步 ``engine/runtime/agent/shell_env.py`` 里的 shell 字符串。
# （四组名不再导出常量：全仓零消费，目录名以本注释与模块顶部布局文档为准。）
WORK_DIR = ".work"

# 用户级目录名前缀。路径拼接一律走 :func:`resolve_user_root`；
# 需要按布局反查路径时用下面两个 glob 模式，避免各处硬编码 ``web_*``。
USER_DIR_PREFIX = "web_"
USER_DIR_GLOB = f"{USER_DIR_PREFIX}*"


# 安全路径段：允许 ASCII [a-zA-Z0-9_-] + 中文 \u4e00-\u9fa5
# 与 workspace_ids.WORKSPACE_ID_ALLOWED_RE 同源（单一权威，禁止再定义第二份）——
# 中文目录名在 macOS/Linux ext4 上完全没问题（UTF-8 路径是 POSIX 标准）。
# 注意：仍禁止空格、/、\、.、.. 等路径穿越/特殊字符。
def _safe_segment(raw: str, *, label: str = "segment") -> str:
    """验证路径段安全。不安全直接抛——不做静默净化。

    用 ``fullmatch`` 而非 ``match``：``$`` 可被尾随换行绕过（``"abc\\n"``）。
    """
    if not raw or not WORKSPACE_ID_ALLOWED_RE.fullmatch(raw):
        raise ValueError(f"unsafe {label}: {raw!r}")
    return raw


# ── Path sanitization (single source of truth) ──────────────────────────────
#
# LLM tool-call payloads often leak template/formatting residue: trailing/leading
# wrappers ({}, [], (), quotes, backticks), punctuation, extra slashes, or a
# leading ``/`` that turns a relative workspace path into a bogus absolute path.
# The classic symptom is ``inbox/a.pptx{}``: the suffix becomes ``.pptx{}``
# so ``fmt_from_path`` returns ``None`` and the user sees a confusing error
# "only .docx/.xlsx/.pptx are supported" even though the uploaded file is a
# real .pptx.
#
# Policy: every incoming relative workspace path flows through ``clean_rel_path``
# before it touches the filesystem or any suffix-based format check. We enforce
# it at the two bottom layers every caller depends on:
#   1. ``WorkspaceResolver.resolve_within`` (all file tool IO goes through here)
#   2. ``fmt_from_path`` in ``office_engines`` (suffix format check, happens
#      before ``resolve_within`` in the office toolchain)

_WRAPPER_PAIRS: tuple[tuple[str, str], ...] = (
    ('"', '"'),
    ("'", "'"),
    ("`", "`"),
    ("(", ")"),
    ("[", "]"),
    ("{", "}"),
)

_LEADING_OPEN_WRAPPERS = frozenset({"(", "[", "{", '"', "'", "`"})
# IMPORTANT: do NOT include ``.`` here — dotfiles (``.gitignore``, ``.env``),
# relative-traversal (``..``), and dotted extensions (``file.tar.gz``) must
# survive. Trailing periods from sentence-end punctuation are handled by a
# targeted rule below (single trailing ``.`` removed only when it's not part of
# a ``..`` component or a dotfile).
_TRAILING_CLOSE_WRAPPERS = frozenset({")", "]", "}", '"', "'", "`", ",", ";", ":", "!", "?"})

# Matches a *cluster* of template/quote/whitespace punctuation at the END of
# the string. Period is intentionally NOT in this character class — removing it
# blindly would swallow ``..``, ``.gitignore``, and every extension boundary.
# (Sentence-ending trailing periods are peeled by the targeted per-character
# loop below.)
# NOTE: ``\\`` matches a literal backslash (template leakage); ``\s`` matches
# whitespace. Writing ``\\s`` in the raw string would put a literal letter
# ``s`` into the class and strip the trailing ``s`` of real paths like
# ``old.xls`` or ``docs/`` — a bug caught by the M1 legacy-office test.
_TAIL_TEMPLATE_RE = re.compile(r"[\{\}\[\]\(\)\`\'\"\\\s,;:!?]+$")


def _strip_sentence_trailing_period(s: str) -> str:
    """Remove a trailing sentence period, preserving path-semantic dots.

    Safe rules (iterated up to 5 times for stacked wrapper+period combos):
      - not applied to ``..`` (relative traversal) or ``.xxx`` (dotfile basename)
      - only removes a FINAL ``.`` when the character before it is not ``.``
        and the final segment's length is > 1 (i.e. not a bare ``.``)
    """
    for _ in range(5):
        if len(s) < 2:
            return s
        if s[-1] != ".":
            return s
        prev = s[-2]
        # ``..`` or ``...``: preserve (traversal / variant).
        if prev == ".":
            return s
        # Basename is a dotfile like ``.env``? Strip only if there are > 2 chars
        # AND the last component is not a pure-dot basename.
        last_seg = s.rsplit("/", 1)[-1]
        if len(last_seg) <= 2 and last_seg.startswith(".") and not last_seg[1:2].isalnum():
            return s
        s = s[:-1]
    return s


def clean_rel_path(raw: object) -> str | None:
    """Clean LLM/format-leak artifacts from a relative workspace path.

    Returns ``None`` if the input is not a string or reduces to empty after
    cleaning. Callers should treat ``None`` as "path required / invalid input".

    Normalizations applied iteratively (up to 8 rounds so nested wrappers are
    peeled cleanly):
      - drop null bytes
      - ``\\`` -> ``/``
      - peel outer balanced wrappers (quotes / parens / brackets / braces)
      - drop trailing-only or leading-only wrapper residue / sentence punctuation
      - strip trailing template clusters (``{}[]()`,;:!?`` etc.) via regex
      - strip sentence-ending trailing ``.`` (targeted rule to preserve ``..``
        and dotfiles)
      - collapse ``//`` -> ``/`` and strip leading ``/`` (workspace paths
        are always relative to the workspace root)
    """
    if not isinstance(raw, str):
        return None
    s = raw
    s = s.replace("\x00", "")
    s = s.replace("\\", "/")
    if not s:
        return None
    for _ in range(8):
        prev = s
        s = s.strip()
        changed = True
        while changed and s:
            changed = False
            first, last = s[0], s[-1]
            for open_c, close_c in _WRAPPER_PAIRS:
                if first == open_c and last == close_c and len(s) >= 2:
                    s = s[1:-1].strip()
                    changed = True
                    break
            if not changed:
                if last in _TRAILING_CLOSE_WRAPPERS:
                    s = s[:-1].strip()
                    changed = True
                elif first in _LEADING_OPEN_WRAPPERS:
                    s = s[1:].strip()
                    changed = True
        tail_stripped = _TAIL_TEMPLATE_RE.sub("", s).strip()
        if tail_stripped != s:
            s = tail_stripped
        s = _strip_sentence_trailing_period(s)
        while "//" in s:
            s = s.replace("//", "/")
        s = s.lstrip("/")
        # Drop any spurious ``./`` components (both leading and inner ``x/./y``).
        # They are semantically no-ops but ugly when they leak from string
        # templates; Path() handles them anyway, but stripping keeps suffix
        # checks clean for cases like ``./a.pptx{} -> ./a.pptx -> a.pptx``.
        while s.startswith("./"):
            s = s[2:]
        while "/./" in s:
            s = s.replace("/./", "/")
        if s == prev:
            break
    return s or None


# 远程 URL 不是文件路径。模型常把网页链接直接传给 read/ls，pathlib 会把它当
# 相对路径折叠成 ``outbox/https:/host/...``，报错信息毫无指向性。在解析入口
# 直接拒绝，并给出可操作的下一步。
_REMOTE_URL_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.\-]*://")


def is_remote_url(raw: str) -> bool:
    """是否形如 ``scheme://...`` 的远程 URL（而非本地文件路径）。"""
    return bool(_REMOTE_URL_RE.match(raw.strip()))


# ---------------------------------------------------------------------------
# workspace 系统区（.work 四组）
# ---------------------------------------------------------------------------


def work_dir(workspace_root: Path, *parts: str) -> Path:
    """工作区系统区路径：``<ws>/.work/<parts...>``（不创建）。

    **这是 ``.work/`` 唯一的 Python 侧拼点**：引擎状态、审计、缓存、运行时
    产物一律经由它派生，避免 ``root / ".work" / ...`` 在多处散落。
    """
    return Path(workspace_root).joinpath(WORK_DIR, *parts)


# ---------------------------------------------------------------------------
# 用户级
# ---------------------------------------------------------------------------


def resolve_user_root(user_id: str, *, base: Path | None = None) -> Path:
    """用户根目录：``{workspace_base}/web_<user_id>/``（不创建）。

    **这是 ``web_`` 前缀唯一的拼接点**。调用方一律用它推导用户级路径，
    不要自己写 ``f"web_{user_id}"`` —— 前缀一旦改动（或需要校验用户 id
    合法性），分散拼接会漏改，且拼错时不会报错、只会静默落到另一个目录。

    ``base`` 供已经持有 workspace 根（装配期快照 / 测试注入）的调用方传入，
    避免与 :func:`load_settings` 产生第二个来源；缺省读 settings。
    """
    workspace_base = base if base is not None else Path(load_settings().workspaces.default)
    return (
        Path(workspace_base).expanduser()
        / f"{USER_DIR_PREFIX}{_safe_segment(user_id, label='user_id')}"
    )


# ---------------------------------------------------------------------------
# workspace 级（跨 session 共享）
# ---------------------------------------------------------------------------


def resolve_workspace_dir(user_id: str, workspace_id: str = _DEFAULT_WORKSPACE_ID) -> Path:
    """返回该用户指定工作区的根目录（不创建）。

    非 default 走 :func:`clean_workspace_id`（与 workspace CRUD 同一口径：
    长度 ≤64、字符白名单、保留名 casefold、点前缀），避免 ``sessions`` 等
    系统目录被当成工作区。
    """
    if workspace_id == _DEFAULT_WORKSPACE_ID:
        return resolve_user_root(user_id) / "default"
    return resolve_user_root(user_id) / clean_workspace_id(workspace_id)


def iter_workspace_dirs(user_root: Path) -> Iterator[tuple[str, Path]]:
    """遍历 user_root 下的自定义工作区目录（``(workspace_id, ws_dir)``）。

    跳过：非目录、保留名（casefold）、点前缀、``clean_workspace_id`` 拒绝的
    名字、``default``。这是「哪些目录算自定义工作区」的**唯一口径**——
    workspace 列表、outbox 聚合、信封扫描共用，禁止各处再写一份跳过循环。
    """
    if not user_root.is_dir():
        return
    for p in user_root.iterdir():
        if not p.is_dir():
            continue
        if p.name.casefold() in RESERVED_WORKSPACE_ROOT_NAMES or p.name.startswith("."):
            continue
        try:
            wid = clean_workspace_id(p.name)
        except InvalidWorkspaceIdError:
            continue
        if wid != p.name or wid.casefold() == _DEFAULT_WORKSPACE_ID:
            continue
        yield wid, p


# ---------------------------------------------------------------------------
# session 级（会话私有）
# ---------------------------------------------------------------------------


def resolve_session_dir(
    user_id: str,
    workspace_id: str,
    session_id: str,
) -> Path:
    """会话级根目录：{ws}/sessions/<会话目录>/（目录名见 :func:`session_dir_name`）。"""
    return session_dir_in(resolve_workspace_dir(user_id, workspace_id), session_id)


def session_dir_name(session_id: str) -> str:
    """会话 ID → 磁盘目录名的**唯一权威规则**。

    磁盘路径 ``.../web_<user>/<workspace>/sessions/`` 已表达用户与工作区，
    目录名只保留会话自身标识，不再重复 ``channel-user-workspace-`` 前缀：

      web:admin:演示:s:0dd824f2a3aa00d7        → s-0dd824f2a3aa00d7
      web:admin:default:s:child#sub:abc        → s-child-sub-abc

    语义 ID 用 ``:s:`` 段标记随机会话后缀；subagent ID 以 ``#sub:`` 追加子
    会话后缀，折叠为 ``-sub-`` 并保留父子关系。不含 ``:``/``#`` 的输入（如
    物理目录名 ``s-xxx``）原样返回：``source_session_id`` 等链路会把目录名
    当作 session_id 传回，规则必须对目录名幂等。非法路径段由
    :func:`_safe_segment` 拒绝，不做静默净化。

    所有需要"语义 ID → 目录名"的地方（``session_dir_in``、
    ``ensure_session_layout``、Web 路由入参归一化、前端镜像）都以本函数为准，
    不复制规则。
    """
    head, sep, sub = session_id.partition("#sub:")
    if ":s:" in head:
        head = "s-" + head.rsplit(":s:", 1)[1]
    name = f"{head}-sub-{sub}" if sep else head
    return _safe_segment(name.replace("#", "-").replace(":", "-"), label="session_id")


def normalize_session_rel_path(rel_path: str) -> str:
    """把工作区相对路径中的 ``sessions/<原始 session_id>`` 段归一化为磁盘目录名。

    入参来自 HTTP 层（语义 session_id 或已折叠的物理目录名），出参是可直接
    落盘的相对路径。幂等：已是目录名的路径原样返回。非 ``sessions/`` 开头的
    路径不受影响。

    只重写第一段为 ``sessions`` 时的第二段；更深层结构（``.work``/``outbox``
    等）保持不变，交给通用越界校验。
    """
    parts = rel_path.split("/")
    if len(parts) < 2 or parts[0] != "sessions" or not parts[1]:
        return rel_path
    return "/".join([parts[0], session_dir_name(parts[1]), *parts[2:]])


def session_dir_in(workspace_root: Path, session_id: str) -> Path:
    """从已知工作区根推导会话目录：{ws}/sessions/<会话目录>/。

    引擎侧入口（ToolContext.workspace_path 已是工作区根，无需再经
    user_id/workspace_id 解析）。目录名由 :func:`session_dir_name` 统一决定。
    """
    return workspace_root / "sessions" / session_dir_name(session_id)


#: 会话目录的完整子目录布局（与 workspace_paths 顶部文档一致）。
SESSION_SUBDIRS: tuple[str, ...] = (
    "inbox",
    "outbox",
    "context_blocks",
    "context_blocks/images",
    "tool_results",
    DOCUMENTS_DIR_NAME,
    ".work/tmp",
    ".work/cache/ocr",
)


def ensure_session_layout(workspace_root: Path, session_id: str) -> Path:
    """幂等创建会话目录及全部标准子目录，返回会话根。

    会话私有目录按需写入时才创建会导致 ``ls inbox`` 等读取先于首次写入
    时看到“不存在”。统一在 run 启动时建好，读取方永远看到空目录。
    """
    root = session_dir_in(workspace_root, session_id)
    for sub in SESSION_SUBDIRS:
        (root / sub).mkdir(parents=True, exist_ok=True)
    return root


def resolve_session_inbox_dir(user_id: str, workspace_id: str, session_id: str) -> Path:
    """会话私有输入：{ws}/sessions/<会话目录>/inbox/。"""
    return resolve_session_dir(user_id, workspace_id, session_id) / "inbox"
