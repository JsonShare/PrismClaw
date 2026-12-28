"""workspace id 的共享校验契约（infra 层，HTTP 面 / chat 面 / 存储层共用）。

放在 infra 而非 app：``infra/workspace_paths.py`` 与 ``infra/workbench_store.py``
需要同一套保留名/正则口径，而 infra 不得依赖 app（import-linter c8）。
"""

from __future__ import annotations

import re

WORKSPACE_ID_ALLOWED_RE = re.compile(r"^[a-zA-Z0-9_\-\u4e00-\u9fa5]+$")


# ---------------------------------------------------------------------------
# 保留名（user_root 根下的系统目录 / 默认工作区）——全 Web 面共享的唯一定义。
# workspace CRUD 面（workspace.py）与 ``clean_workspace_id`` 的保留名守卫
# 共用本常量，禁止在任何模块再定义第二份。
# ---------------------------------------------------------------------------

# Names directly under user_root that are NOT custom workspaces.
# workspace 根只剩 sessions/ biz_domain/ .work/ + 用户项目文件，
# 系统子目录一律收进 .work/。
# 墓碑：biz_domain 布局已废弃（业务域不再自建编排）；保留禁令防残留目录被误用，
# 确认全环境无存量后下一版本移除。
# 集合保持小写原样；**所有比较必须 `name.casefold()`**——APFS/Windows 大小写
# 不敏感文件系统上 `Default`≡`default`、`Sessions`≡`sessions`，精确大小写比较
# 会让大小写变体绕过保留名直达 rmtree/写 meta（G 终审安全缺陷）。
#
# 保留名守卫单源在 :func:`clean_workspace_id`（HTTP 面与 chat 面共用）：
# 精确小写的 ``default`` 放行（合法工作区），集合内其余名字及其大小写变体
# 一律拒绝。workspace CRUD 面（create/patch/delete）在此之上再按本集合**整集**
# 拒绝（连精确 ``default`` 也不许创建/改名/删除）——两面口径差异是刻意的
# 语义设计，不是疏漏。
RESERVED_WORKSPACE_ROOT_NAMES = frozenset(
    {
        "default",
        ".work",
        "sessions",
        "biz_domain",
    }
)


class InvalidWorkspaceIdError(ValueError):
    """Raised when a workspace id violates the shared Web contract."""


def clean_workspace_id(workspace_id: str | None) -> str:
    """清洗并校验 workspace id——HTTP 面与 chat 面共用的**唯一裁决点**。

    语义（统一口径）：

    - ``None`` / 空串 → ``"default"``（缺省即默认工作区）；
    - ``"default"`` 仅以**精确小写**形态放行（合法工作区，files/chat 面常用）；
      ``Default``/``DEFAULT`` 等大小写变体**拒绝而非归一映射**——APFS/Windows
      大小写不敏感文件系统上变体与默认工作区同目录，映射会掩盖调用方传错；
    - 保留名（``sessions``/``biz_domain``/``.work``）及其大小写变体、点前缀段
      一律拒绝：这些是 user_root 根下的系统目录，放行会让 files 直写直删、
      chat 工具工作区解析（``_resolve_tool_workspace_path``）直进系统目录；
    - 其余按正则白名单（字母/数字/``_``/``-``/中文）+ 长度 ≤64 校验，原样返回
      （``MyWs`` 不被 casefold 成别的 id）。

    违规抛 :class:`InvalidWorkspaceIdError`。HTTP 面由
    ``_routes_helpers._clean_workspace_id`` 转成 400；chat 面由
    ``_chat_helpers._sanitize_workspace_id`` 直接传播，``chat_runner`` 捕获后
    回用户可见的 ``SERVER_ERROR``（不吞异常、不回落到别的 id）。
    """
    if workspace_id is None:
        return "default"
    raw = workspace_id.strip()
    if not raw:
        return "default"
    if raw == "default":
        return "default"
    if len(raw) > 64 or not WORKSPACE_ID_ALLOWED_RE.fullmatch(raw):
        raise InvalidWorkspaceIdError("Invalid workspace_id")
    # 保留名守卫（casefold 比较）：此时 raw 必非精确 "default"，命中整集
    # （含 "default"）即系统目录名或其大小写变体，统一拒绝。点前缀段正则
    # 已禁，此处再判一次属纵深防御。
    if raw.casefold() in RESERVED_WORKSPACE_ROOT_NAMES or raw.startswith("."):
        raise InvalidWorkspaceIdError(f"workspace id '{raw}' is reserved")
    return raw
