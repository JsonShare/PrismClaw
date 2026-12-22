"""法律域 Bundle — 实现 DomainBundle Protocol。

三个阶段：

1. `on_build_infrastructure` — 本域没有自有数据表，不注册 store（空实现）。
2. `on_build_runtime` — 不注册工具 / 钩子 / 治理规则 / 技能。业务域不持有
   专家人格与技能正文（见 `docs/architecture/biz_domain/domain-bundle-design.md`）。
3. `on_build_lifecycle` — 注册「法律知识库」与「案件看板」REST 路由。

## 为什么知识库要注册域路由

知识库要检索 123 万个语料文件，前端不可能自己做到，必须有后端。
而核心不提供「调用某个 MCP 工具」的通用端点（这是刻意的：核心不做业务域
兼容逻辑）。因此由本域自己持有 MCP 客户端并暴露 REST —— 见
`services/knowledge_service.py` 顶部的说明。

文书起草仍然走 handoff，不经域后端，那部分不受影响。

Bundle 同时让核心能发现本域并输出菜单清单（`GET /api/domains/manifests`）。
若删掉它，前端只有「后端一个域都没返回」的降级路径才能注册本域。
"""

from typing import Any

from prismclaw.schema.services.domain import (
    DomainInfrastructureContext,
    DomainLifecycleContext,
    DomainManifest,
    DomainRuntimeContext,
)


class LegalBundle:
    """法律域 Bundle —— 目前只承载菜单与域身份。"""

    name = "legal"
    required_core_version = ">=0.1.0,<2.0.0"
    depends_on: list[str] = []
    task_store: Any | None = None  # Protocol 数据成员；本域无长任务 store

    async def on_build_infrastructure(self, ctx: DomainInfrastructureContext) -> None:
        """无自有持久化。"""
        return None

    def on_build_runtime(self, ctx: DomainRuntimeContext) -> None:
        """无工具 / 钩子；必须 commit 以完成两阶段注册。"""
        ctx.commit()

    def on_build_lifecycle(self, ctx: DomainLifecycleContext) -> None:
        """注册知识库与案件看板路由。

        prefix 写 `/api` 而不是空串：核心的 `web_router` 已经带 `/api` 前缀，
        但域路由是 `app.include_router(router, prefix=prefix)` 直接挂在 app 上，
        不经过 `web_router`，所以这里必须自己补 `/api`。
        """
        from ..api.case import router as case_router
        from ..api.knowledge import router as knowledge_router

        ctx.register_route(knowledge_router, prefix="/api")
        # 案件看板十五端点（设计 §6.1 + v9.3 文件管理）：与知识库同款注册方式与前缀。
        ctx.register_route(case_router, prefix="/api")

    def get_manifest(self) -> DomainManifest:
        """只读编译产物，菜单的唯一真实来源是 `scripts/compile/domains.yaml`。"""
        from .._manifest_generated import MANIFEST

        return MANIFEST
