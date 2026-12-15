---
name: commercial-review-workflow
name_zh: 合同审查工作流
description: >
  合同审查工作流入口。覆盖通用合同审查、NDA、SaaS/MSA、供应商协议、修订历史、对方条款回函、升级红灯条款七块。触发条件：'合同审查'、'审合同'、'review contract'、'NDA'、'MSA'、'SaaS 协议'、'供应商合同'。
category: 商事合同
delivery_contract: contract-review
---

# commercial-review-workflow

## 执行契约

本技能声明 `delivery_contract: contract-review`。审查结论**必须且只能**通过
`submit_review_findings` 工具提交；引擎负责生成交付物并校验终态。

- 不要执行 bash、不要拼路径、不要手写 `findings.json`、不要调用 `present_files`。
- 不调用工具就没有交付物，本次审查会被判为失败，长篇文字不能替代交付物。
- 工具已经封装了 audit job、锚点解析、Word/PDF 落痕与意见书渲染，模型只负责法律判断。

### 1. 读取任务参数

从任务文本读取 `输入方式`、`来源名称`、`我方立场`、`审查口径`、`合同类型`、`审阅人`。
按合同标题与结构判断协议类型；任务文本已给出类型时直接采用，无需再次确认路由。

`来源名称` 只用于审查展示与意见引用，不是提交定位符。文件和粘贴文本都会作为本轮附件出现在策略清单中；提交时必须逐字使用所选文件对应的 `source_ref`（`att_...`）。禁止传 `source_name`、裸文件名或自行拼接路径，也不要为确认 `.refs` 是否存在而执行 `ls`。没有可用 `source_ref` 时停止提交并报告附件未恢复，不得猜测同名 inbox 文件。

### 2. 构造 findings

> **类型红线**：`findings` 是**对象数组**，直接作为工具参数传入；**不要先 `json.dumps` / `JSON.stringify` 成字符串**，也不要把每条 finding 包成字符串。正文里的双引号必须正常转义。若工具提示 JSON 语法错误，重新生成完整参数，不要只反复修改 `original_text`。

每条 finding 的公共必填字段只有：`id`、`severity`、`clause`、`anchor.quote`、`issue`、`basis`、`action`、`verified`。其余字段按 action 填写；**不适用的字段直接省略，不必传空字符串占位**。

| 字段 | 说明 |
|---|---|
| `id` | `F-NNN`，唯一 |
| `severity` | `high` / `medium` / `low` |
| `clause` | 条款号，仅用于展示，不参与定位 |
| `anchor.quote` | 原文片段，**定位的唯一真源**，须能唯一命中 |
| `issue` / `basis` | 问题与依据 |
| `action` | `replace` / `delete` / `insert` / `comment` |
| `verified` | 是否已核验；为 `false` 时必须同时提供非空 `verification_note`，为 `true` 时可省略该字段 |

编辑字段契约：

| action | `original_text` | `recommended_text` | `comment` |
|---|---|---|---|
| `replace` | 可省略或留空，默认等于整个 `anchor.quote`；只替换局部时必须提供 quote 的精确子串 | **必填非空** | 可省略 |
| `insert` | **必填非空**（前插锚点，必须是 quote 内唯一可映射的精确子串） | **必填非空**（插入内容，固定放在 original_text **之前**，不支持 after） | 可省略 |
| `delete` | 可省略或留空，默认等于整个 `anchor.quote`；只删除局部时提供精确子串 | **省略；若显式传入则必须为空字符串** | 可省略 |
| `comment` | **省略；若显式传入则必须为空字符串** | **省略；若显式传入则必须为空字符串** | **必填非空** |

动作选择必须反映真实意图：要提供新文本用 `replace`，只删除原文用 `delete`，只披露风险而不修改正文用 `comment`。空 `replace` 不会被自动改成 `delete`；不要用重复原文、“无”或占位符绕过校验。

字段缺失、类型错误、insert 没有定位锚点等会在提交前拒绝；单条 `anchor.quote` 未命中、多处命中或 `original_text` 不属于 quote，只跳过该条并在意见书披露，不拖累其他合法意见。

审查硬规则：

1. 来源标注统一为 `[序号] 来源名称:条款号 | 原文片段`。
2. `anchor.quote` 必须是输入内容中的原文片段且只命中一处；多处命中、未命中或原件无可提取文本层时，工具会判为跳过并在意见书披露，不猜测位置。
3. 法条、案号、期限未经核实时标 `verified:false` 并在 `verification_note` 写明待核实点；禁止编造。
4. 结论只经工具提交一次，不在对话里另写一套长篇分析。
5. 本审查模式禁止 bash，故不得在 findings 中自行心算精确日期、金额、持股比例或稀释百分点。需要这些数值时，列明已有输入、计算公式、基准日/边界/舍入缺口和“需用确定性工具复算”；不得声称已运行 `calculate_corporate_facts.py`。若用户处于可执行脚本的公司治理咨询场景，按 `corporate-law-playbook` 的工具说明完成复算。

### 3. 一次调用提交

```
submit_review_findings({
  "source_ref": "<本轮附件清单中实际审查文件的 att_...>",
  "findings": [ ... ],
  "review": {
    "stance": "<我方立场>",
    "strictness": "<审查口径>",
    "contract_type": "<合同类型>",
    "reviewer": "<审阅人>"
  }
})
```

工具内部依次完成：生成 `audit_id` → 校验 findings → 写
`tool_results/<audit_id>/findings.json` → 生成 `outbox/<audit_id>/` 下的交付物 →
写 `apply_report.json` → 返回索引表。产物写入 `outbox/` 后自动进入右侧交付物面板。

起草 findings 期间的工作稿（中间 JSON、校对稿、摘录文本）一律写 `tool_results/`，
不要写 `outbox/`：交付型运行中 outbox 由本工具独占写入，write/edit 直接写
`outbox/` 会被工具门拒绝。

工具返回错误时：读取错误原因，修正 findings 后**重新调用本工具**。
不要改用其它方式生成文件，也不要把错误改写成「缺少依赖」等未经证实的推测。

### 4. 对话回复

把工具返回的索引表原样贴入回复，附上跳过数量与交付提示，不复述长篇分析、
不编造下载链接。工具返回的索引表就是唯一结论来源。

## 最终交付物约定

| 交付物 | 何时产出 |
|---|---|
| `<原件名>_审阅修订版.docx` | Word 原件且有修改类 finding 成功落痕 |
| `<原件名>_审阅批注版.pdf` | PDF 原件且有 finding 成功落痕 |
| `<原件名>_审查意见书.md` | **始终产出**（含粘贴文本模式） |

- Word 是原生修订（`w:ins` / `w:del`，可接受/拒绝）；修订桥不生成 Word 批注，
  `comment` 类意见统一列入意见书并计为跳过。
- PDF 仅为高亮 + 批注卡片版，**不具备原生修订语义、无法接受/拒绝**，必须向用户说清。
- 粘贴文本没有原件副本，**不生成修订版或批注版**，只产出审查意见书；意见书逐条
  列建议与 `anchor.quote` 核对结果，不得伪造落痕。
- 原件全程只读；全部 finding 无法落痕时只产出审查意见书。
- 审查意见书是所有输入形式必然产出的最小充分证据，也是终态门禁的必需产物。

## 免责声明

**法律安全声明（legal-safety）**

本回复由 AI 辅助生成，仅提供一般性参考框架，不构成法律意见，也不替代具有执业资质律师的专业判断。具体法律问题，请咨询持有效执业证的律师或获准从事法律业务的机构。
中国法律服务市场监管：未经司法行政机关许可，任何 AI 系统不得出具法律意见书或从事有偿诉讼代理。涉及起诉状、答辩状、法律意见书等需由律师签名的正式文书，须经委托律师独立审查、修改并以律师事务所名义出具后方可使用。
本回复中的法规条款、裁判观点或监管口径为参考时点的有效状态，后续修订或地方实施细则差异请以最新正式发布版本为准。
