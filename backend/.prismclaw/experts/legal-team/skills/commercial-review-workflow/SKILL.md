---
name: commercial-review-workflow
name_zh: 合同审查工作流
description: >
  合同审查工作流入口。覆盖通用合同审查、NDA、SaaS/MSA、供应商协议、修订历史、对方条款回函、升级红灯条款七块。触发条件：'合同审查'、'审合同'、'review contract'、'NDA'、'MSA'、'SaaS 协议'、'供应商合同'。
category: 商事合同
---

# commercial-review-workflow

## 场景分流

按用户意图匹配以下场景，严格按声明顺序调用对应原子技能：

**通用合同审查**
没有匹配模板的任意商事合同审查。
→ `skills/contract-law-playbook/references/commands/review.md`

**NDA 保密协议审查**
单向/双向 NDA、互密协议。
→ `skills/nda-review/`

**SaaS / MSA 主服务协议审查**
SaaS 订阅、长期主服务/框架协议。
→ `skills/saas-msa-review/`

**供应商/采购/Vendor 协议审查**
采购/供应商/vendor agreement 模板。
→ `skills/vendor-agreement-review/`

**合同修订历史对比**
收到对方 redline，做多轮版本差异追踪。
→ `skills/contract-law-playbook/references/commands/amendment-history.md`

**对方条款/反要约回函建议**
回应对方 markup 及变更建议时的策略与回文。
→ `skills/contract-law-playbook/references/commands/review-proposals.md`

**红灯条款升级 / Escalation**
触发禁止条款或重大风险，需升级到资深法务或外部律师。
→ `skills/contract-law-playbook/references/commands/escalation-flagger.md`

若场景模糊，先向用户澄清匹配哪一分支，不要盲跳步骤。

---

## 审查结论与团队交接

### 来源标注

所有结论应能追溯到合同条款或已核验材料。引用合同、法规、通信原文时，格式为：
`[序号] 文件名:行号或条款号 | 原文片段`。未经核实的法条、案号、期限不得写成确定结论。

### 团队 findings 语义

合同类意见写入 `handoff.findings` 时，遵循 `legal-workflows` 的团队模型：
`issue_id`、`domain`、`severity`、`conclusion`、`basis`、`source_ids`、`verification`、
`recommendation`、`owner`、`deadline`。它服务于 Lead 的跨专业汇编，**不是**
`submit_document_review` 的合同 DTO；不要把 `issue_id` 改成 `id`、把 `blocker/info`
改成 `high/medium/low`，也不要编造 `anchor.quote`。

来源定位必须来自实际审查材料，不得用编造的页码、段落号、字符偏移或 `source_ids` 冒充已核验原文。
Lead 若未来需要统一生成 Word/PDF，必须另有显式映射、跨成员去重/冲突处理和 root 提交设计；
当前不得直接把团队 findings 改名后调用 `submit_document_review`。

### 交付边界

你是团队成员，不是 root 会话的最终交付者：

1. 完成后调用 `submit_handoff`，把 findings、缺口、冲突和来源交给主理人；只有 `accepted` 才算交接完成。最小完整身份字段包括 `from_agent`、`to_agent`、`task_goal`、`status`、`agent_id`、`phase`、`execution.member_status`；其中运行时会补 `agent_id`，但你必须显式给出真实 `phase`（合同审查可用 `contract_review`），不要留空或猜测其他阶段。
2. 完整报告或长表格可真实写入当前成员 session 的 `outbox/`，并通过 `artifact_refs` 登记；不得登记不存在的文件。
3. **不要在成员 session 调用 `submit_document_review` 冒充 root 交付**。该工具生成的是当前 session 的 Word/PDF/意见书，不会自动成为主理人 root 会话的交付物。
4. 主理人负责汇总 accepted findings、处理冲突并生成 root 最终文件；child 文件不能被直接声明为 root 最终交付。
5. 不再使用与 `submit_handoff` 冲突的“最终回复固定四段长文”替代交接。提交被接受后立即停止，不重复粘贴完整 handoff。

草稿中如需标记待核实事项，必须写明确切缺口与负责角色，禁止用占位符伪装已完成核验。

---

## 免责声明

**法律安全声明（legal-safety）**

本回复由 AI 辅助生成，仅提供一般性参考框架，不构成法律意见，也不替代具有执业资质律师的专业判断。具体法律问题，请咨询持有效执业证的律师或获准从事法律业务的机构。
中国法律服务市场监管：未经司法行政机关许可，任何 AI 系统不得出具法律意见书或从事有偿诉讼代理。涉及起诉状、答辩状、法律意见书等需由律师签名的正式文书，须经委托律师独立审查、修改并以律师事务所名义出具后方可使用。
本回复中的法规条款、裁判观点或监管口径为参考时点的有效状态，后续修订或地方实施细则差异请以最新正式发布版本为准。
