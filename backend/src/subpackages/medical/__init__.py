"""医疗域后端模块 — PrismClaw Medical Domain Bundle。

当前范围：**只有装配层**。

医疗域的第一块功能是「医学翻译」，它属于**前端收集 + 核心会话**的组合：
翻译页把用户选定的语言方向、原文与交付要求组装成一段纯文本，经
`frontend/src/domains/handoff.ts` 交给核心会话（专家 `translation-med` +
技能 `medical-translation`）完成实际翻译。域后端不参与翻译，也不保存译文。

因此本包只提供 `MedicalBundle`（实现 `DomainBundle` Protocol），让核心通过
entry_points 发现本域并向 `GET /api/domains/manifests` 输出菜单。

入口不在包根再导出一层：`pyproject.toml` 的 entry point 直接指向
`subpackages.medical.integration.bundle:MedicalBundle`，包根无需 `__getattr__`
转发（没有消费方，转发只会让人以为这里有一条稳定的公共 API）。

后续加入「病历」「医学知识库」等需要域自有数据的能力时，再按
`docs/architecture/biz_domain/domain-package-template.md` 增加
`api/ services/ persistence/ domain/ deploy/sql/`，不要提前铺空目录。
"""
