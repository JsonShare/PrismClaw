"""法律域后端模块 — PrismClaw Legal Domain Bundle。

当前范围：**只有装配层**。

法律域的第一块功能是「文书起草」，它属于**前端收集 + 核心会话**的组合：
起草页把用户选定的文书类型与填写内容组装成一段纯文本，经
`frontend/src/domains/handoff.ts` 交给核心的「新建任务页」，由核心会话
（默认 Agent + 专家 / 技能）完成实际生成。域后端不参与生成，也不保存草稿。

因此本包只提供 `LegalBundle`（实现 `DomainBundle` Protocol），让核心通过
entry_points 发现本域并向 `GET /api/domains/manifests` 输出菜单。

入口不在包根再导出一层：`pyproject.toml` 的 entry point 直接指向
`subpackages.legal.integration.bundle:LegalBundle`，包根无需 `__getattr__`
转发（没有消费方，转发只会让人以为这里有一条稳定的公共 API）。

后续加入「法律知识库」等需要域自有数据的能力时，再按
`docs/architecture/biz_domain/domain-package-template.md` 增加
`api/ services/ persistence/ domain/ deploy/sql/`，不要提前铺空目录。
"""
