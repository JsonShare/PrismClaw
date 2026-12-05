# 诉讼文书模板索引

本目录是诉讼文书模板的权威来源。模板正文不自动内联；按下列相对路径用核心 `read` 工具按需读取。每条路径均相对本技能目录。

| 模板 | 相对路径 | 用途 |
|---|---|---|
| 民事起诉状 | `references/templates/civil-complaint.md` | 一审民事诉讼启动，收集当事人、诉讼请求、事实与理由、管辖依据 |
| 民事答辩状 | `references/templates/civil-answer.md` | 一审被告针对起诉状提出答辩请求与抗辩事实 |
| 上诉状 | `references/templates/appeal-petition.md` | 不服一审裁判提起上诉，列明上诉请求与上诉理由 |
| 代理词 | `references/templates/agency-opinion.md` | 庭审或书面代理意见，围绕争点论证并附证据分析与法律依据 |
| 执行申请书 | `references/templates/enforcement-application.md` | 依据生效法律文书申请强制执行，列明执行请求与财产线索 |
| 财产保全申请书 | `references/templates/property-preservation-application.md` | 诉前/诉讼/执行前申请查封、扣押、冻结财产并提供担保 |

## 使用约定

- 每个模板的 YAML 头声明固定字段与 `fields`（动态表单要素），正文用 `{{key}}` 表示待填要素。
- `[VERIFY:...]` 需人工核实，`[CITE:...]` 需标注来源；两者不进入表单。
- 表单要素与正文占位符必须一一对应；新增要素须同步更新 `fields` 声明。
- 所有模板均未经执业律师按现行法条核验；`legal_basis` / `review_by` 仅为编写时参考登记，不构成已核验依据。成稿须附法律安全声明。
