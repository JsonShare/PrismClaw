"""个人域后端模块 — PrismClaw Personal Domain Bundle。

当前范围：**只有装配层**。

公众号写作采用「纯前端 + 核心工作区」：一篇文章 = 一个核心工作区
（`article-<8hex>`），正文、元数据与图片全部落在工作区文件里，域后端不参与
读写，也不保存任何业务数据。

因此本包只提供 `PersonalBundle`（实现 `DomainBundle` Protocol），让核心通过
entry_points 发现本域并向 `GET /api/domains/manifests` 输出菜单。

入口不在包根再导出一层：`pyproject.toml` 的 entry point 直接指向
`subpackages.personal.integration.bundle:PersonalBundle`，包根无需 `__getattr__`
转发（没有消费方，转发只会让人以为这里有一条稳定的公共 API）。

后续加入需要域自有数据的能力时，再按
`docs/architecture/biz_domain/domain-package-template.md` 增加
`api/ services/ persistence/ domain/ deploy/sql/`，不要提前铺空目录。
"""
