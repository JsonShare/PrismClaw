# 常见民事纠纷专家（civil-dispute-law）

首期仅覆盖 **民间借贷、侵权损害、物权与相邻/占有/共有、消费争议**。不是所有未分类民事问题的兜底包；劳动、婚姻家事、交通事故和医疗专项、刑事、行政、商事仲裁等只提示未覆盖范围，不提供貌似完整的专项方案。

## 能力

- 接待底稿、事实时间线、矛盾登记、要件—证据矩阵和合法取证清单。
- 借贷逐笔交付/还款抵扣与利息计算，侵权损失、物权收益/共有补偿及消费退款赔偿计算。
- 时效、管辖、抗辩和协商、调解、支付令、诉讼、保全、鉴定、执行路径。
- 四类案由专章、起诉状/答辩/上诉、证据、保全和执行文书草稿。
- 9 个离线评测场景，覆盖正常事项、材料不足、证据矛盾、范围边界、拒绝编造和紧急程序风险。

## 结构

```text
.plugin/plugin.json                 清单；3 个双语标签和 3 个双语 quickPrompts
agents/civil-dispute-law.md         Agent；预加载全部 4 个技能
skills/civil-dispute-playbook/      总流程及四类案由专章
skills/civil-intake-evidence/       接待表与证据登记 CSV
skills/civil-claim-calculation/     计算规则与可复算底稿
skills/civil-litigation-procedure/  程序清单、文书选择和期限台账
references/civil-templates/         39 份 Markdown 模板/清单，30 份附 DOCX
references/sources/                 法规与统计标准核验索引
scripts/build_template_catalog.py   按实际文件生成/检查模板清单和链接
tests/cases.yaml                    离线评测设计，不调用真实模型
```

模板分组：`01-民间借贷` 9 份、`02-侵权损害` 3 份、`03-物权与相邻共有` 3 份、`04-消费争议` 6 份、`05-通用程序` 18 份。数量以 [references/civil-templates/index.md](references/civil-templates/index.md) 和 `references/civil-templates/templates.manifest.json` 为准。

`references/civil-templates/` 是本包独立的精选目录，与全局模板编译器托管目录分开，避免全局分类下发覆盖本包专用资产。复制母版保留来源字段；本包补写件标记“待法律核验”。所有模板均须按现行法、地方标准、个案事实和法院要求复核。

## 离线维护

在本包根目录使用 conda `pyclaw` 环境：

```bash
python scripts/build_template_catalog.py --check
python scripts/build_template_catalog.py
```

引擎校验调用 `prismclaw.engine.experts.manifest.expert_schema.validate_expert_package`；仓库级独立性审计由维护者在 PrismClaw 仓库运行 `python backend/tests/engine/experts/audit_expert_independence.py --domain legal` 并查看 `civil-dispute-law` 条目。本包脚本不负责联网核验法规，也不会自动运行模型。

本包输出为草稿和一般信息整理，不构成正式法律意见，不承诺胜诉、回款、退货、赔偿或执行到位；对外发送、签署、和解、撤诉、保全担保和执行决策由当事人及执业律师复核。
