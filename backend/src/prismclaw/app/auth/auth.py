from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request

from prismclaw.app.web.deps import get_web_deps
from prismclaw.infra.settings import WebSettings


def _base64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _base64url_decode(s: str) -> bytes:
    padding = 4 - len(s) % 4
    if padding != 4:
        s += "=" * padding
    return base64.urlsafe_b64decode(s)


def create_jwt(user_id: str, secret: str, expires_in: int = 86400) -> str:
    header = _base64url_encode(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    now = int(time.time())
    payload = _base64url_encode(
        json.dumps({"sub": user_id, "iat": now, "exp": now + expires_in}).encode()
    )
    signature = _base64url_encode(
        hmac.new(secret.encode(), f"{header}.{payload}".encode(), hashlib.sha256).digest()
    )
    return f"{header}.{payload}.{signature}"


def verify_jwt(token: str, secret: str) -> str | None:
    """Return *user_id* (``sub`` claim) if token is valid, else ``None``."""
    parts = token.split(".")
    if len(parts) != 3:
        return None
    header_b64, payload_b64, sig_b64 = parts

    expected_sig = hmac.new(
        secret.encode(),
        f"{header_b64}.{payload_b64}".encode(),
        hashlib.sha256,
    ).digest()

    try:
        actual_sig = _base64url_decode(sig_b64)
    except Exception:
        return None

    if not hmac.compare_digest(expected_sig, actual_sig):
        return None

    try:
        payload = json.loads(_base64url_decode(payload_b64))
    except Exception:
        return None

    exp = payload.get("exp")
    if isinstance(exp, (int, float)) and time.time() > exp:
        return None

    sub = payload.get("sub")
    return sub if isinstance(sub, str) else None


def get_current_user(request: Request) -> str:
    """FastAPI dependency — extract Bearer token, verify, return user_id.

    Supports both Authorization header and _token query param (for file downloads).
    """
    settings: WebSettings = get_web_deps(request).web_settings
    auth_header = request.headers.get("authorization", "")
    token: str | None = None

    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:]
    else:
        token = request.query_params.get("_token", "")

    if not token:
        raise HTTPException(status_code=401, detail="Missing bearer token")

    user_id = verify_jwt(token, settings.jwt_secret)
    if user_id is None:
        raise HTTPException(status_code=401, detail="Invalid or expired token")
    return user_id


def get_domain_user(request: Request, user_id: str = Depends(get_current_user)) -> str:
    """域路由统一鉴权依赖（挂载域路由时经 include_router 注入）。

    验签后把 user_id 写入 request.state——域端点只读该值，不 import 任何
    auth 模块（c3 零豁免的落地机制）。挂载级依赖保证所有域路由 fail-closed：
    未登录一律 401，域侧无需逐端点声明。
    """
    request.state.user_id = user_id
    return user_id


def mount_domain_routers(app: FastAPI, routers: list[tuple[APIRouter, str]]) -> None:
    """按生产链路挂载业务域路由，并注入统一鉴权依赖。

    测试必须复用本函数挂载域路由，避免手工 include_router 与 _lifespan
    的鉴权装配漂移；域内仍可在 router/endpoint 级声明 current_user_id。
    """
    for router, prefix in routers:
        app.include_router(
            router,
            prefix=prefix,
            dependencies=[Depends(get_domain_user)],
        )
