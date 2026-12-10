---
name: product-data-playbook
name_zh: 数据合规审查资料
description: >
  产品数据合规的包内参考资料：PIA/DPIA、DPA、DSAR、处理活动分级、政策监控与法规差距命令，以及法规时效清单。由 product-counsel 按场景读取；不注册斜杠命令，不依赖来源包或个人执业档案。
category: 数据合规
---

# 数据合规审查资料

本技能只提供流程与输出模板，具体结论由 `product-counsel` 结合用户材料和主理人下发的事实形成；需要独立法源检索时回传主理人安排 `research-counsel`，不得自行联系其他成员或其他专家包。

## 资料索引

- `references/commands/pia-generation.md`：个人信息保护影响评估；
- `references/commands/dpa-review.md`：控制者/处理者方向与 DPA 条款审查；
- `references/commands/dsar-response.md`：个人权利请求核验、定位、例外和回复；
- `references/commands/use-case-triage.md`：处理活动分级及 PIA 触发；
- `references/commands/reg-gap-analysis.md`：法规义务与现状差距；
- `references/commands/policy-monitor.md`：处理规则与实际实践差异；
- `references/commands/customize.md`：可选的组织偏好参考，不是运行前置条件；
- `references/currency-watch.md`：资料最后核验日期与时效提示，不代表当前有效结论。

## 执行基线（优先于旧命令中的冲突表述）

1. 不再要求“先加载执业档案”或因缺少个人配置而停止。优先使用本次 handoff、用户提供的合同/政策/产品文档和已确认事实；没有组织级立场或升级联系人时，使用下列默认输出：明确假设、列出缺失配置、给条件式建议并交律师复核。
2. 命令中的具体风险阈值、期限、法条和“已确认”标记均须核对当前来源。只有本次实际调用并取得原文的检索工具才能写入已核验来源；未使用或未连接特定数据库时，不声称已经通过该库检索，统一标 `[待核验]`。
3. 资料中的“跨 skill 移交”指同一任务的后续检查。把所需后续步骤和输入回传主理人，由主理人决定是否继续；不得直接向其他成员派发。
4. 缺少协议、数据流、字段、角色或出境信息时，不推定已合规。能分分支的给条件式结论，关键阻断事实缺失时将 `status` 设为 `partial/blocked`。
5. 输出统一携带材料/条款定位、风险等级、建议动作、缺失事实、来源缺口和律师复核项；不把模板格式或台账通过表述为法律结论已获批准。

只读使用本包资料，不读取来源包路径，不内嵌或声明 MCP，不自动对外发送文件。
