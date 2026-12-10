# 病历质控专家团

包 ID：`record-quality-team`；类型：`team`；分类：`medical-quality/病历质控`。

- 主理人：`record-quality-lead`（质控统筹专家）
- 成员：`record-reviewer`（病历审查专家）、`medical-data-quality`（医疗数据质量专家）、`privacy-reviewer`（医疗隐私合规专家，仅披露、外发、共享或数据处理时加入）
- 交付：带原文位置、问题类型、严重度及理由、依据、修改建议、复检状态和来源成员的问题清单，以及冲突、材料缺口和逐轮复检记录。
- 契约：`.plugin/plugin.json` 与四个 Agent；字段结构见 `references/issue-schema.json`，最终结构见 `references/output-template.md`。
- 验证：`python scripts/validate_package.py` 做本包静态校验；仓库独立性审计另行运行。

## 范围边界

只审查用户选定且可读取的病历与数据。资料不足、必需成员失败或关键冲突未决时为 `blocked`，可保留已完成的局部发现，不编造缺失成员意见或完整通过结论。

本团不直接修改正式病历，不自动完成疾病或手术编码，不连接医院数据库，不作诊断治疗裁决、正式法律意见或官方质控结论。默认停用由部署启停策略控制，本包不修改该策略。

## 资产来源与清理

头像复制自旧团队包的通用视觉资产并按本团角色重命名；许可证原样保留。规则、模板和技能文本均按本团职责重写，不包含旧包运行时流程或包外依赖。
