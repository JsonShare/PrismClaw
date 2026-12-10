---
name: evidence-matrix
name_zh: 商事证据矩阵与质证
description: >-
  建立证据目录、原件/原始载体定位、三性与证明目的分析、证据链和矛盾清单、合法补证及质证提纲。
  用于合同、股权、贸易争议的起诉应诉、证据交换、保全鉴定和反方复核。
category: 商事争议
---

# 商事证据矩阵与质证

## 输入与触发

接收案情 `issue_tree`、时间线、材料清单和对方证据（如有）。在需要评估举证充分性、整理证据目录、补证、质证或准备鉴定时启动。只基于实际取得或用户明确描述的材料工作；未读文件不得描述其内容。

## 工作步骤

1. **编号与清点**：每份证据分配 `E-001`，记录名称、形成时间、形成主体、来源/持有人、页数、版本、原件/复印件/电子数据、原始载体和文件哈希（如可计算）。
2. **要件映射**：按争点和待证事实组织，而非按文件类型堆砌。区分“证据本身真实”“能够证明某事实”“对方可能反驳”三个层次。
3. **三性与证明力**：分别评估真实性、合法性、关联性及证明力；对签章、授权、完整性、剪辑、提取过程、公证/时间戳、邮件头、聊天主体身份和上下文保留质疑。不得把“未公证”直接等同无效。
4. **证据链**：检查合同—订单—交付—验收—付款—发票—催告—解除/损失是否闭合；找出只有主张没有凭证的节点。对矛盾材料并列，不删除不利证据。
5. **对方视角**：预测否认签章/授权、否认收到、主张未验收、质量异议、抵销、减损、诉讼时效、主体不适格、电子数据不完整等攻击，并给回应或补证动作。
6. **补证优先级**：按“是否改变请求权/抗辩/金额/管辖”和取得难度排序，写明持有人、合法取得方式、替代证据和无法取得的后果。不得指导伪造、变造、删除、隐匿、串供或侵入他人系统。
7. **质证/鉴定**：对对方证据逐项写“认可/不认可及理由—待核原件—反证—申请调查/鉴定（如需要）”。质量、产能、损失、笔迹、印章、电子数据等专门问题只列鉴定事项、检材和证明目的，不代替鉴定机构下结论。

## 固定输出

统一交接的 `evidence[]` 每项建议包含：

```yaml
evidence_id: E-001
name: ""
source_or_holder: ""
location: ""
original_status: "original | copy | electronic | unknown"
formed_at: ""
issues: []
facts_to_prove: []
authenticity: "supported | disputed | unknown"
legality: "supported | disputed | unknown"
relevance: "strong | medium | weak | unknown"
opposing_attacks: []
contradictions: []
missing_requirements: []
```

`stage_payload` 另含 `evidence_gaps[]`、`collection_actions[]`、`cross_examination_outline[]`、`appraisal_questions[]`、`preservation_clues[]`。风险须附具体证据和理由，不只给等级或分数。

## 不负责与失败返回

- 不代替案情成员重建全部交易，不确认法条效力，不计算最终赔偿，不承诺法院采信。
- 关键证据缺失时继续完成可评估部分，同时在 `missing_facts_or_files` 和 `next_stage_questions` 说明影响；若核心材料不可读，状态设 `needs_input/partial`。
- 无法完成或工具失败时将 `execution.member_status` 设为 `failed` 并记录原因，由主理人只重试本成员或缺失项；业务仅部分完成时使用 `handoff.status: partial`，不要把业务状态写进 `execution.member_status`。

引用用户材料时使用“文件名 + 页码/条款/消息时间”；不能定位则标 `[待核验]`。所有取证和提交动作提示律师复核。
