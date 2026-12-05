# 文书起草模板覆盖度分析（v2 · 2026-12-02 收尾）

本表核对「前端 24 套传统文书入口」与「中心库模板（份数见 `INDEX.md`）」的 **hint → template** 映射。唯一事实源是 `catalog.yaml` 的 `hint_map`，由 `scripts/compile/legal_templates.py --verify-hints` 常驻断言。

## 口径边界（避免与另一张矩阵混淆）

- 本表按**中心库语料**核对：库中存在可解析的模板即记为有覆盖。
- `.trae/specs/legal-drafting-template-loop/spec.md` §6.4 的矩阵按**技能包内副本 + 暗示语四名一致**核对，是更严格的另一维度（精确对齐 2 / 歧义 7 / 零对应 12 / 断链 3）。v3 已用 `hint_map` 显式绑定消除歧义，但两张表统计对象不同，数字不可直接比较。
- `coverage: full` = 存在精确同名模板；`generic` = 只有通用 / 近似模板，须按案情改写；`missing` = 无对应（当前 0）。
- **「有模板」不等于「模型可用」**：运行时靠技能级 `central-index.md` 经 `doc_inline` 内联，再由 `read` 按 `~/.prismclaw/assets/experts/<包>/references/templates/...` 绝对路径取正文（见 spec §16）。本机 `~/.prismclaw/assets` 为旧快照时，需启动同步后才生效。

## 结论

- **24 / 24 入口均可解析到中心库模板**（22 `full` + 2 `generic`），**0 明确缺口**；旧版「6 类缺口 / 7 行 ❌」已由 D5 补齐 13 份精确模板消除。
- **所有模板（含 13 份自编补全与 125 份语料转换）均未经执业律师按现行法条核验，不得作为定稿依据**；成稿须附法律安全声明。`status: needs_legal_review` 只标记「自编补全」身份，不是「其余模板已核验」的意思。
- 中心库含指南 / 话术 / 清单 / 速查索引类资产（T2.2 未拆分），使用前须人工判定资产类型，不能一律当文书正文。
- 模板是骨架而非可直接提交的文书；当事人、金额、日期、案号一律以 `{{字段名}}` 待填，未知则追问，不得编造。

## 逐项核对（25 个入口）

| 前端入口 | coverage | hint（暗示文书名） | 模板（中心库相对路径） | 备注 |
|---|---|---|---|---|
| 自由起草 | 不需要 | — | — | 完全靠用户自述，不设模板 |
| 民事起诉状 | full | 民事起诉状 | `民事诉讼/民事起诉状.md` | 同名异文组，靠 `asset_id` 显式消歧 |
| 民事答辩状（一审） | generic | 民事答辩状 | `民事诉讼/民事答辩状.md` | 收尾句已改词序对齐 `title` |
| 民事代理词（一审） | full | 民事代理词（一审） | `民事诉讼/民事代理词（一审）.md` | D5 自编补全 · needs_legal_review |
| 民事反诉状 | full | 民事反诉状 | `民事诉讼/民事反诉状.md` | D5 自编补全 · needs_legal_review |
| 行政起诉状 | full | 行政起诉状 | `行政诉讼/行政起诉状.md` | |
| 行政复议申请书 | full | 行政复议申请书 | `行政诉讼/行政复议申请书.md` | |
| 刑事自诉状 | full | 刑事自诉状 | `刑事/刑事自诉状.md` | |
| 管辖权异议申请书 | full | 管辖权异议申请书 | `程序申请/管辖权异议申请书.md` | D5 自编补全 · needs_legal_review |
| 延期举证申请书 | full | 延期举证申请书 | `程序申请/延期举证申请书.md` | D5 自编补全 · needs_legal_review |
| 证据清单 | full | 证据清单 | `民事诉讼/证据清单.md` | D5 自编补全 · needs_legal_review |
| 民事答辩状（二审） | full | 民事答辩状（二审） | `民事诉讼/民事答辩状（二审）.md` | D5 自编补全 · needs_legal_review |
| 民事上诉状 | full | 民事上诉状 | `民事诉讼/民事上诉状.md` | |
| 民事代理词（二审） | full | 民事代理词（二审） | `民事诉讼/民事代理词（二审）.md` | D5 自编补全 · needs_legal_review |
| 行政上诉状 | full | 行政上诉状 | `行政诉讼/行政上诉状.md` | |
| 民事再审申请书 | full | 民事再审申请书 | `民事诉讼/民事再审申请书.md` | |
| 执行申请书 | generic | 执行申请书 | `执行与保全/执行申请书（执行实施）.md` | 通用执行实施模板，须按案情改写 |
| 强制执行异议申请书 | full | 强制执行异议申请书 | `执行与保全/强制执行异议申请书.md` | D5 自编补全 · needs_legal_review |
| 律师函 | full | 律师函 | `企业函件/律师函.md` | 属 `corporate-law` / `contract-law` 域；`litigation-law` 包无此分类，其精简索引已裁剪 |
| 法律意见书（民事） | full | 民事法律意见书 | `法律报告/民事法律意见书.md` | D5 自编补全 · needs_legal_review；同上索引已裁剪 |
| 法律意见书（非诉） | full | 非诉法律意见书 | `法律报告/非诉法律意见书.md` | D5 自编补全 · needs_legal_review；同上索引已裁剪 |
| 诉前财产保全申请书 | full | 诉前财产保全申请书 | `执行与保全/诉前财产保全申请书.md` | |
| 诉前证据保全申请书 | full | 诉前证据保全申请书 | `执行与保全/诉前证据保全申请书.md` | D5 自编补全 · needs_legal_review |
| 诉中财产保全申请书 | full | 诉中财产保全申请书 | `执行与保全/诉中财产保全申请书.md` | D5 自编补全 · needs_legal_review |
| 诉中证据保全申请书 | full | 诉中证据保全申请书 | `执行与保全/诉中证据保全申请书.md` | D5 自编补全 · needs_legal_review |

## 统计口径

- 中心库模板：份数见 `INDEX.md`；构成 = 67（docx 转换）+ 58（legal-docs-cn-master）+ 13（D5 自编补全，全部 `needs_legal_review`）
- 分类：**14**
- 前端入口：**25**（含「自由起草」1，不依赖模板）
- `hint_map`：**24**（22 `full` / 2 `generic` / 0 `missing`）
- 同名异文：**7 组 14 份**，均有稳定 `asset_id`
- 要素式：**43 案由 / 77 组合**，按 `element_coverage.sub_type_rules` 规则化标 `generic`，不逐条手写

## 与编译门禁的关系

- `INDEX.md`、12 个专家包内的 453 份分组副本、2 个技能级 `central-index.md` 由 `scripts/compile/legal_templates.py` 生成；另有 8 个法律专家包使用不同的模板体系，不在该脚本覆盖范围内。
- `--verify` 逐字比对 `INDEX.md` 与两个精简索引，并校验链接集合 == 磁盘模板集合；`--verify-hints` 断言四名一致、命中唯一性、稳定 ID、77 组合 coverage。
- v5：`--verify` 新增包级 `index.md` 与 `render_index()` 逐字比对（**九项**）；`--verify-hints` 断言参考资料（正文零 `{{字段名}}` 占位，当前 7 份）不得被 `hint_map` / `sub_type_rules` 以 `full` 引用。
- 编译脚本在 `scan_central()` 读取边界执行未核验状态门禁：`status` 白名单（禁止任何「已核验」态）+ `status` / `source_corpus` / `asset_id` 三方一致 + `asset_id` 全局唯一 + `schema_version`；`build` / `--verify` / `--verify-hints` 三条路径都必经，改值重编译无法绕过。
- `--verify` 的设计要求：篡改精简索引、篡改 `INDEX.md` 份数或删除精简索引时应返回 `FAIL`（exit 1）。当前仓库有正向校验，尚无对应负向自动化测试或执行记录，不能据此声称负向探针已验证。
