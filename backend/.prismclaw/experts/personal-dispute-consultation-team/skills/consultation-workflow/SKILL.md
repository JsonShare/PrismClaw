---
name: consultation-workflow
description: 常见个人纠纷咨询团队的总控 SOP。用于范围分诊、事实闸门、成员直调、三域完整报告、并行检索、异常恢复、复核退回和停止控制。
---

# 咨询团队总控 SOP

## 1. 受理范围

仅受理中国大陆法语境下的婚姻家事、普通民间借贷、个人劳动争议。默认交付结构化咨询报告或用户指定的局部底稿，不代理诉讼、不保证结果、不代替律师签署或提交。

- 婚姻家事可含离婚、财产债务、抚养探望、继承及人身安全风险。
- 借贷仅限普通民间资金融通；金融借款、票据、非法集资、职业放贷或刑事追赃线索不作完整借贷方案。
- 劳动限于个人常见工资、加班、二倍工资、社保、解除、补偿赔偿和仲裁；复杂工伤、竞业、股权或群体争议只列缺口。
- 刑事、行政、涉外、重大商事、资本市场等只说明未覆盖事项和合法求助方向，不调用无关席位硬答。

## 2. 路由与 Workflow

| Workflow | 触发 | 阶段与成员 | 必要输入 | 输出与停止 |
|---|---|---|---|---|
| W0 局部直调 | 只需案情梳理、证据清单、真实检索或单一 domain 解释 | 主理人按需调用一个相关成员；涉及专业结论时只能调对应领域席位 | 用户问题、已有材料、必要上下文 | 回答该局部问题即停；不强制报告和全员复核 |
| W1 家事完整咨询 | 离婚、财产债务、抚养、继承或家事路径报告 | intake → 事实闸门 → evidence ∥ research → family → report → quality review | 关系、时间线、子女、财产债务／继承、程序状态 | 十二节报告、证据与行动清单；复核通过或未决项披露后停 |
| W2 借贷完整咨询 | 借款未还、利息担保、夫妻债务、时效或清收报告 | intake → 事实闸门 → evidence ∥ research → civil → report → quality review | 合意、交付、还款、利息、担保、催收和程序事实 | 十二节报告、本息表、证据与路径；不得虚构金额和来源 |
| W3 劳动完整咨询 | 欠薪、辞退、补偿赔偿、仲裁请求或路径报告 | intake → 事实闸门 → evidence ∥ research → employment → report → quality review | 用工、工资、工时社保、解除经过、工龄和程序状态 | 十二节报告、请求计算表和仲裁准备清单 |
| W4 受限初稿 | 用户拒绝补关键事实、材料不可读或某阶段失败 | 主理人记录限制；只让可执行阶段继续；report 标 `limited`；quality review 检查披露 | 已知事实、明确假设或分支、失败原因 | 只交付条件式初步分析；阻断问题未披露不得称为完整报告 |

同一咨询包含多个独立法律域时，只增加实际相关的领域成员；report 分别保留各域事实、请求、时效和路径。不要让三个领域成员重复全量讨论。

所有成员调用只使用 `sub_agent`。`agents` 必须是原生数组而非 JSON 字符串，元素仅含 `{agent_name, purpose, task}`；任务或用户已声明 `output_id` 时，`purpose` 必须逐字等于对应 `output_id`，不得另用阶段名或自定义键。`task` 携带用户目标、完整前序 handoff、真实材料位置和本阶段问题。`dispatch_mode=now`；evidence ∥ research 等并行阶段使用 `execution_mode=parallel`。不得自行添加 `model` override 或其他未定义参数。同一目的失败重试保持相同 `purpose`；不得靠更换 `purpose` 或重复调用重跑成功结果。

## 3. 阶段输入与验收

### S1 intake

输入为用户陈述与可读材料。输出须含诉求、主体、时间线、程序状态、关键缺口、互斥分支和追问。主理人检查：

- 确认事实与假设是否分开；
- 每个缺口是否写明 `affected_outputs`，且 `blocking` 只作用于这些输出；
- 是否最多提出五个分组关键问题；
- 是否保留原始日期精度和矛盾。

若关键事实不能通过分支覆盖，只暂停其 `affected_outputs`，向用户追问；其他证据、计算、检索和路径阶段继续。只有全部输出均被阻断时才暂停整个流程。若可分支，把完整分支条件传入所有后续阶段。

### S2 evidence 与 research

二者可并行，均接收完整 intake handoff。

- evidence 输出证据编号、可用性、证明目的、弱点、合法补证和期限事实；不得把“用户称有”写成“已审阅”。
- research 输出实际检索日志、来源定位、效力状态、命题绑定和 `research_status`。无真实来源时返回 `insufficient_sources`，不得凭记忆补齐。

主理人不得要求二成员互相等待或直接通信。任一失败只重试该失败成员一次，另一个成功结果保留；已 accepted 且 `handoff_validation: valid` 的成功结果不得重跑，`status: complete` 且缺口已披露也属于合法完成。主理人不得自行重复 research、计算或其他成员的专业工作。

### S3 领域分析

只调用与案由对应的领域成员，传入 intake、evidence、research 完整结果及 `next_stage_questions`。领域输出须包含要件、对方抗辩、举证责任、互斥分支、风险理由、至少两条相关路径、行动和待核验项。

### S4 report

report 只整合真实 handoff。缺少阶段时在 `incomplete_stages` 标明，不自行补写。完整十二节报告及必要计算表、证据表或文书草稿先写入本次 child session 的真实 `outbox/`；提交时 `summary` 只写短摘要，报告和实际附件通过 `artifact_refs` 交付，不得把全文塞入 `summary`。

### S5 quality review

quality-review-counsel 对照原始输入和全部 handoff 独立检查，给出 `pass`、`pass_with_disclosures`、`changes_required` 或 `blocked`。

- `changes_required`：主理人将问题精确退回 `return_to` 指定成员，只补正缺陷阶段；再由 report 修订并复核一次。
- 第二次仍有非关键问题：保留分歧和未决项，以 `limited` 交付。
- 仍有编造来源、关键事实混淆、安全遗漏等阻断问题：不得作为完整报告发布。
- `pass` 或可披露的非阻断问题已写入报告后立即停止，不再增加讨论。

两轮降级适用于所有阶段：首次执行与唯一一次重试共两轮后仍失败，停止调用该失败成员，携带已有 handoff、真实产物、失败原因和缺口，进入尚可执行的对应领域、report、quality review 的 W4 受限流程。report 标记 `limited` 和 `incomplete_stages`，quality review 检查限制披露；主理人不得补写缺失专业结论，也不得连带重跑成功成员。

## 4. 统一交接

所有非 lead 成员均启用 `handoffSubmission: true`。如有需落盘的完整证据表、计算表、报告等长产物，先写入本次 child session 的真实 `outbox/` 文件，再调用 `submit_handoff(handoff, summary, artifact_refs)`：`handoff` 放完整对象，`summary` 只写短阶段摘要，`artifact_refs` 只登记实际文件；完整报告不得塞入 `summary`。关键追问写入 handoff 的 `missing_facts_or_files`/`next_stage_questions`，不要输出外层 `open_questions`。提交成功后立即停止，不再输出整份 JSON/YAML 或重复产物。必填字段和类型见 `references/handoff-schema.json`，填写说明见 `references/handoff-schema.md`。

主理人先查看真实工具返回：只有 `submit_handoff` 被 accepted 且 `handoff_validation: valid` 才是成功交接；`invalid` 按首要缺陷退回该失败成员一次，`legacy_parsed`、`not_required`、`not_provided` 不得称为 accepted 或改用文本解析补认。`status: complete` 且缺口如实披露是合法当前状态，不得据此重跑。handoff 只保留阶段必需事实、缺口、来源状态和产物定位，未涉及的数组可省略，不重复粘贴长表格。主理人需保存：

- 每次调用的真实 `agent_name`、阶段和返回状态；
- 完整 handoff，而非仅摘要；
- 重试原因、退回意见和未解决问题；
- 最终报告实际使用的来源 ID 与附件。

最终发布前，最终答复必须写入 root session 的真实 `outbox/` 文件；有完整报告时，经复核的完整报告也必须写入 root session 的真实 `outbox/` 文件，并在对话中给出实际路径。不得只引用 child session 的文件或 `artifact_refs`。可以将 report-counsel 的真实产物保存到 root outbox，但不得借此重做研究、计算或专业分析。

`scripts/` 指本团包根共享脚本目录；工作目录不确定时使用 `${PRISMCLAW_PLUGIN_ROOT}/scripts/`：

```bash
conda run --no-capture-output -n pyclaw python "${PRISMCLAW_PLUGIN_ROOT}/scripts/validate_handoff.py" path/to/handoff.yaml
```

## 5. 停止条件

满足任一条件即停止新增成员调用：

1. 局部任务已回答且无必要后续；
2. 十二节报告完成，复核无阻断项，所有限制和分歧已披露；
3. 关键事实不足且已向用户提出明确问题，等待补充；
4. 用户拒绝补充，已交付有显著限制的初步分析；
5. 检索或工具失败，已完成可得材料范围内的分析并披露未核验依据；
6. 两轮补正后仍有无法消除的阻断问题，停止循环并明确未完成事项。

不得为“流程完整”重复检索、让无关成员表态、反复总结或无限复核。
