"""PrismClaw 沙箱档位与工作区安全标签定义。

沙箱隔离永远存在，不允许"无沙箱"概念。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

# ── 沙箱档位（隔离永远存在，不允许"无沙箱"概念）───────────────────


class SandboxTier(StrEnum):
    """容器隔离档位。

    每个工具调用都运行在容器内，档位决定文件系统/网络/进程命名空间的隔离强度。
    旧的 ``NoSandboxPolicy`` / ``SandboxSettings.enforce=false`` 不再存在。
    """

    STANDARD = "standard"
    """allowWrite=workspace; allowRead=workspace+$USER_SAFE; allowNet=常用域名白名单"""

    TIGHT = "tight"
    """+ denyRead 敏感用户目录; + denyNet *.corp 内网域名"""

    STRICT = "strict"
    """allowRead=仅 workspace; allowNet=[]; denyPidNS=on — 高敏感数据场景"""


# ── 工作区安全标签（契约数据形状，原 engine/security/gate/policies.py 迁入）──


class DataResidency(StrEnum):
    """数据驻留区域。契约数据形状（原 engine/security/gate/policies.py 迁入）。"""

    CN = "CN"
    EU = "EU"
    US = "US"


@dataclass(frozen=True)
class WorkspaceTag:
    """工作区安全标签。契约数据形状（原 engine/security/gate/policies.py 迁入）。

    每个工作区绑定一个 WorkspaceTag，基于 tag 的标志位
    + ToolSafetyMeta 做交叉校验。安全属性自描述——通过布尔标志位
    而非域标签（kind）驱动安全路由。

    标志位：
      allow_external_write: 是否允许外部写操作（默认 False，fail-closed）
    运维字段：
      sandbox_tier: 容器安全等级
      template_id: 容器模板标识（替代 kind 作为资源分配键）
    """

    workspace_id: str
    owner_id: str
    data_residency: DataResidency
    allow_external_write: bool = False
    sandbox_tier: SandboxTier = SandboxTier.STANDARD
    template_id: str = "standard-v1"
