# litigation-law 文书模板精简索引

> 由 `scripts/compile/legal_templates.py` 编译生成，请勿手工编辑。
> 模板根目录（运行时绝对路径）：`~/.prismclaw/assets/experts/litigation-law/references/templates/`
> 用 `read` 工具按 `<根目录>/<分类>/<文件名>` 读取正文；裸相对路径会落到工作区，读不到模板。
> 模板目录为本包 `references/templates/`；运行时只读本目录，不跨包引用。
> 所有模板均未经执业律师按现行法条核验，成稿须附法律安全声明；`legal_basis` / `review_by` 仅为编写时参考登记，不构成已核验依据。
> 本表只列本包 6 个分类下确有副本的模板；其他分类不在本包，不要按它们去 read。

## hint → 模板路径（本包可解析 29 套传统入口）

| docType | 暗示文书名 | 模板（相对根目录） | coverage |
|---|---|---|---|
| 民事起诉状 | 民事起诉状 | `民事诉讼/民事起诉状.md` | full |
| 民事答辩状（一审） | 民事答辩状 | `民事诉讼/民事答辩状.md` | generic |
| 民事代理词（一审） | 民事代理词（一审） | `民事诉讼/民事代理词（一审）.md` | full |
| 民事反诉状 | 民事反诉状 | `民事诉讼/民事反诉状.md` | full |
| 行政起诉状 | 行政起诉状 | `行政诉讼/行政起诉状.md` | full |
| 行政复议申请书 | 行政复议申请书 | `行政诉讼/行政复议申请书.md` | full |
| 刑事自诉状 | 刑事自诉状 | `刑事/刑事自诉状.md` | full |
| 管辖权异议申请书 | 管辖权异议申请书 | `程序申请/管辖权异议申请书.md` | full |
| 延期举证申请书 | 延期举证申请书 | `程序申请/延期举证申请书.md` | full |
| 证据清单 | 证据清单 | `民事诉讼/证据清单.md` | full |
| 民事答辩状（二审） | 民事答辩状（二审） | `民事诉讼/民事答辩状（二审）.md` | full |
| 民事上诉状 | 民事上诉状 | `民事诉讼/民事上诉状.md` | full |
| 民事代理词（二审） | 民事代理词（二审） | `民事诉讼/民事代理词（二审）.md` | full |
| 行政上诉状 | 行政上诉状 | `行政诉讼/行政上诉状.md` | full |
| 民事再审申请书 | 民事再审申请书 | `民事诉讼/民事再审申请书.md` | full |
| 执行申请书 | 执行申请书 | `执行与保全/执行申请书（执行实施）.md` | generic |
| 强制执行异议申请书 | 强制执行异议申请书 | `执行与保全/强制执行异议申请书.md` | full |
| 诉前财产保全申请书 | 诉前财产保全申请书 | `执行与保全/诉前财产保全申请书.md` | full |
| 诉前证据保全申请书 | 诉前证据保全申请书 | `执行与保全/诉前证据保全申请书.md` | full |
| 诉中财产保全申请书 | 诉中财产保全申请书 | `执行与保全/诉中财产保全申请书.md` | full |
| 诉中证据保全申请书 | 诉中证据保全申请书 | `执行与保全/诉中证据保全申请书.md` | full |
| 恢复执行申请书 | 恢复执行申请书 | `民事诉讼/恢复执行申请书.md` | full |
| 变更申请执行人申请书 | 变更申请执行人申请书 | `民事诉讼/变更申请执行人申请书.md` | full |
| 支付令申请书 | 支付令申请书 | `特殊程序/支付令申请书.md` | full |
| 撤诉申请书 | 撤诉申请书 | `民事诉讼/撤诉申请书.md` | full |
| 调查取证申请书 | 调查取证申请书 | `民事诉讼/调查取证申请书.md` | full |
| 证人出庭作证申请书 | 证人出庭作证申请书 | `程序申请/证人出庭作证申请书.md` | full |
| 司法鉴定申请书 | 司法鉴定申请书 | `程序申请/司法鉴定申请书.md` | full |
| 诉讼费缓减免申请书 | 缓交（减交、免交）诉讼费申请书 | `程序申请/缓交（减交、免交）诉讼费申请书.md` | full |

## 要素式子类型规则（本包可解析 4 条，43 案由 / 77 组合按 coverage 兜底）

| subType | 模板（相对根目录） | coverage |
|---|---|---|
| 起诉状 | `民事诉讼/民事起诉状.md` | generic |
| 答辩状 | `民事诉讼/民事答辩状.md` | generic |
| 自诉状 | `刑事/刑事自诉状.md` | generic |
| 申请书 | `执行与保全/执行申请书（执行实施）.md` | generic |

## 分组一览

- `刑事/` — 5 份
- `执行与保全/` — 11 份
- `民事诉讼/` — 21 份
- `特殊程序/` — 5 份
- `程序申请/` — 8 份
- `行政诉讼/` — 5 份

## 参考资料（非起草模板）

（本包分类下无参考资料）

## 既有自编模板（包内原有）

- `skills/litigation-drafting/references/templates/agency-opinion.md`
- `skills/litigation-drafting/references/templates/appeal-petition.md`
- `skills/litigation-drafting/references/templates/civil-answer.md`
- `skills/litigation-drafting/references/templates/civil-complaint.md`
- `skills/litigation-drafting/references/templates/enforcement-application.md`
- `skills/litigation-drafting/references/templates/property-preservation-application.md`

## 使用约定

1. 先按上表把用户说的文书映射到**唯一**模板；命中 0 或 ≥2 时按 coverage 处理，不臆造。
2. 用 `read` 按根目录绝对路径读取模板正文；`{{字段名}}` 为待填要素，未知则追问，不得编造事实。
3. `[VERIFY:...]` / `[CITE:...]` 原样保留；所有模板均未经执业律师按现行法条核验，成稿须附法律安全声明，不得作为定稿依据。
4. 既有自编模板的 `fields` 声明与正文 `{{key}}` 占位符一一对应，按声明收集要素。
5. 若同目录存在同名 `.docx`，它是原始 Word 版式母版；Markdown 用于阅读与结构核对，不要声称 Markdown 已保存右对齐、字号、分页或精确表格列宽。
