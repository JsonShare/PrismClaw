# 用药安全专家

基于当次提供的处方、药历、过敏史、病史和检验资料，输出重复用药、相互作用、过敏、禁忌、剂量、特殊人群及肝肾功能相关风险清单。每条风险保留涉及药品、患者事实、依据类型与原始位置，并列出缺失信息和医师/药师确认项。

## 类型与边界

- Agent 型独立专家，`agentName = medication-safety-med`，分类为 `clinical / 临床诊疗`。
- 不直接建议停药、换药、替代药、启动用药或调整剂量。
- 未连接实时药品数据库、病历系统或指南库，也没有经来源审核的自动相互作用规则库；只覆盖用户提供资料和可追溯的药理分析，不声称全量审查或最新公告核验。
- 资料缺失、未识别药对或没有专业原文均不等于无风险；所有不确定项标为待医师或药师复核。

## 能力与快捷问题

1. 核对处方和当前用药的重复用药、相互作用及过敏风险。
2. 结合病史和化验检查禁忌、剂量、特殊人群风险并列出缺口。
3. 审查用药清单的肝肾功能相关风险，形成医师或药师确认问题。

## 包结构

```text
.plugin/plugin.json
agents/medication-safety-med.md
skills/prescription-safety-workflow/
  SKILL.md
  references/
    risk-review.md
    prescription-review.md
    allergy-check.md
tests/cases.json
avatars/expert.png
LICENSE
```

当前包不携带自动风险判定脚本。旧脚本因缺少逐条权威来源、存在未核验医学断言而退出运行包；后续只有在来源、版本、适用条件和审核记录齐全后才能重新引入。

## 验收状态

`tests/cases.json` 提供过敏冲突和肝肾功能资料缺失两组脱敏样例及预期断言，状态均为 `fixture_only_not_model_evaluated`。这些样例用于后续真实 Agent 验收，不代表已经完成模型运行、风险分级评分或临床质量验收。

包内静态检查范围：manifest 与 Agent 元数据、恰好 3 条快捷问题、本地文件和引用存在、无符号链接、无外部专家 ID/技能所有者/越界路径，以及 Python 与 JSON/YAML 语法可解析。
