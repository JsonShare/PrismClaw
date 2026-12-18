"""沙箱后端别名与命令前缀（SandboxPolicy 契约已迁 schema/security/sandbox_policy.py）。"""

from __future__ import annotations

from typing import Literal

SandboxBackend = Literal["bwrap", "none"]

# dash 不支持 pipefail。统一使用 Bash，确保 ``cmd | head`` 不会用 head 的
# 退出码掩盖上游失败；不启用 errexit，避免改变条件探测命令的语义。
BASH_COMMAND_PREFIX = ("/bin/bash", "-o", "pipefail", "-c")
