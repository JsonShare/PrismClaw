"""Security subsystem contracts.

Protocols for consent management, and policy / runtime-mode / signer data models.

契约数据形状（原 engine/security/consent/consent_gate.py 迁入）：
ConsentRecord / ConsentCheckResult。派生行为（过期判定等）留在 engine。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from pydantic import BaseModel, Field

# ── 同意记录数据形状（原 engine/security/consent/consent_gate.py 迁入） ──


@dataclass(frozen=True)
class ConsentRecord:
    """单次同意记录。"""

    consent_id: str
    session_id: str
    user_id: str
    purpose: str
    tool_name: str
    granted: bool
    scope: str = ""  # 数据范围限定（如 "phi_read_only", "prescription_submit"）
    workspace_id: str = ""
    created_at: float = field(default_factory=time.time)
    expires_at: float | None = None  # None=永不过期


@dataclass
class ConsentCheckResult:
    """ConsentGate 检查结果。"""

    allowed: bool
    reason: str = ""


class ConsentProtocol(Protocol):
    """
    Protocol for consent management — duck-typing compatible with
    security/consent_gate.ConsentGate.
    """

    def check(
        self,
        *,
        session_id: str,
        user_id: str,
        tool_name: str,
        declared_purposes: list[str],
        workspace_id: str = "",
    ) -> ConsentCheckResult:
        """Check whether consent exists for the given tool/purpose combination."""
        ...

    def grant(
        self,
        *,
        session_id: str,
        user_id: str,
        purpose: str,
        tool_name: str,
        scope: str = "",
        workspace_id: str = "",
        ttl_seconds: int | None = None,
    ) -> ConsentRecord:
        """Grant consent for a purpose/tool combination."""
        ...

    def revoke(self, consent_id: str) -> None:
        """Revoke a previously granted consent."""
        ...

    def list_active_consents(self, session_id: str, user_id: str) -> list[ConsentRecord]:
        """List all active consents for a session/user."""
        ...


# ── Policy / runtime-mode data models ──────────────────────────────────────


class AllowedToolsPolicy(BaseModel):
    allow_all: bool = True
    allowed_names: tuple[str, ...] = ()
    denied_names: tuple[str, ...] = ()

    def allows(self, tool_name: str) -> bool:
        if tool_name in self.denied_names:
            return False
        if self.allow_all:
            return True
        return tool_name in self.allowed_names


class RuntimeMode(BaseModel):
    stable_prefix_mode: bool = False
    discovery_mode: bool = True
    headless_mode: bool = False
    extra_flags: dict[str, bool] = Field(default_factory=dict)


# ── Signer Protocol ────────────────────────────────────────────────────────


@runtime_checkable
class SignerProtocol(Protocol):
    """签名协议 — 支持本地 Ed25519 和 HSM PKCS#11。"""

    def sign(self, payload: bytes) -> str:
        """对 payload 签名，返回 hex 编码的签名。"""
        ...

    def verify(self, payload: bytes, signature: str, key_version: str | None = None) -> bool:
        """验证签名。key_version=None 使用当前主密钥。"""
        ...

    @property
    def key_version(self) -> str:
        """当前密钥版本。"""
        ...

    @property
    def public_key_hex(self) -> str:
        """当前公钥（hex 编码）。"""
        ...
