---
name: compliance-med-playbook
name_zh: 医疗数据合规资料索引
description: 本包数据隐私、HIPAA、泄露响应、审计线索和隐私访问审查清单的按需索引；仅作工作底稿，不是外部命令、MCP 或子代理注册入口。
category: 医疗合规审计
---

# 医疗数据合规资料索引

按当前任务读取对应文件，不一次加载全部资料。所有依据必须来自用户提供的材料、可核对的现行法规文本或明确标注的待核验项。

## 资料索引

- `skills/compliance-med-playbook/references/commands/hipaa-review.md`：仅用于明确美国 HIPAA 适用范围的隐私、安全和泄露通知审查。
- `skills/compliance-med-playbook/references/commands/data-breach-response.md`：泄露评估、遏制、通知判断和整改时间线草稿。
- `skills/compliance-med-playbook/references/commands/audit-trail.md`：访问日志审查范围、异常模式和报告结构。
- `skills/compliance-med-playbook/references/commands/customize.md`：根据用户提供的机构事实调整审查范围，不修改系统配置。
- `skills/compliance-med-playbook/references/subagents/privacy-auditor.md`：隐私访问审查清单；该文件不是可派发 Agent，不注册定时任务，也不持有外部工具 owner。

## 使用约定

- 上述文档中的 `/hipaa-review` 等标题只是历史流程名称，不是本包注册的斜杠命令。
- 不声称已连接 EMR、日志平台、监测系统或监管机构；日志和系统事实只能来自用户当次提供的资料。
- 不向其他专家、法律包或外部 Agent 转交；合同全面审查、ISO 13485 和诉讼事项不属于本包。
- 输出是待复核底稿，不作“已合规”、认证或正式法律意见结论。
