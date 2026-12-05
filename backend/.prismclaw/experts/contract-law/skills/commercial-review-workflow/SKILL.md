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

## 输出契约

### A. findings.json：唯一事实源

审查结果统一写入 `$PRISMCLAW_TOOL_RESULTS_DIR/<AUDIT_ID>/findings.json`，不放入 `outbox/`。对话回复与审查意见书均从该文件渲染，不得另写一套结论。

必要字段：

- `schema_version`
- `source`：审查来源的留档元信息
- `review`：审查参数的留档元信息
- `findings[]`
- `summary`

CLI 只消费 `findings[]`；`source` / `review` / `summary` 仅作留档，不参与格式分派与锚点定位。原件格式由 CLI 按 `--source` 后缀判定，SHA-256 由 CLI 从原件字节实算并写入 `apply_report.json`；**模型不得编造 `path` / `format` / `sha256`**。

每条 finding 必须包含：

- `id`：`F-NNN`
- `severity`：`high`、`medium` 或 `low`
- `clause`：条款号，仅用于展示，不参与锚点定位
- `anchor`：`quote`（原文片段，须能在输入内容中唯一命中）
- `issue`
- `basis`
- `action`：`replace`、`delete`、`insert` 或 `comment`
- `original_text`、`recommended_text`、`comment`：按 `action` 语义填写，CLI 会校验（见下表）
- `comment`

编辑字段契约（CLI 强制校验，违反则 findings 被拒）：

| action | `original_text` | `recommended_text` | `comment` |
|---|---|---|---|
| `replace` | 必填非空 | 必填非空 | 可留空 |
| `insert` | 必填非空（插入锚点） | 必填非空（插入内容） | 可留空 |
| `delete` | 必填非空 | **必须留空** | 可留空 |
| `comment` | **必须留空** | **必须留空** | 必填非空 |

`replace` / `insert` 的 `recommended_text` 为空会被 CLI 拒绝——空串不会产生"静默删除"或空修订；确需删除用 `delete`，确需纯意见用 `comment`。
- `verified`
- `verification_note`：未核验时写明待核实点；已核验可为空串

四条硬规则：

1. 来源标注统一为 `[序号] 来源名称:条款号 | 原文片段`。
2. `anchor.quote` 必须是输入内容中的原文片段，且尽量长到只命中一处；多处命中或未命中即跳过，不猜测位置。
3. 法条、案号、期限未经核实时，必须标 `verified:false`，并在 `verification_note` 写明待核实点；禁止编造。
4. 对话与意见书都从 `findings.json` 渲染，不另写一套结论。

### B. 确定性 CLI 交付（job 化四步）

一次审查建立一个 audit job，避免同会话内二次审查互相覆盖。运行时由 bash 工具注入环境变量（CWD 恒为 session root）：

- `$PRISMCLAW_UPLOADS_DIR` = `inbox/`
- `$PRISMCLAW_OUTBOX_DIR` = `outbox/`
- `$PRISMCLAW_TOOL_RESULTS_DIR` = `tool_results/`

bash 工具每次调用是独立进程，shell 变量不跨调用保留。`audit_id` 必须由一次调用生成并回显，后续调用把它作为**字面量**替换进路径，禁止重新生成、禁止模型自行编造时间戳或路径。

`<来源名称>` 从任务文本读取，两种输入方式：

- 文件模式：任务文本含 `输入方式：合同文件（Word / PDF）` 与 `来源名称：<文件名>`，`<来源名称>` 取真实文件名。
- 粘贴文本模式：任务文本含 `输入方式：粘贴文本` 与 `来源名称：粘贴合同.md`，`<来源名称>` 固定为 `粘贴合同.md`（粘贴文本已物化为 `inbox/粘贴合同.md`，走同一上传通道）。

**两个名称不可混用**：`<来源名称>` 是含扩展名的原件文件名，用于 `--source`（如 `vendor-msa.pdf`、`粘贴合同.md`）；`<产物stem>` 是 `<来源名称>` 去掉最后一个扩展名（CLI 用 `Path(source).stem`），用于拼产物名（如 `vendor-msa`、`粘贴合同`）。例：`来源名称=采购合同.docx` → `--source` 传 `采购合同.docx`，产物为 `采购合同_审阅修订版.docx`、`采购合同_审查意见书.md`，**不是** `采购合同.docx_审查意见书.md`。present_files 声明路径必须用 `<产物stem>`，写错则指向不存在的文件。

**第 1 步：建立 audit job（一次 bash 调用）**

```bash
AUDIT_ID="audit_$(date -u +%Y%m%dT%H%M%S)_$$" && mkdir -p "$PRISMCLAW_TOOL_RESULTS_DIR/$AUDIT_ID" "$PRISMCLAW_OUTBOX_DIR/$AUDIT_ID" && echo "$AUDIT_ID"
```

`&&` 串联：任一步失败则整条命令非零退出、不回显 audit_id，此时不得继续。回显的 audit_id 必须原样用于后续所有路径。

**第 2 步：findings 唯一事实源**

审查结论写入 `$PRISMCLAW_TOOL_RESULTS_DIR/<AUDIT_ID>/findings.json`（`<AUDIT_ID>` 替换为回显值）。字段契约见「输出契约 A」，不变（`schema_version` / `source` / `review` / `findings[]` / `summary`；每条 finding 含 `id`、`severity`、`clause`、`anchor.quote`、`issue`、`basis`、`action`、`original_text`、`recommended_text`、`comment`、`verified`、`verification_note`）。

**第 3 步：生成交付物（一次 bash 调用）**

```bash
python -m prismclaw.engine.toolkit.office.review_delivery \
  --source   "$PRISMCLAW_UPLOADS_DIR/<来源名称>" \
  --findings "$PRISMCLAW_TOOL_RESULTS_DIR/<AUDIT_ID>/findings.json" \
  --outbox   "$PRISMCLAW_OUTBOX_DIR/<AUDIT_ID>" \
  --report   "$PRISMCLAW_TOOL_RESULTS_DIR/<AUDIT_ID>/apply_report.json" \
  --author   "PrismClaw 合同审查" \
  && ls -1 "$PRISMCLAW_OUTBOX_DIR/<AUDIT_ID>"
```

`&&` 串联是**必须的**：CLI 失败时 `ls` 不执行、整条命令非零退出，bash 工具据此返回错误；模型必须读取该错误并修正，不得进入第 4 步。若 CLI 成功，`ls -1` 列出真实产物供第 4 步使用。绝对不要用换行分隔这两条命令——那会让 `ls` 的成功掩盖 CLI 的失败。

CLI 参数不变；`--outbox` 传 job 子目录；`apply_report.json` 写入 `--report` 指定路径；产物写入 `outbox/<AUDIT_ID>/`，合同原件只读。

**第 4 步：present_files（工具参数，不是 shell 命令）**

先用第 3 步的 `ls -1` 确认实际生成的文件，再调用 `present_files` **工具**（不是 shell 命令）。路径必须带 audit 子目录，`files` 只列真实存在的文件，不得声明不存在的路径：

文件 + docx + 有落痕：

```
{"files":["outbox/<AUDIT_ID>/<产物stem>_审阅修订版.docx","outbox/<AUDIT_ID>/<产物stem>_审查意见书.md"]}
```

文件 + pdf + 有落痕：

```
{"files":["outbox/<AUDIT_ID>/<产物stem>_审阅批注版.pdf","outbox/<AUDIT_ID>/<产物stem>_审查意见书.md"]}
```

全部无法落痕 / 粘贴文本：

```
{"files":["outbox/<AUDIT_ID>/<产物stem>_审查意见书.md"]}
```

### C. 对话索引模板

对话只展示以下表格、交付物链接与 skipped 数量披露，不复述长篇分析：

| 编号 | 等级 | 条款 | 落痕状态 |
|---|---|---|---|
| F-NNN | high/medium/low | 条款号 | 已落痕/已跳过 |

交付物由右侧交付物面板承载（经 `present_files` 声明），不在正文编造链接。

skipped 数量：<N>（未能落痕的 finding 数；原因已在审查意见书中逐条披露）

---

## 最终交付物约定

交付物一律写在 job 子目录 `$PRISMCLAW_OUTBOX_DIR/<AUDIT_ID>`，路径带 `outbox/<AUDIT_ID>/` 前缀：

- `<产物stem>_审阅修订版.docx`：仅文件模式 + docx + 有落痕时产出。Word 原生修订（可接受/拒绝），承载 `replace` / `delete` / `insert` 类意见。修订桥不生成 Word 批注，`comment` 类意见统一列于审查意见书，并在索引中计为已跳过。
- `<产物stem>_审阅批注版.pdf`：仅文件模式 + pdf + 有落痕时产出。仅为批注版，使用高亮与便签，非原生修订（无接受/拒绝）；必须向用户说清。
- `<产物stem>_审查意见书.md`：所有格式始终产出，从 `findings.json` 渲染的完整审查意见。

文件模式（`输入方式：合同文件（Word / PDF）`）产出可落痕交付物 + 意见书。粘贴文本模式（`输入方式：粘贴文本`，物化件 `inbox/粘贴合同.md`，md/txt）没有原件副本，**不生成修订版或批注版**，只产出审查意见书；意见书逐条列建议与 `anchor.quote` 核对结果。PDF 批注版非原生修订（无接受/拒绝）；Word 修订桥不生成批注，`comment` 类意见统一列于意见书。

锚点定位规则：`anchor.quote` 必须能在输入内容中唯一命中；多处命中或未命中即跳过该 finding 并披露，不猜测位置。`clause` 只作条款号展示，不作为定位键。全部 finding 均无法落痕时，只产出审查意见书。

审查意见书必然存在；修订版 / 批注版仅在文件模式且有 finding 成功落痕时才存在（见 `$PRISMCLAW_TOOL_RESULTS_DIR/<AUDIT_ID>/apply_report.json` 的 `applied_inline` / `applied_comment`）。`present_files` 的三种声明形式与 `ls -1` 前置确认见「输出契约 B 第 4 步」，不得声明 `outbox/<AUDIT_ID>/` 中不存在的文件。

## 免责声明

**法律安全声明（legal-safety）**

本回复由 AI 辅助生成，仅提供一般性参考框架，不构成法律意见，也不替代具有执业资质律师的专业判断。具体法律问题，请咨询持有效执业证的律师或获准从事法律业务的机构。
中国法律服务市场监管：未经司法行政机关许可，任何 AI 系统不得出具法律意见书或从事有偿诉讼代理。涉及起诉状、答辩状、法律意见书等需由律师签名的正式文书，须经委托律师独立审查、修改并以律师事务所名义出具后方可使用。
本回复中的法规条款、裁判观点或监管口径为参考时点的有效状态，后续修订或地方实施细则差异请以最新正式发布版本为准。
