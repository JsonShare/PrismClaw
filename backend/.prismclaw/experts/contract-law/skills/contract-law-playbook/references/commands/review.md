---
name: review
description: '根据您的剧本审查供应商协议、保密协议或 SaaS/软件订阅合同。 从标题中识别协议结构，路由到正确的审查 skill （vendor-agreement-review、nda-review、saas-msa-review），并将输出
  集成到单个备忘录中。当用户说"审查这份合同"、"检查这份MSA/框架协议"、 "这份保密协议可以签吗"、"看看这份SaaS协议"或附加入站协议进行审查时使用。

  '
argument_hint: '[合同文件名 | 粘贴文本]'
category: 商事合同
---

# /review

## 说明

1. **获取协议：** 从任务文本的「输入方式 / 来源名称」读取——文件模式取 `inbox/` 中的来源名称，粘贴文本模式取物化件 `inbox/粘贴合同.md`。若任务文本未提供，请询问。

2. **阅读文档结构——首先是标题。**

   在阅读正文之前，提取：
   - 主协议标题（例如，"主服务协议"、"保密协议"、"软件订阅服务合同"）
   - 所有附件、附表、补充协议和附录的标题（例如，"附件A — 个人信息处理协议"、"附表一 — 服务等级协议(SLA)"、"补充协议 — 数据安全要求"）

   这是路由信号。不要仅依赖正文关键词——带有"保密条款"的 40 页主服务协议不是保密协议。

3. **根据文档结构选择 skill。**

   将每个识别的文档或部分映射到 skill：

   | 文档 / 部分标题包含 | Skill |
   |---|---|
   | 保密协议、NDA、保密合同、信息保密协议（作为*主*协议） | **nda-review** |
   | 主服务协议、框架协议、服务合同、技术服务合同、咨询协议、采购合同 | **vendor-agreement-review** |
   | SaaS 协议、软件订阅合同、云服务合同、带自动续期的订单确认书、含经常性费用的软件许可合同 | **saas-msa-review**（vendor-agreement-review 的覆盖层） |
   | 个人信息处理协议、数据处理协议、DPA（作为附件或独立） | **vendor-agreement-review** → 数据保护部分的注释 |
   | 服务等级协议、SLA（作为附件） | **saas-msa-review** → SLA 部分的注释 |

   可能适用多个 skills。常见组合：
   - 主服务协议 + 个人信息处理协议附件 → vendor-agreement-review，并注明 PIPL 合规条款
   - SaaS 订阅 + 订单确认书 + SLA 附件 → saas-msa-review（覆盖所有三个）

   当阅读标题后结构真正模糊时（例如，标题为"协议"且未列出附件的文档），阅读正文的前两页以解决它——然后停止并路由。

4. **运行 skill。** 完全遵循每个 skill 的工作流。如果适用多个 skills，按顺序运行它们并将输出集成到单个备忘录中——不要生成单独的备忘录。

5. **默认产出可落痕交付物。** 一次审查建立一个 audit job，按以下 job 化四步契约执行，避免同会话内二次审查互相覆盖。

   运行时由 bash 工具注入环境变量（CWD 恒为 session root）：`$PRISMCLAW_UPLOADS_DIR` = `inbox/`、`$PRISMCLAW_OUTBOX_DIR` = `outbox/`、`$PRISMCLAW_TOOL_RESULTS_DIR` = `tool_results/`。bash 工具每次调用是独立进程，shell 变量不跨调用保留；`audit_id` 必须由一次调用生成并回显，后续调用把它作为**字面量**替换进路径，禁止重新生成、禁止模型自行编造时间戳或路径。

   `<来源名称>` 从任务文本读取，两种输入方式：

   - 文件模式：任务文本含 `输入方式：合同文件（Word / PDF）` 与 `来源名称：<文件名>`，`<来源名称>` 取真实文件名。
   - 粘贴文本模式：任务文本含 `输入方式：粘贴文本` 与 `来源名称：粘贴合同.md`，`<来源名称>` 固定为 `粘贴合同.md`（粘贴文本已物化为 `inbox/粘贴合同.md`，走同一上传通道）。

   `<来源名称>` 含扩展名，用于 `--source`；`<产物stem>` 是它去掉最后一个扩展名（CLI 用 `Path(source).stem`），用于拼产物名与 present_files 路径。例：`采购合同.docx` → 产物 `采购合同_审阅修订版.docx`、`采购合同_审查意见书.md`，不带 `.docx` 在 stem 里。

   **第 1 步：建立 audit job（一次 bash 调用）**

   ```bash
   AUDIT_ID="audit_$(date -u +%Y%m%dT%H%M%S)_$$" && mkdir -p "$PRISMCLAW_TOOL_RESULTS_DIR/$AUDIT_ID" "$PRISMCLAW_OUTBOX_DIR/$AUDIT_ID" && echo "$AUDIT_ID"
   ```

   `&&` 串联：任一步失败则整条命令非零退出、不回显 audit_id，此时不得继续。回显的 audit_id 必须原样用于后续所有路径。

   **第 2 步：findings 唯一事实源**

   审查结论写入 `$PRISMCLAW_TOOL_RESULTS_DIR/<AUDIT_ID>/findings.json`（`<AUDIT_ID>` 替换为回显值）。字段契约、`anchor.quote` 的唯一命中要求与四条硬规则，以 `commercial-review-workflow` 的输出契约 A 为准。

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

   `&&` 串联是**必须的**：CLI 失败时 `ls` 不执行、整条命令非零退出，bash 工具据此返回错误；模型必须读取该错误并修正，不得进入第 4 步。绝不要用换行分隔——那会让 `ls` 的成功掩盖 CLI 的失败。

   CLI 参数不变；`--outbox` 传 job 子目录；`apply_report.json` 写入 `--report` 指定路径；产物写入 `outbox/<AUDIT_ID>/`，中间报告写入 `tool_results/<AUDIT_ID>/`，原件只读。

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

   其中审查意见书必然存在；修订版 / 批注版仅在文件模式且有 finding 成功落痕时才存在。文件模式产出可落痕交付物 + 意见书；粘贴文本模式没有原件副本，不生成修订版或批注版，只产出审查意见书，意见书逐条列建议与 `anchor.quote` 核对结果。

   PDF 仅为批注版（高亮与便签），非原生修订（无接受/拒绝），必须向用户说清。Word 修订桥不生成批注，`comment` 类意见统一列于审查意见书。锚点无法定位的 finding 须跳过，并在审查意见书与对话索引中披露 skipped 数量及跳过项；全部 finding 均无法落痕时，只产出审查意见书。

6. **提供后续选项：**
   - 给业务负责人的利益相关者摘要
   - [合同管理系统] 记录创建（如果已连接）
   - 添加到续约登记册（如果发现自动续期条款）

## 示例

文件模式（来源名称为会话内已上传的 `vendor-msa.pdf`）：

```
`skills/contract-law-playbook/references/commands/review.md` vendor-msa.pdf
```

粘贴文本模式（任务文本含 `输入方式：粘贴文本`、`来源名称：粘贴合同.md`）：

```
`skills/contract-law-playbook/references/commands/review.md`
[粘贴协议文本]
```

## 输出

> 注意：本回复由 AI 辅助生成，仅提供一般性参考，不构成法律意见。具体法律问题，请咨询持有执业证的律师或律师事务所。
