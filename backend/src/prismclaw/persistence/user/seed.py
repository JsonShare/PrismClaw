from __future__ import annotations

import logging
from typing import Any

from prismclaw.infra.settings import WebSettings
from prismclaw.persistence.user.hashing import verify_password
from prismclaw.schema.storage.storage_types import UserStore

logger = logging.getLogger(__name__)


async def seed_from_config(
    user_store: UserStore,
    web_settings: WebSettings,
    *,
    bootstrap_admin_id: str = "",
    bootstrap_admin_password: str = "",
) -> dict[str, Any]:
    """One-time migration: populate the ``users`` table from config.

    Runs only when the table is empty. Plaintext config passwords are
    re-hashed (never stored as-is). Returns a summary for logging.

    Seed order:
      1. ``bootstrap_admin_id`` / ``bootstrap_admin_password`` env vars
         (preferred for cloud — keeps secrets out of the config file).
      2. ``channels.web.users`` from ``backend/configs/server.yaml`` (legacy).

    After the first successful seed the config ``users`` block is ignored for
    authentication and may be removed.

    Concurrency: inserts use ``ON CONFLICT (id) DO NOTHING`` (Postgres) so
    that multiple workers starting simultaneously against a shared database
    will not race on primary-key conflicts.  The ``count() > 0`` check is a
    fast-path optimisation, not a correctness gate.
    """
    if await user_store.count() > 0:
        await _warn_if_bootstrap_password_ignored(
            user_store, bootstrap_admin_id, bootstrap_admin_password
        )
        return {"seeded": False, "reason": "table_not_empty", "created": []}

    created: list[str] = []

    if bootstrap_admin_id and bootstrap_admin_password:
        inserted = await user_store.seed_insert(
            user_id=bootstrap_admin_id,
            password=bootstrap_admin_password,
            nickname=bootstrap_admin_id,
        )
        if inserted:
            created.append(bootstrap_admin_id)

    for u in web_settings.users or []:
        inserted = await user_store.seed_insert(
            user_id=u.id,
            password=u.password,
            nickname=u.id,
        )
        if inserted:
            created.append(u.id)

    return {"seeded": bool(created), "reason": "ok", "created": created}


async def _warn_if_bootstrap_password_ignored(
    user_store: UserStore,
    bootstrap_admin_id: str,
    bootstrap_admin_password: str,
) -> None:
    """表非空时 bootstrap 密码完全失效，但改了 env 的运维不会得到任何反馈。

    实测踩过：改了 ``PRISMCLAW_WEB_USER_BOOTSTRAP_ADMIN_PASSWORD`` 重启，
    以为密码已更新，实际仍用旧密码，只能手工改库才能登录。

    只告警、**不自动改密码**——自动覆盖会让"改 env 重启"变成一条绕过审计的
    改密后门，也会抹掉运维手工轮换过的密码。

    **不能调用 ``user_store.authenticate``**：它在密码错误时会累加
    ``failed_attempts``，达到阈值即锁定账号。用错误的 env 密码探测，等于每次
    启动都替攻击者记一次失败登录，重启数次就能把 admin 锁死。这里读
    ``password_hash`` 走纯校验，无任何写副作用。
    """
    if not bootstrap_admin_id or not bootstrap_admin_password:
        return
    try:
        user = await user_store.get_by_id(bootstrap_admin_id)
    except Exception:
        # 读库失败说明"无法确认"，不能据此断言密码不一致，交给数据库自身日志。
        logger.debug("bootstrap password probe failed", exc_info=True)
        return
    if user is None:
        logger.warning(
            "bootstrap admin %r not found in users table; the env vars "
            "PRISMCLAW_WEB_USER_BOOTSTRAP_ADMIN_ID/PASSWORD are being IGNORED "
            "(bootstrap only applies to an empty users table).",
            bootstrap_admin_id,
        )
        return
    if verify_password(bootstrap_admin_password, user.password_hash):
        return
    logger.warning(
        "bootstrap admin password in env does not match stored hash for %r; "
        "bootstrap only applies to an empty users table, so the env var is being "
        "IGNORED. Rotate the password via the API instead of the env var.",
        bootstrap_admin_id,
    )
