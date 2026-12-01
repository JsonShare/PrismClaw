# 商事合同模板索引

本目录是商事合同模板的权威来源。模板正文不自动内联；按下列相对路径用核心 `read` 工具按需读取。每条路径均相对本技能目录。

| 模板 | 相对路径 | 用途 |
|---|---|---|
| 买卖合同 | `references/templates/sale-contract.md` | 货物买卖交易，约定标的、数量价款、交付验收、付款与违约责任 |
| 服务合同 | `references/templates/service-contract.md` | 服务采购/委托，约定服务范围、期限、费用、验收标准与成果归属 |
| 租赁合同 | `references/templates/lease-contract.md` | 不动产或设备租赁，约定租赁物、期限、租金押金、维修与转租 |
| 保密协议（NDA） | `references/templates/nda.md` | 商业秘密披露前的双向/单向保密约定，界定保密信息、义务、期限与违约 |

## 使用约定

- 每个模板的 YAML 头声明固定字段与 `fields`（动态表单要素），正文用 `{{key}}` 表示待填要素。
- `[VERIFY:...]` 需人工核实，`[CITE:...]` 需标注来源；两者不进入表单。
- 表单要素与正文占位符必须一一对应；新增要素须同步更新 `fields` 声明。
- 模板引用的法律以 YAML `legal_basis` 为准，注意 `review_by` 与 `expires_at` 时效。
