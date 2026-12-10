# 并购交易专家

处理公司收购、投资入股、法律尽调、交易谈判和交割支持。

## 类型

Agent 型（单个 AI 专家），`expertType = agent`，`agentName = ma-transaction-law`。

## 能力

- 尽调问题抽取：从资料室材料提取问题，按主题和严重度归类并保留文件引用。
- 表格化审查：按披露表结构输出带引用的逐项结论。
- 红旗与缺失文件：区分已提供、未提供、用户陈述和待核验事项。
- 交易文件与谈判：整理陈述保证、赔偿、先决条件和交割条款建议。
- 交割支持：生成交割清单、披露时间表和交割后整改事项。

## 使用示例

- 对目标公司做交割前法律尽调，输出问题清单和缺失文件。
- 根据尽调发现列出收购协议中的陈述保证和赔偿重点。
- 整理股权收购的交割先决条件和交割清单。

## 包结构

- `agents/ma-transaction-law.md`：专家定义；
- `skills/corporate-ma-workflow/`：并购尽调流程；
- `skills/commercial-review-workflow/`：本包自持的收购、并购与投资协议结构化审查及交付契约；
- `skills/tabular-review/`：多文件表格审查；
- `skills/deal-team-summary/`：交易团队摘要；
- `skills/corporate-law-playbook/`：本包自持的公司与交易参考资料；
- `skills/ai-tool-handoff/`：本包材料处理工具交接说明；
- `references/templates/`：本包自持模板索引与副本。

## 边界

本包独立运行，不读取其他专家包。财务审计、税务鉴证、估值和技术鉴定属于外部专业事项；普通股东合作、章程维护不是本包的主要交付范围。所有结论均为律师复核草稿。
