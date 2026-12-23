"""个人域 Bundle — 实现 DomainBundle Protocol。

三个阶段：

1. `on_build_infrastructure` — 本域没有自有数据表，不注册 store（空实现）。
2. `on_build_runtime` — 不注册工具 / 钩子 / 治理规则 / 技能。业务域不持有
   专家人格与技能正文（见 `docs/architecture/biz_domain/domain-bundle-design.md`）。
3. `on_build_lifecycle` — 不注册路由：公众号写作全程走核心工作区文件接口，
   不经域后端。

Bundle 存在的唯一理由是让核心能发现本域并输出菜单清单
（`GET /api/domains/manifests`）。若删掉它，前端只有「后端一个域都没返回」
的降级路径才能注册本域；一旦仓库里存在第二个域，本域就会静默消失。
"""

from prismclaw.schema.services.domain import (
    DomainInfrastructureContext,
    DomainLifecycleContext,
    DomainManifest,
    DomainRuntimeContext,
)


class PersonalBundle:
    """个人域 Bundle —— 目前只承载菜单与域身份。"""

    name = "personal"
    required_core_version = ">=0.1.0,<2.0.0"
    depends_on: list[str] = []
    # Protocol 数据成员；本域无长任务 store。核心用 getattr(..., None) 读取，
    # 显式声明 None 是为了让「本域没有」这件事在代码里可见，而不是靠缺省。
    task_store = None

    async def on_build_infrastructure(self, ctx: DomainInfrastructureContext) -> None:
        """无自有持久化。"""
        return None

    def on_build_runtime(self, ctx: DomainRuntimeContext) -> None:
        """无工具 / 钩子；必须 commit 以完成两阶段注册。"""
        ctx.commit()

    def on_build_lifecycle(self, ctx: DomainLifecycleContext) -> None:
        """无路由：公众号写作不调域后端。"""
        return None

    def get_manifest(self) -> DomainManifest:
        """只读编译产物，菜单的唯一真实来源是 `scripts/compile/domains.yaml`。"""
        from .._manifest_generated import MANIFEST

        return MANIFEST
