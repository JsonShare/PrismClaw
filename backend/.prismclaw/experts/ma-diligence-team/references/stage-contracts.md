# 阶段输入输出契约

所有阶段使用 `handoff-schema.json`；未涉及的核心数组可省略，有内容时必须为数组，不得为凑字段重复生成空矩阵。完整台账、问题表和报告写入成员 `outbox/` 并登记到 `artifact_refs`；handoff 只保留下一阶段必需的小型结构、关键缺口和产物定位。`status` 必须真实，失败不得写成 `completed`。下一阶段优先接收前序产物定位及必要结构化字段，定向读取全文，不只接收主理人摘要。

## P0 范围与资料清单

**主责**：`diligence-lead`。

**输入**：用户目标、交易类型与标的（未知可空）、目标及子公司、法域/行业、时间表、数据室索引或文件。

**必做**：建立范围卡和数据室快照；按 `checklists/diligence-request-list.md` 发清单；记录版本、截止时间、文件可读性、应审/已审口径；识别上市、金融、强监管、国资、外资、跨境及外部专业边界。

**输出 `stage_payload`**：`deal_context`、`dataroom_snapshot`、`request_list`、`initial_missing_files`、`scope_limitations`、`critical_questions`、`workflow_plan`。

**暂停条件**：缺少的事实会根本改变交易标的、法域、审批或责任主体时，提出最小一组关键问题；可按互斥假设推进的不暂停。用户拒绝补充时记录限制并继续可完成部分。

## P1 分领域审阅

**主责**：`corporate-counsel`、`contract-counsel`、`employment-counsel`、`ip-counsel`、`privacy-counsel`、`regulatory-counsel`；`ma-counsel` 从交易结构和重大风险分配角度参与。

**输入**：P0 完整范围卡、数据室版本和索引、实际文件、交易假设、重要性/覆盖率口径、前序补充文件。

**输出 `stage_payload` 公共字段**：`reviewed_sources`、`review_coverage`、`findings`、`missing_files`、`contradictions`、`domain_specific_register`。

每条 `findings` 至少含：

```yaml
issue_id: "DOMAIN-001"
title: ""
entity: ""
facts: ""
source_refs: [{"source_id": "S-001", "locator": "V3/01-corporate/a.md#第3.2条"}]
dates_and_versions: []
severity: "阻断|高|中|低|待核实"
severity_reason: ""
uncertainties: []
missing_evidence: []
remediation: ""
deal_mapping: ""
attorney_review: ""
```

**验收**：事实与假设分开；每项等级有理由和定位；未提供文件对应缺失和待核实；不得从抽样推及全部；外部专业结论不虚构。

## P2 法律核验、矛盾复核与交易映射

**主责**：`research-counsel` 核验具体命题；`ma-counsel` 负责条款、赔偿、托管、CP 与交割映射；原领域成员仅在需要新事实或专门复核时参与。

**输入**：P1 完整问题表、待核验命题、矛盾和分歧、实际交易文本（如有）、时间表。

**输出**：`research_questions`、真实 `sources` 与 `claims`、`contrary_authorities`、`failed_attempts`、`term_mapping`、`representations_warranties`、`special_indemnities`、`escrow_and_payment`、`conditions_precedent`、`closing_deliverables`、`post_closing_covenants`、`unresolved_deal_points`。

**验收**：法律命题与来源一一对应；无来源进入 `unverified_items`；已读协议义务与建议保护分开；商业参数不被擅自填成确定数值；审批状态区分可能触发、待核验和已取得。

## P3 报告整合

**主责**：`report-counsel`。

**输入**：P0–P2 全部完整交接、来源台账、执行失败记录、成员分歧和用户身份。

**输出**：符合 `output-schema.md` 的报告及 `issue_register`、`red_flag_register`、`missing_file_log`、`contradiction_log`、`source_register`、`disagreement_log`、`closing_checklist`、`post_closing_remediation`、`external_specialist_referrals`、`review_queue`。

**验收**：主体/金额/日期/版本一致；重复问题保留来源；风险等级不被擅改；未执行领域显著披露；报告不保证交易结果。

## P4 主理人验收与停止

**主责**：`diligence-lead`。

**输入**：P3 报告、各成员执行状态和未决事项。

**输出**：用户可见摘要、完整交付物、实际完成成员、失败/未启动阶段、关键追问、律师复核队列和下一步。

**停止**：交付契约满足即停止。只有会改变风险结论的新文件、新来源或具体矛盾才最小退回；无新材料的争议不无限循环。

## 单成员直调

适用于“只看控制权变更条款”“只核验某许可”“只整理缺失清单”等窄任务。输入可直接来自用户和指定文件；成员实际执行后必须调用 `submit_handoff`，将完整 handoff 放入工具的 `handoff` 对象，`summary` 只写阶段摘要，真实 `outbox/` 文件列入 `artifact_refs`。关键缺口放入 handoff 的 `missing_facts_or_files` 和 `next_stage_questions`，不要用最终文本 envelope、外层 `open_questions` 或转义进 `summary` 的 YAML/JSON 代替工具提交。提交被接受后立即停止。主理人不得把直调扩展成全团审查，也不得在最终声称完成未调用领域的完整尽调。
