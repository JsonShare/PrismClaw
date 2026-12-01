"""``seed_from_config`` 在表非空时的 bootstrap 密码告警。

背景：``seed_from_config`` 只在 ``users`` 表为空时写入，表非空直接返回。
但运维改了 ``PRISMCLAW_WEB_USER_BOOTSTRAP_ADMIN_PASSWORD`` 重启后，会以为
密码已更新，实际仍用旧密码（实测踩过，只能手工改库才能登录）。

这里锁住：表非空 + 密码不一致 → 必须告警；密码一致 → 不告警；
并且**任何情况下都不自动改密码**（自动覆盖会成为绕过审计的改密后门）。
"""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from prismclaw.infra.settings import WebSettings
from prismclaw.persistence.user.hashing import hash_password
from prismclaw.persistence.user.seed import seed_from_config


class _FakeUserStore:
    """固定返回 count / 用户行与认证结果的替身。"""

    def __init__(self, *, count: int, auth_ok: bool) -> None:
        self._count = count
        self._auth_ok = auth_ok
        self.seed_calls: list[str] = []
        self.set_password_calls: list[str] = []
        self.authenticate_calls = 0

    async def count(self) -> int:
        return self._count

    async def get_by_id(self, user_id: str) -> SimpleNamespace:
        if not self._auth_ok:
            # 密码不一致：返回一行哈希，由 verify_password 判否。
            return SimpleNamespace(id=user_id, password_hash=hash_password("stored"))
        return SimpleNamespace(id=user_id, password_hash=hash_password("same-password"))

    async def authenticate(self, identifier: str, password: str) -> SimpleNamespace:
        # 真实实现会累加 failed_attempts 并可能锁号，seed 绝不应调用它。
        self.authenticate_calls += 1
        raise AssertionError("seed 不得调用 authenticate")

    async def seed_insert(self, *, user_id: str, password: str, **_: object) -> bool:
        self.seed_calls.append(user_id)
        return True

    async def set_password(self, user_id: str, password: str) -> bool:
        self.set_password_calls.append(user_id)
        return True


def _settings() -> WebSettings:
    # 不依赖 channels.web.users：显式传空列表，避免读到仓库配置。
    return WebSettings.model_construct(users=[])


async def test_warns_when_bootstrap_password_differs(caplog: pytest.LogCaptureFixture) -> None:
    store = _FakeUserStore(count=3, auth_ok=False)
    with caplog.at_level(logging.WARNING):
        result = await seed_from_config(
            store,  # type: ignore[arg-type]
            _settings(),
            bootstrap_admin_id="admin",
            bootstrap_admin_password="new-password",
        )

    assert result["seeded"] is False
    assert result["reason"] == "table_not_empty"
    assert any("IGNORED" in r.message or "does not match" in r.message for r in caplog.records), (
        "表非空且 bootstrap 密码不匹配时必须告警，否则运维会以为改密成功"
    )


async def test_no_warning_when_bootstrap_password_matches(caplog: pytest.LogCaptureFixture) -> None:
    store = _FakeUserStore(count=3, auth_ok=True)
    with caplog.at_level(logging.WARNING):
        await seed_from_config(
            store,  # type: ignore[arg-type]
            _settings(),
            bootstrap_admin_id="admin",
            bootstrap_admin_password="same-password",
        )

    assert not [r for r in caplog.records if "does not match" in r.message]


async def test_never_mutates_password_when_table_not_empty() -> None:
    store = _FakeUserStore(count=3, auth_ok=False)
    await seed_from_config(
        store,  # type: ignore[arg-type]
        _settings(),
        bootstrap_admin_id="admin",
        bootstrap_admin_password="whatever",
    )

    assert store.seed_calls == [], "表非空时不得 seed 插入"
    assert store.set_password_calls == [], "不得自动改密——那会成为绕过审计的后门"
    assert store.authenticate_calls == 0, "探测不得走 authenticate——它会累加失败次数并锁号"


async def test_no_warning_when_bootstrap_not_configured(caplog: pytest.LogCaptureFixture) -> None:
    store = _FakeUserStore(count=3, auth_ok=False)
    with caplog.at_level(logging.WARNING):
        await seed_from_config(store, _settings())  # type: ignore[arg-type]

    assert not [r for r in caplog.records if "does not match" in r.message]


async def test_probe_failure_does_not_falsely_alarm(caplog: pytest.LogCaptureFixture) -> None:
    """读库失败说明"无法确认"，不能据此断言密码不一致、更不能谎报告警。"""

    class _BrokenStore(_FakeUserStore):
        async def get_by_id(self, user_id: str) -> SimpleNamespace:
            raise RuntimeError("db down")

    store = _BrokenStore(count=3, auth_ok=False)
    with caplog.at_level(logging.WARNING):
        await seed_from_config(
            store,  # type: ignore[arg-type]
            _settings(),
            bootstrap_admin_id="admin",
            bootstrap_admin_password="pw",
        )

    assert not [r for r in caplog.records if "does not match" in r.message]
    assert store.authenticate_calls == 0, "探测不得走 authenticate——它会累加失败次数并锁号"


async def test_warns_when_bootstrap_user_absent(caplog: pytest.LogCaptureFixture) -> None:
    class _MissingUserStore(_FakeUserStore):
        async def get_by_id(self, user_id: str) -> None:
            return None

    store = _MissingUserStore(count=3, auth_ok=False)
    with caplog.at_level(logging.WARNING):
        await seed_from_config(
            store,  # type: ignore[arg-type]
            _settings(),
            bootstrap_admin_id="admin",
            bootstrap_admin_password="pw",
        )

    assert [r for r in caplog.records if "not found in users table" in r.message]


async def test_seeds_when_table_empty() -> None:
    store = _FakeUserStore(count=0, auth_ok=False)
    result = await seed_from_config(
        store,  # type: ignore[arg-type]
        _settings(),
        bootstrap_admin_id="admin",
        bootstrap_admin_password="pw",
    )

    assert result["seeded"] is True
    assert store.seed_calls == ["admin"]
