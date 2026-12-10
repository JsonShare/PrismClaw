# 阶段交接格式

所有交接物使用共同信封，并保留 `protocol_version`。主理人检查以下必需字段；缺失时退回该成员补充一次，仍缺失则记为交接失败，不自行补写专业结论。

## H1 证据矩阵 — evidence-synthesis

```markdown
- query_or_material_scope: <研究问题、检索日期/范围或用户材料范围>
- retrieval_status: <成功有结果/成功零结果/服务失败/访问拒绝/未尝试，逐项>
- full_text_boundary: <题录/摘要/可读全文>

| evidence_id | study_id/duplicate_of | 设计与人群 | 干预/对照/暴露 | 随访与时点 | 终点及操作定义 | n/分母/效应量/CI | 模型与调整 | 来源定位与全文状态 | 局限/冲突 | 可支持的方案选择或参数 |
|---|---|---|---|---|---|---|---|---|---|---|

- supported_choices: <有直接证据支持的设计选择及适用条件>
- assumption_only_parameters: <只能作为假设的效应量、事件率等>
- evidence_gaps: <人群、终点、随访、间接性、方法质量等缺口>
```

## H2 临床意见与方案修订 — clinical-protocol

```markdown
| issue_id | 方案章节/原文定位 | 问题类型 | 临床意见与建议文本 | 依据/假设及来源 | 执行或安全影响 | 需复核角色 | 严重度 | 状态 |
|---|---|---|---|---|---|---|---|---|

- protocol_draft: <可合并的完整章节或明确标注的缺失章节>
- endpoint_operations: <每个终点的定义、时点、评估者、来源、未定处理>
- visit_flow: <访视、窗口、检查、退出和随访安排>
- safety_and_deviation: <不良事件、暂停、偏离和失访草案；待确认阈值单列>
```

## H3 统计分析计划与数据可行性 — biostatistics-reviewer

统计部分：

```markdown
- goal_and_estimand: <目标人群、条件、处理、终点、时点、汇总指标>
- analysis_sets: <ITT/改良 ITT/符合方案/安全性等定义及适用性>
- primary_analysis: <模型/检验、协变量、效应量、CI、alpha、方向与假设>
- secondary_sensitivity_missing_multiplicity: <逐项规则或不适用理由>
- sample_size: <设计、终点、alpha、power、分配、参数及来源、公式、N、失访、计算状态>
- limitations_and_conflicts: <与临床或证据意见的分歧及影响>
```

数据可行性部分：

```markdown
- evidence_received: <字典/样例/汇总/访问说明，版本与范围>
- connection_status: 未连接任何医院或研究数据库；仅分析所给材料

| required_variable | 用途/终点/时点 | 所需类型、单位、编码与关联键 | 已提供字段及定位 | 缺失/歧义/质量问题 | 可支持的分析 | 补充材料或验证 | 结论 |
|---|---|---|---|---|---|---|---|

- feasibility_conclusion: <支持/部分支持/不足以判断/不支持，并限定分析范围>
- not_verified: <记录级质量、完整性、权限、时间覆盖或真实可访问性>
```

## H4 伦理材料缺口 — ethics-reviewer

```markdown
- study_human_data_scope: <干预/行为/健康数据/样本/不明，及判断依据>
- reviewed_material_versions: <实际文件名、版本、日期；未提供不列已审>

| gap_id | 材料/条款 | 文件与版本定位 | 状态：缺失/内容缺口/版本冲突/待机构确认/建议改进 | 风险与方案影响 | 具体修订建议 | 严重度 | 确认方 |
|---|---|---|---|---|---|---|---|

- consent_check: <目的、流程、风险、受益、退出、隐私、二次使用、补偿、损害、联系等逐项>
- vulnerable_groups_and_special_scope: <适用线索、额外材料、待核实事项>
- committee_questions: <仅需机构确认的问题>
```

## H5 主理人任务单与最终汇总

任务单包含研究问题、版本、材料、假设、请求交付和阶段状态。最终汇总不得丢弃任何 `major` 项；对每个未决项保留负责人、所需材料和阻塞级别。成员原始意见与主理人汇编分开标识，不以“团队一致”掩盖未返回或未讨论的意见。
