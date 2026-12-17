---
name: review
description: '根据您的剧本审查供应商协议、保密协议或 SaaS/软件订阅合同。 从标题中识别协议结构，路由到正确的审查 skill （vendor-agreement-review、nda-review、saas-msa-review），并将输出
  集成到单个备忘录中。当用户说"审查这份合同"、"检查这份MSA/框架协议"、 "这份保密协议可以签吗"、"看看这份SaaS协议"或附加入站协议进行审查时使用。

  '
argument_hint: '[文件路径 | 企业协作文档链接 | [合同管理系统ID] | 粘贴文本]'
category: 商事合同
---

# /review

## 说明

2. **获取协议：** 使用主理人任务中提供的合同正文、附件、可读路径或材料定位。材料已提供时直接审查，不向用户重复追问；确实缺失核心文本时，把缺口写入 handoff 并返回主理人。

3. **阅读文档结构——首先是标题。**

   在阅读正文之前，提取：
   - 主协议标题（例如，"主服务协议"、"保密协议"、"软件订阅服务合同"）
   - 所有附件、附表、补充协议和附录的标题（例如，"附件A — 个人信息处理协议"、"附表一 — 服务等级协议(SLA)"、"补充协议 — 数据安全要求"）

   这是路由信号。不要仅依赖正文关键词——带有"保密条款"的 40 页主服务协议不是保密协议。

4. **根据文档结构选择 skill。**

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
   - 框架协议 + 带自动续期的订单确认书 → vendor-agreement-review + saas-msa-review 覆盖层

   当阅读标题后结构真正模糊时（例如，标题为"协议"且未列出附件的文档），阅读正文的前两页以解决它——然后停止并路由。

5. **不等待二次路由确认。** 团队成员按主理人给定的任务直接执行；在 handoff 中记录实际协议类型、已审文件和路由依据。只有核心材料缺失或交易结构无法靠明确假设推进时，才通过 handoff 返回阻断缺口。

6. **运行审查要点并提交 handoff。** 可以使用 nda-review、vendor-agreement-review、saas-msa-review 等 checklist，但不继承单专家的 `submit_document_review` 交付步骤。按 `legal-workflows` 的 `issue_id/domain/severity/conclusion/basis/source_ids/recommendation` 模型整理发现，调用 `submit_handoff` 交给主理人；不要在成员 session 生成或声明 root 的 Word 修订版、PDF 批注版、合同审查意见书。

7. **后续动作由主理人决定。** 利益相关者摘要、合同系统记录、续约登记和 root 汇编由 Lead 统一安排；成员提交 accepted handoff 后立即停止。

## 示例

```
`skills/contract-law-playbook/references/commands/review.md` vendor-msa.pdf
```

```
`skills/contract-law-playbook/references/commands/review.md` https://example.collab.local/file/ABC123
```

```
`skills/contract-law-playbook/references/commands/review.md`
[粘贴协议文本]
```

## 输出

> 注意：本回复由 AI 辅助生成，仅提供一般性参考，不构成法律意见。具体法律问题，请咨询持有执业证的律师或律师事务所。
