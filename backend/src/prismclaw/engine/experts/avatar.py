"""专家头像 URL：包内相对路径 → 受保护的 HTTP 资源地址。

头像在前端只能以 URL 请求：包内相对路径（``avatars/expert.png``）落到站点根
会被 SPA 兜底成 index.html。而 URL 规则包含两段易错细节 —— 路由前缀与
mtime 版本号 —— 因此由本模块单点持有。API 层（专家目录 / 详情）与引擎层
（推荐门控候选）都从这里取，不允许各写一遍。
"""

from __future__ import annotations

from pathlib import Path

from prismclaw.engine.experts.loading.load_result import ExpertPackage
from prismclaw.engine.experts.manifest.expert_schema import (
    ExpertMember,
    ExpertPackageManifest,
)


def _root(package: ExpertPackage) -> Path:
    return (package.root_path or Path(package.path)).resolve()


def versioned_avatar_url(package: ExpertPackage, url: str, relative_path: str) -> str:
    """给头像 URL 附加文件 mtime 版本号。

    头像文件可被替换，URL 不带版本会让浏览器继续用旧图（曾出现专家团换图后
    仍显示旧头像）；带版本号后即可放心长缓存。文件缺失时不附加版本号 ——
    请求本就 404，无需区分版本。
    """
    try:
        stamp = int((_root(package) / relative_path).stat().st_mtime_ns)
    except OSError:
        return url
    return f"{url}?v={stamp}"


def expert_avatar_url(package: ExpertPackage, manifest: ExpertPackageManifest) -> str:
    """专家头像 URL —— 头像资源的唯一定位方式。

    头像文件路径完全由 ``manifest.avatar`` 决定，不做包内文件名猜测（旧的
    ``.plugin/icon.*`` 约定在所有包中都不存在）。前端按既有 ``?_token=`` 约定
    附加鉴权（``<img>`` 无法携带 Authorization 头）。
    """
    return versioned_avatar_url(
        package, f"/api/experts/{package.name}/avatar", manifest.avatar
    )


def member_avatar_url(package: ExpertPackage, member: ExpertMember) -> str:
    """成员头像 URL：与专家头像同一路由族与版本号规则。

    成员头像在包内是独立文件，路径由 manifest 的 ``members[].avatar`` 决定。
    """
    return versioned_avatar_url(
        package,
        f"/api/experts/{package.name}/members/{member.id}/avatar",
        member.avatar,
    )


__all__ = ["expert_avatar_url", "member_avatar_url", "versioned_avatar_url"]
