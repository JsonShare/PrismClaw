"""WorkspaceTag 的唯一构造入口。

工作区安全属性在持久化层只有一份（``workspaces.json``），运行期由本模块
物化成 :class:`WorkspaceTag`。所有下游（容器路由 ``template_id``、沙箱档位
``sandbox_tier``、RuleGate 的 ``allow_external_write`` 等）都从这一个对象取值，
避免同一份配置在不同地方各读一遍、各自漂移。

**为什么 template_id 由 sandbox_tier 推导，而不是独立配置**：
两者独立配置必然出现 ``tier=strict`` 但 ``template=standard-v1`` 这类错配——
工作区声称断网，请求却被路由到允许联网的容器。推导关系集中在
:data:`TIER_TO_TEMPLATE`，要改只改一处。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from prismclaw.engine.security.gate.policies import DataResidency, WorkspaceTag
from prismclaw.schema.content.workspace import SandboxTier

__all__ = [
    "TIER_TO_TEMPLATE",
    "build_workspace_tag",
    "deserialize_workspace_tag",
    "parse_sandbox_tier",
    "serialize_workspace_tag",
]

# 档位 → 容器模板。TIGHT 与 STANDARD 共用 standard 容器：两者的差异体现在
# bwrap 参数与 RuleGate 规则上，不需要独立镜像。
TIER_TO_TEMPLATE: dict[SandboxTier, str] = {
    SandboxTier.STANDARD: "standard-v1",
    SandboxTier.TIGHT: "standard-v1",
    SandboxTier.STRICT: "restricted-v1",
}

_DEFAULT_TIER = SandboxTier.STANDARD
_DEFAULT_RESIDENCY = DataResidency.CN


def parse_sandbox_tier(raw: object, *, default: SandboxTier = _DEFAULT_TIER) -> SandboxTier:
    """把持久化里的档位值解析成枚举；非法/缺失一律回落 ``default``。

    容错而非抛错是有意的：一条坏配置不应让整个工作区打不开。调用方若需要
    「非法即报错」的语义（如创建接口），应自行校验后再调用本函数。
    """
    if isinstance(raw, SandboxTier):
        return raw
    if isinstance(raw, str):
        try:
            return SandboxTier(raw)
        except ValueError:
            return default
    return default


def _as_bool(raw: object, *, default: bool) -> bool:
    """JSON 里的布尔既可能是 bool 也可能是 "true"/"false" 字符串。"""
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        lowered = raw.strip().lower()
        if lowered in ("true", "1", "yes"):
            return True
        if lowered in ("false", "0", "no"):
            return False
    return default


def build_workspace_tag(
    *,
    workspace_id: str,
    owner_id: str,
    meta: Mapping[str, Any] | None = None,
) -> WorkspaceTag:
    """从工作区持久化元数据构造 WorkspaceTag。

    Args:
        workspace_id: 工作区 id（请求里拿到的那个）
        owner_id: 属主用户 id
        meta: ``workspaces.json`` 中该工作区的记录；None 表示未配置

    缺失字段一律取 fail-safe 缺省：``sandbox_tier=standard``、
    ``allow_external_write=False``、``require_consent=True``。
    """
    data: Mapping[str, Any] = meta or {}
    tier = parse_sandbox_tier(data.get("sandbox_tier"))
    residency = _DEFAULT_RESIDENCY
    raw_residency = data.get("data_residency")
    if isinstance(raw_residency, str):
        try:
            residency = DataResidency(raw_residency)
        except ValueError:
            residency = _DEFAULT_RESIDENCY

    return WorkspaceTag(
        workspace_id=workspace_id,
        owner_id=owner_id,
        data_residency=residency,
        allow_external_write=_as_bool(data.get("allow_external_write"), default=False),
        require_consent=_as_bool(data.get("require_consent"), default=True),
        restrict_chat_sensitive_data=_as_bool(
            data.get("restrict_chat_sensitive_data"), default=True
        ),
        sandbox_tier=tier,
        template_id=TIER_TO_TEMPLATE[tier],
    )


def serialize_workspace_tag(tag: object | None) -> dict[str, Any] | None:
    """把 WorkspaceTag 压成可 JSON 传输的字段子集。

    只传 RuleGate 与路由真正读取的字段，不整包序列化——避免把内部字段
    无意间暴露到跨进程传输层。
    """
    if tag is None:
        return None
    fields: dict[str, Any] = {}
    for name in ("allow_external_write", "require_consent", "restrict_chat_sensitive_data"):
        value = getattr(tag, name, None)
        if isinstance(value, bool):
            fields[name] = value
    tier = getattr(tag, "sandbox_tier", None)
    if tier is not None:
        fields["sandbox_tier"] = getattr(tier, "value", str(tier))
    for name in ("workspace_id", "owner_id", "template_id"):
        value = getattr(tag, name, None)
        if isinstance(value, str):
            fields[name] = value
    return fields or None


def deserialize_workspace_tag(raw: object) -> WorkspaceTag | None:
    """从传输报文还原 WorkspaceTag；结构不对时返回 None。

    返回 None 的含义是「调用方未提供工作区标签」，RuleGate 会跳过 Rule 4、
    容器路由退回默认值——与历史行为一致，不会误拦。
    """
    if not isinstance(raw, dict):
        return None
    return build_workspace_tag(
        workspace_id=str(raw.get("workspace_id") or ""),
        owner_id=str(raw.get("owner_id") or ""),
        meta=raw,
    )
