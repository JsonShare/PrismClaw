# 企业经营法务专家团

包 ID 保持 `legal-team`，面向企业法务、律师和业务负责人。团队共 **13 席：1 名主理人 + 12 名成员**；普通单域问题直调对应成员，复杂事项按需组成六类 Workflow，不要求全员参加。

## 席位与展示名

| Agent ID | 中文名 | 职责与主要资产 |
|---|---|---|
| `legal-team-lead` | 法务统筹专家 | 分诊、直调、Workflow、统一交接、异常与最终汇编；预加载 `legal-workflows` |
| `contract-counsel` | 商事合同专家 | 合同审查、NDA、SaaS/MSA、续约和谈判 |
| `corporate-counsel` | 公司股权专家 | 股东合作、章程、股权、分红、决议和退出 |
| `ma-counsel` | 并购交易专家 | 收购/投资、尽调、披露、交易条款和交割 |
| `employment-counsel` | 劳动用工专家 | 招聘解除、调查、政策、仲裁请求/金额/证据及劳动文书；含 `employment-arbitration` |
| `privacy-counsel` | 数据合规专家 | 个人信息、PIA、DPA、DSAR、出境和政策差距 |
| `product-counsel` | 产品合规专家 | 发布、营销、功能风险，并直接预加载产品数据与 AI 审查四技能 |
| `regulatory-counsel` | 监管合规专家 | 监管动态、规则差异、检查来文、差距和整改 |
| `ai-counsel` | AI合规专家 | AI 用例分级、影响评估、制度和供应商 AI 条款 |
| `ip-counsel` | 知识产权专家 | 商标、专利、FTO、开源、内容、商业秘密和 IP 条款 |
| `research-counsel` | 法律检索专家 | 检索规划、真实来源取得、效力/时间适用、命题绑定、台账和补检 |
| `legal-reasoning-counsel` | 法律论证专家 | 争点、请求权/抗辩、证据矛盾、反方论证、强度和后果推导 |
| `legal-drafting-counsel` | 法律文书专家 | 使用本团模板库起草合同、函件、诉讼/申请、用工和报告文书 |

`legal-reasoning-counsel` 与 `legal-drafting-counsel` 的 ID 保留以减少历史会话漂移；展示名已分别统一为“法律论证专家”“法律文书专家”。manifest 的 `teamInfo.memberAgents`、`agents`、`members` 三处使用同一组 13 个 ID；主理人出现在 `agents` 和 `members`，不进入 `memberAgents`。

## 本包自持的新增能力

- **法律检索**：`legal-research-planning`、`legal-source-retrieval`、`legal-claim-verification`；本团保留技能说明，台账脚本唯一实现位于 `../legal-research/skills/legal-claim-verification/scripts/source_ledger.py`。脚本校验 claim 类型、支持状态、外部 run 收据映射、交付哈希和定位字段，不证明来源真实、法规有效、引用相关或结论成立。
- **产品数据**：`product-data-review`、`product-data-playbook` 及 `references/commands/` 下 PIA、DPA、DSAR、用例分级、差距和政策监控资料。
- **产品 AI**：`product-ai-review`、`product-ai-playbook` 及 `references/commands/` 下盘点、分级、AIA/AICA、供应商审查、差距、政策启动和监控资料。
- **劳动仲裁**：`employment-arbitration`，结合本团 `references/templates/劳动用工/` 的申请书、解除通知等模板，形成事实、请求、金额、证据、时效/管辖和文书草稿。
- **论证复核**：`legal-reasoning-workflow` 及其报告 schema，与四个论证方法技能共同预加载。

所有技能均注册于 `.plugin/plugin.json` 的 `skills` 数组；各 Agent 的 `skills` 字段是实际预加载集合，不得引用未注册技能。头像位于 `avatars/<agent-id>.png`，manifest 与成员记录均指向真实文件。

## 编排契约

主理人及 `skills/legal-workflows/SKILL.md` 覆盖：

1. 重大合同签前审查；
2. AI 供应商交易审查；
3. 产品发布审查；
4. 雇佣调查或重大用工变更；
5. 监管变化与制度差距；
6. 并购与投资尽调。

每类均写明触发、必选主责、按需成员、阶段输入输出、关键追问和停止条件。派发时若任务已声明 `output_id`，`purpose` 必须逐字等于对应 `output_id`，不得用阶段名或自定义键替代。统一 handoff 包含事实/假设/争议版本、材料定位、前序发现、来源请求和交付要求；成员实际执行后通过 `submit_handoff` 将完整 handoff 放入工具的 `handoff` 对象，`summary` 只写简短摘要，真实 `outbox/` 文件列入 `artifact_refs`。只有 `submission_status=accepted` 且校验有效的结果才纳入汇编；接受后停止，不重复输出文本 envelope。

- 检索失败可换词/换来源补检一次；仍失败则保留未核验与缺口，不得推断“不存在”。
- 只向失败成员重试一次，成功成员不得重跑；仍失败则保留明确缺口并做受限交付，主理人不代写该域结论，也不虚构未派发或未 accepted 的成员已完成。
- 成员冲突保留各方依据、假设、等级和影响，不强行一致。
- 主责产物齐备即结束；决定性事实缺失、关键执行失败或预算不足时停止受影响部分，并列出未完成事项。最终交付文件必须真实写入当前 root session 的 `outbox/`，不得只引用 child session 文件。

## 边界

运行时只使用本团 Agent、技能、脚本和模板，不向其他专家包、独立专家或其他团队派发、等待或引用结论。诉讼代理与出庭、法律诊所教学、法学生实训，以及财务、税务、估值和技术鉴定不属于本团承诺；只能建议用户自行主动选择其他合适入口，不得自动转交或声称已经转交。

所有专业输出均为供律师复核的草稿；非律师用户显示“研究笔记—非正式法律意见”。不承诺检索穷尽、审查无遗漏、交易完成、按期上线、立案、仲裁或诉讼结果。
