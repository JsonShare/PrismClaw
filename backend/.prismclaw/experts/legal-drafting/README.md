# 法律文书专家（legal-drafting）

独立承担文书类型识别、模板选择、事实缺口梳理、草稿生成和一致性复核。交付物为待事实核对、证据审查及执业律师复核的草稿，不代表实体法律结论、程序期限、管辖或引用已经核验。

## 包内资产

- `agents/legal-drafting.md`：专家工作流程与固定交付结构。
- `skills/legal-document-drafting/`：起草流程、高频精简索引和模板使用规则。
- `skills/drafting-consistency/`：一致性复核技能及检查表。
- `references/templates/`：14 个分类、117 份 Markdown 模板／参考资料、117 份同名 Word 母版，以及完整 `index.md` 和 `templates.manifest.json`。
- `tests/cases.yaml`：正常起草、事实不足、材料矛盾、覆盖缺口、拒绝编造、高风险保全和一致性复核样例。

## 模板版本与来源记录

- 包版本：`1.0.0`；资产盘点日期：`2026-12-08`。
- 本包持有完整物理副本，运行时只解析本包内资源，不读取包外专家或中心模板目录。
- 每份 Markdown 与 Word 文件的路径、分类、摘要和历史来源语料记录在 `references/templates/templates.manifest.json`。其中 `source`、`source_sha256`、`source_corpus` 和 `generator` 仅用于来源追踪与完整性核对，不是运行时引用。
- 复制后由本包独立维护；后续修改应同步更新索引、manifest 摘要和本记录，不能假设其他包的更新会自动进入本包。
- 所有模板均须按具体事项、法域、程序阶段和现行有效规则复核；索引中的“参考资料”不得冒充专用文书模板。

## 固定尾注

AI 辅助生成，仅供事实整理与一般性参考，不构成正式法律意见。签署、对外发送或提交前，应由执业律师结合原始材料独立审查。
