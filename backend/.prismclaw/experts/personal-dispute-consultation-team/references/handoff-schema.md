# 阶段交接 Schema 使用说明

每次成员的核心结果是一个 handoff 对象。未启用 `submit_handoff` 的成员沿用旧 JSON envelope：把该对象直接放入 `handoff` 字段（JSON object，不是字符串），`summary` 写阶段摘要，关键追问同时列入外层 `open_questions`。已启用 `handoffSubmission: true` 的成员优先调用 `submit_handoff`：handoff 放在工具参数中，`summary` 是短摘要，关键追问只写入 `missing_facts_or_files`、`next_stage_questions` 等 handoff 字段；该工具不接收外层 envelope 的 `open_questions`，提交成功后不要重复输出整份 JSON。任何路径都不得把整份 YAML/JSON 转义成 `summary` 字符串，也不要输出 envelope 之外的 YAML 代码块。主理人从 handoff 读取完整结构。顶层 `schema_version` 固定为 `"1.0"`。身份、任务、状态、workflow 和 stage 为公共必填；下表其他统一数组按阶段需要提供，未涉及的可省略，若提供必须为数组，不得为凑字段重复生成长表格。完整证据表、计算表和报告写入 `outbox/` 并在 `artifact_refs` 登记，handoff 只保留下一阶段必需的小型结构。`gaps` 可在检索或材料缺口阶段省略，若提供则必须为数组。

## 统一字段

| 字段 | 类型 | 填写要求 |
|---|---|---|
| `schema_version` | string | `"1.0"` |
| `status` | string | `complete`、`partial`、`needs_user_input`、`needs_retry`、`insufficient_sources`、`blocked`、`changes_required` 等真实状态 |
| `agent_name` | string | 实际执行成员 ID，不得写未调用成员 |
| `task_goal` | string | 本阶段收到的目标 |
| `workflow` | string | W0–W4 或主理人给出的流程标识 |
| `stage` | string | intake、evidence、research、domain_family、domain_lending、domain_employment、report、quality_review |
| `confirmed_facts` | array | 仅用户明确陈述或实际材料支持的事实；对象含 `id`、`statement`、`source_refs`，可选 `branch_id` |
| `assumptions` | array | 为分析暂设的事实；对象含 `id`、`statement`、`depends_on`，参与互斥分支时另含 `branch_id`，不得混入确认事实 |
| `missing_facts_or_files` | array | 对象含 `item`、`impact`、`affected_outputs`、`blocking`、`question`；`blocking` 只作用于所列输出；已声明等待但 `affected_outputs` 缺失或为空时，内核无法证明其为局部等待，会按全局等待失败关闭；文件需写实际可读性 |
| `issues` | array | 本阶段识别的争点、待核问题；可含 `id`、`question`、`branch_id` |
| `claims` | array | 证据性或法律命题；法律命题须含 `id`、`text`、`source_ids`、`pinpoint`、`verification` |
| `evidence` | array | 证据项；含 `id`、`name`、`availability`、`source_ref`、`facts_supported`、`issues`、`weaknesses`、`lawful_next_step` |
| `sources` | array | 实际取得的来源；研究来源含 `id`、`title`、`authority_type`、`locator`、`url_or_path`、`retrieved_by`、`text_scope`、`validity` |
| `analysis` | array | 本阶段推理、要件对照、分支结论和计算；每项尽量带 `issue_id`、`branch_id`、`text` |
| `risks` | array | 对象含 `level`、`description`、`reason`、`action`；不得只给等级 |
| `options` | array | 路径对象含 `name`、`applies_if`、`benefits`、`costs`、`evidence_required`、`deadline_or_procedure`、`failure_scenarios` |
| `actions` | array | 对象含 `action`、`owner`、`materials`、`timing_basis`、`done_when`、`priority` |
| `unverified_items` | array | 无真实来源、效力不明或尚未核实的法律命题、日期、参数和地方规则 |
| `attorney_review_items` | array | 签署、提交、和解、保全、时效、管辖及其他需律师复核事项 |
| `conflicts_or_disagreements` | array | 事实矛盾、成员分歧、相反来源或裁判；保留双方依据，不投票消除 |
| `next_stage_questions` | array | 仅给下一责任阶段的具体问题；不直接联系其他成员 |
| `gaps`（可选） | array | 检索或材料缺口，含 `question`、`attempted`、`reason`、`next_step` |

## 分支约定

同一组互斥事实使用相同 `branch_id`，例如 `B-DELIVERY`，各假设使用不同 `id`。后续 `confirmed_facts`、`analysis`、`options` 和 `claims` 在适用时携带 `branch_id`。跨分支不得共用一个无条件结论。

## 来源约定

- `source_refs` 指向用户消息、上传文件名及页码／段落，或已有证据 ID。
- `source_ids` 只能引用本 handoff `sources` 中实际存在且唯一的 ID；跨阶段引用时可使用“成员阶段:来源 ID”，并在 `sources` 保留完整来源。
- `text_scope: snippet` 或 `snippet_only` 不得与 `verification: verified_original` 同时使用。
- 未取得真实来源的法律命题放入 `unverified_items`，不得创建空来源。

## 最小示例

```yaml
schema_version: "1.0"
status: needs_user_input
agent_name: intake-counsel
task_goal: 判断借贷咨询是否具备分析条件
workflow: W2
stage: intake
confirmed_facts:
  - id: F-001
    statement: 用户称曾向对方转账，金额和日期尚待核对
    source_refs: [user_message_1]
missing_facts_or_files:
  - item: 转账凭证及款项性质
    impact: 影响实际交付和借贷合意判断
    affected_outputs: [merits, amount]
    blocking: true
    question: 请提供转账日期、金额、备注及完整聊天上下文。
actions: []
next_stage_questions: []
```

JSON Schema 见 `references/handoff-schema.json`；包内 `scripts/validate_handoff.py` 做必填字段、数组、ID 和引用一致性检查，不验证内容真实性。
