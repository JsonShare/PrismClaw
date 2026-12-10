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

1. **获取协议：** 从本轮附件清单读取实际审查文件；任务文本的「输入方式 / 来源名称」只用于展示与核对。粘贴文本同样以物化后的附件及其 `source_ref` 为准。若附件清单没有对应文件，请明确报告，不要按来源名称猜测 inbox 路径。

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

4. **运行 skill。** 完全遵循每个 skill 的工作流。如果适用多个 skills，按顺序运行它们，把结论合并成**一份** findings 数组，不要生成多份结论。

5. **提交结论并生成交付物。** 结论只能经 `submit_review_findings` 工具提交；
   不要执行 bash、不要拼路径、不要手写 `findings.json`、不要调用 `present_files`。
   起草过程中的工作稿与中间 JSON 一律写 `tool_results/`，不写 `outbox/`
   （交付型运行中 outbox 由本工具独占，write/edit 直写会被拒）。

   工具参数：

   - `source_ref`：本轮附件清单中实际审查文件的 `att_...`，必填；不接受 `source_name`、文件名或路径。
   - `findings`：第 4 步合并后的结论数组，字段契约、`anchor.quote` 唯一命中要求与四条硬规则以 `commercial-review-workflow` 的执行契约为准。
   - `review`：立场 / 审查口径 / 合同类型 / 审阅人等留档参数。

   工具内部生成 `audit_id`、校验 findings、写 `tool_results/<audit_id>/findings.json` 与
   `apply_report.json`，并在 `outbox/<audit_id>/` 生成交付物，返回索引表。产物写入
   `outbox/` 后自动进入右侧交付物面板，无需任何声明。

   交付物语义：Word 原件出原生审阅修订版（可接受/拒绝），PDF 原件出高亮 + 批注
   卡片版（**非原生修订，无接受/拒绝**，须向用户说清），粘贴文本没有原件副本、
   只出审查意见书。审查意见书始终产出；全部 finding 无法落痕时只出意见书。

   工具返回错误时，按错误原因修正 findings 并**重新调用本工具**，不要改用其它方式
   生成文件，也不要推测「缺少依赖」。对话只贴工具返回的索引表与跳过数量，
   不复述长篇分析、不编造链接。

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
