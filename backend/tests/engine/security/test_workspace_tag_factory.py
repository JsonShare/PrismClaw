"""WorkspaceTag 工厂、档位收紧与 RuleGate 灰度。

锁定的不变量：

  1. ``template_id`` 由 ``sandbox_tier`` 推导，不存在「STRICT 却路由到
     联网容器」的错配；
  2. 交付层构造的标签能让 ``ws_kind()`` 真正返回非 ``__default__`` 的模板；
  3. RuleGate 的 ``tier_override`` 只收紧不放宽；
  4. Rule 4 在灰度关闭时只 warn 不拦截，开启后拦截。
"""

from __future__ import annotations

import pytest

from prismclaw.engine.runtime.agent.executor import _tighten_tier
from prismclaw.engine.security.gate import routing as routing_pkg  # noqa: F401
from prismclaw.engine.security.gate.routing import rule_gate as rg_mod
from prismclaw.engine.security.gate.routing.risk_router import (
    DataClassification,
    Reversibility,
    SideEffectScope,
    ToolSafetyMeta,
)
from prismclaw.engine.security.gate.workspace_tag_factory import (
    TIER_TO_TEMPLATE,
    build_workspace_tag,
    parse_sandbox_tier,
)
from prismclaw.engine.toolkit.builtin.shared_tool_helpers import ws_kind
from prismclaw.engine.toolkit.registry.tool_runtime import ToolContext
from prismclaw.schema.content.workspace import DataResidency, SandboxTier, WorkspaceTag

# ── 工厂 ──────────────────────────────────────────────────────────────


def test_strict_maps_to_restricted_container() -> None:
    tag = build_workspace_tag(
        workspace_id="medical", owner_id="alice", meta={"sandbox_tier": "strict"}
    )
    assert tag.sandbox_tier is SandboxTier.STRICT
    assert tag.template_id == "restricted-v1"


def test_standard_and_tight_share_standard_container() -> None:
    for raw in ("standard", "tight"):
        tag = build_workspace_tag(workspace_id="w", owner_id="u", meta={"sandbox_tier": raw})
        assert tag.template_id == "standard-v1"
    assert TIER_TO_TEMPLATE[SandboxTier.STANDARD] == TIER_TO_TEMPLATE[SandboxTier.TIGHT]


def test_defaults_are_fail_safe() -> None:
    tag = build_workspace_tag(workspace_id="w", owner_id="u", meta=None)
    assert tag.sandbox_tier is SandboxTier.STANDARD
    assert tag.template_id == "standard-v1"
    assert tag.allow_external_write is False


def test_invalid_tier_falls_back_to_standard() -> None:
    tag = build_workspace_tag(
        workspace_id="w", owner_id="u", meta={"sandbox_tier": "military-grade"}
    )
    assert tag.sandbox_tier is SandboxTier.STANDARD
    assert tag.template_id == "standard-v1"


def test_string_booleans_are_parsed() -> None:
    tag = build_workspace_tag(
        workspace_id="w",
        owner_id="u",
        meta={"allow_external_write": "true"},
    )
    assert tag.allow_external_write is True


def test_parse_sandbox_tier_accepts_enum_and_str() -> None:
    assert parse_sandbox_tier(SandboxTier.STRICT) is SandboxTier.STRICT
    assert parse_sandbox_tier("tight") is SandboxTier.TIGHT
    assert parse_sandbox_tier(object()) is SandboxTier.STANDARD


# ── 容器路由 ──────────────────────────────────────────────────────────


def test_ws_kind_returns_real_template_for_strict(tmp_path) -> None:
    """最能说明「容器路由已接线」的一步。"""
    tag = build_workspace_tag(
        workspace_id="medical", owner_id="alice", meta={"sandbox_tier": "strict"}
    )
    ctx = ToolContext(workspace_id="medical", workspace_path=tmp_path, workspace_tag=tag)
    assert ws_kind(ctx) == "restricted-v1"


def test_ws_kind_falls_back_without_tag(tmp_path) -> None:
    ctx = ToolContext(workspace_id="w", workspace_path=tmp_path)
    assert ws_kind(ctx) == "__default__"


# ── tier 收紧 ─────────────────────────────────────────────────────────


def test_tighten_never_relaxes() -> None:
    """配置 STRICT 时，TIGHT 覆盖不得把断网降回共享网络。"""
    assert _tighten_tier(SandboxTier.STRICT, SandboxTier.TIGHT) is SandboxTier.STRICT


def test_tighten_escalates() -> None:
    assert _tighten_tier(SandboxTier.STANDARD, SandboxTier.TIGHT) is SandboxTier.TIGHT


def test_tighten_without_override_keeps_current() -> None:
    assert _tighten_tier(SandboxTier.STANDARD, None) is SandboxTier.STANDARD


# ── RuleGate 灰度 ─────────────────────────────────────────────────────

_EXTERNAL_META = ToolSafetyMeta(
    SideEffectScope.EXTERNAL_WRITE, DataClassification.PUBLIC, Reversibility.REVERSIBLE
)


def _deny_tag() -> WorkspaceTag:
    return build_workspace_tag(workspace_id="w", owner_id="u", meta={"allow_external_write": False})


def test_rule4_observe_only_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rg_mod, "_workspace_tag_enforced", lambda: False)
    result = rg_mod.RuleGate._check_workspace_tag("send_email", _EXTERNAL_META, _deny_tag())
    assert result.allowed is True


def test_rule4_blocks_when_enforced(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rg_mod, "_workspace_tag_enforced", lambda: True)
    result = rg_mod.RuleGate._check_workspace_tag("send_email", _EXTERNAL_META, _deny_tag())
    assert result.allowed is False
    assert "external_write_deny" in result.reason


def test_rule4_allows_when_external_write_permitted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(rg_mod, "_workspace_tag_enforced", lambda: True)
    tag = build_workspace_tag(workspace_id="w", owner_id="u", meta={"allow_external_write": True})
    result = rg_mod.RuleGate._check_workspace_tag("send_email", _EXTERNAL_META, tag)
    assert result.allowed is True


def test_rule4_skips_without_tag() -> None:
    result = rg_mod.RuleGate._check_workspace_tag("send_email", _EXTERNAL_META, None)
    assert result.allowed is True


# ── 跨进程序列化往返 ──────────────────────────────────────────────────


def test_serialize_deserialize_roundtrip_preserves_enforcement_fields() -> None:
    """容器内 RuleGate 依赖这些字段；跨进程一圈后必须逐项一致。"""
    from prismclaw.engine.security.gate.workspace_tag_factory import (
        deserialize_workspace_tag,
        serialize_workspace_tag,
    )

    original = build_workspace_tag(
        workspace_id="medical",
        owner_id="alice",
        meta={
            "sandbox_tier": "strict",
            "allow_external_write": "true",
            "data_residency": "EU",
        },
    )
    wire = serialize_workspace_tag(original)
    assert wire is not None
    # data_residency 必须随 wire 一起传走（批 3 补漏）：跨进程重建不许恒回落 CN。
    assert wire["data_residency"] == "EU"
    restored = deserialize_workspace_tag(wire)
    assert restored is not None
    assert restored.allow_external_write is True
    assert restored.sandbox_tier is SandboxTier.STRICT
    assert restored.template_id == "restricted-v1"
    assert restored.workspace_id == "medical"
    assert restored.data_residency is DataResidency.EU


def test_serialize_none_is_none() -> None:
    from prismclaw.engine.security.gate.workspace_tag_factory import serialize_workspace_tag

    assert serialize_workspace_tag(None) is None


def test_deserialize_rejects_non_mapping() -> None:
    from prismclaw.engine.security.gate.workspace_tag_factory import deserialize_workspace_tag

    assert deserialize_workspace_tag(None) is None
    assert deserialize_workspace_tag("not-a-dict") is None
