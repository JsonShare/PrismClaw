"""legal api 层依赖 — 从 request.state 读取核心注入的用户身份。

核心在挂载域路由时统一注入鉴权依赖（`prismclaw.app._lifespan` →
`get_domain_user`）：验签后把 user_id 写入 `request.state.user_id`。
域端点只读该值，不 import 任何 auth 模块（c3 合同零豁免）。

fail-closed：state 里没有 user_id 说明请求未经核心挂载链路（或鉴权
依赖被绕过），一律 401，绝不降级为匿名可用。
"""

from __future__ import annotations

from fastapi import HTTPException, Request


def current_user_id(request: Request) -> str:
    """当前登录用户 id（FastAPI 依赖，域端点签名用 `Depends(current_user_id)`）。"""
    user_id = getattr(request.state, "user_id", None)
    if not isinstance(user_id, str) or not user_id:
        raise HTTPException(status_code=401, detail="Missing bearer token")
    return user_id
