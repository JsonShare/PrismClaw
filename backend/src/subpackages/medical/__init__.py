"""医疗域后端模块 — PrismClaw Medical Domain Bundle。

当前范围：**只有装配层**。

医学翻译与智能病历都采用「前端收集 + 核心会话」：翻译页把目标语言、原文与
交付要求，病历页把整理形态、病例资料与交付要求，分别组装成纯文本并附原始
文件，经 `frontend/src/domains/handoff.ts` 交给核心会话：

- `translation-med` + `translation-med:medical-translation`
- `record-med` + `record-med:panoramic-record-html`

域后端不参与翻译或病历整理，也不保存译文和病历。

因此本包只提供 `MedicalBundle`（实现 `DomainBundle` Protocol），让核心通过
entry_points 发现本域并向 `GET /api/domains/manifests` 输出菜单。

入口不在包根再导出一层：`pyproject.toml` 的 entry point 直接指向
`subpackages.medical.integration.bundle:MedicalBundle`，包根无需 `__getattr__`
转发（没有消费方，转发只会让人以为这里有一条稳定的公共 API）。

后续加入医学知识库等需要域自有数据的能力时，再按
`docs/architecture/biz_domain/domain-package-template.md` 增加
`api/ services/ persistence/ domain/ deploy/sql/`，不要提前铺空目录。
"""
