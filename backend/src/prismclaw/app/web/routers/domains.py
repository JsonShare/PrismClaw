"""域模块 API — 前端菜单/页面描述 + 加载状态查询。"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Request

from prismclaw.engine.foundation.domain_registry import DomainRegistry

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/domains", tags=["domains"])


@router.get("/manifests")
async def get_domain_manifests(request: Request) -> list[dict[str, Any]]:
    """返回所有已加载域的前端描述（菜单、页面、图标）。"""
    bundles = getattr(request.app.state, "domain_bundles", None) or []
    manifests: list[dict[str, Any]] = []
    for bundle in bundles:
        try:
            manifest = bundle.get_manifest()
            manifests.append(
                {
                    "key": manifest.key,
                    "label": manifest.label,
                    "icon": manifest.icon,
                    "path": getattr(manifest, "path", ""),
                    "menus": [
                        {
                            "key": m.key,
                            "label": m.label,
                            "icon": getattr(m, "icon", ""),
                            "parent": getattr(m, "parent", ""),
                            "group": getattr(m, "group", ""),
                        }
                        for m in manifest.menus
                    ],
                    "pages": [
                        {
                            "key": p.key,
                            "path": p.path,
                            "js_asset": p.js_asset,
                            "css_asset": p.css_asset,
                        }
                        for p in manifest.pages
                    ],
                }
            )
        except Exception as e:
            # 一个域坏掉不连累其他域，所以这里仍然跳过它；但不能只留一条日志——
            # 前端看到的是「菜单里凭空少一项」，没有任何可查的地方。写进
            # registry.errors，GET /api/domains/status 就能看到是哪一步坏的。
            logger.exception("Failed to serialize domain manifest for bundle %s", bundle)
            registry = getattr(request.app.state, "domain_registry", None)
            if isinstance(registry, DomainRegistry):
                registry.record_error(bundle.name, f"manifest: {e}")
    return manifests


@router.get("/status")
async def get_domain_status(request: Request) -> dict[str, str]:
    """返回域加载状态（含错误信息）。"""
    registry = getattr(request.app.state, "domain_registry", None)
    if not isinstance(registry, DomainRegistry):
        return {}
    return registry.errors
