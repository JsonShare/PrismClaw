---
name: product-ai-playbook
name_zh: AI合规审查资料
description: >
  产品与供应商 AI 合规的包内参考资料：系统盘点、用例分级、AIA/AICA、供应商审查、政策启动与监控、法规差距和时效清单。由 product-counsel 按场景读取；不注册斜杠命令，不依赖来源包或个人执业档案。
category: AI合规
---

# AI合规审查资料

本技能提供流程、访谈问题和输出模板，具体结论由 `product-counsel` 结合用户材料与主理人下发的事实形成。需要独立法源、案例或监管口径检索时，把具体命题回传主理人安排 `research-counsel`。

## 资料索引

- `references/commands/ai-inventory.md`：AI 系统/模型清单与角色；
- `references/commands/use-case-triage.md`：用例风险分级与义务初筛；
- `references/commands/aia-generation.md`：AIA/AICA 信息收集和评估结构；
- `references/commands/vendor-ai-review.md`：供应商背景、训练数据、出境、模型变更、责任与退出；
- `references/commands/reg-gap-analysis.md`：AI 法规与现状差距；
- `references/commands/policy-starter.md`、`policy-monitor.md`：制度草稿与持续监控；
- `references/commands/customize.md`：可选组织偏好，不是运行前置条件；
- `references/currency-watch.md`：资料时效提示，不代替当前法源核验。

## 执行基线（优先于旧命令中的冲突表述）

1. 不要求先存在个人“执业档案”或供应商立场文件。使用本次 handoff、合同、产品说明、数据清单和用户确认；缺失组织立场时，同时给出保守/标准选项及影响，不擅自选定为用户政策。
2. `ai-systems.yaml` 等台账只有在用户授权的任务目录中才创建或更新；`${PRISMCLAW_PLUGIN_DATA}` 未提供时不得猜测可写路径，也不得因台账不存在而停止本次分析，直接使用本次系统清单并回传缺失台账。
3. 命令中的法规日期、阈值、备案和“已确认”内容均须按实际取得的现行原文复核。特定检索工具未连接或未实际使用时，不得声称已检索；保留 `[待核验]` 和来源缺口。
4. “交接建议 / Handoffs / 跨 skill 移交”仅表示后续检查建议。将目标、输入和未决问题回传主理人，由主理人决定是否邀请本团其他成员；不直接联系隐私、合同等角色，更不联系团外专家。
5. 缺少模型提供方、数据流向、训练用途、面向公众范围、自动化决策或供应商条款时，不作确定合规或备案结论。高风险且关键控制缺失时列为阻断项，而不是用模板空白代替事实。

只读使用本包资料，不读取来源包路径，不内嵌或声明 MCP，不自动提交备案或对外发送文件。
