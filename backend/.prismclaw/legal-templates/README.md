# 法律 / 商业文书模板库

本目录是文书起草的内容语料层，**不等同于前端 44 套提示词槽位**。每份模板由 Markdown 阅读稿和可选的同名 DOCX 版式母版组成：Markdown 提供正文、章节、表格和填写位，DOCX 保存原件的字体、字号、对齐、缩进、分页及表格样式。

## 当前规模

- 模板总数：**以 [`INDEX.md`](./INDEX.md) 为准**（编译生成，勿手工维护份数）。`INDEX.md` 由 `scripts/compile/legal_templates.py` 编译生成并纳入 `--verify` 逐字比对。
- 来源构成（历史转换批次）：
  - 法律文书模板（docx）：67
  - legal-docs-cn-master（md）：原 58 份中启用筛选后的 37 份；20 份重叠/部分重叠版本备份在 `.trae/research/legal-template-gap-audit/excluded-20/`，1 份过期 NPL 导航手册备份在 `removed-non-template/`，均不进入专家包
  - D5 自编补全（标 `status: needs_legal_review`）：13
- 分类（14 个）：个人债务、企业函件、刑事、劳动用工、商事合同、委托授权、婚姻家庭、律所与咨询管理、执行与保全、民事诉讼、法律报告、特殊程序、程序申请、行政诉讼。各类份数见 `INDEX.md`。

## 统一规范

### 1. 文件结构

每份模板必须有一个 Markdown 文件和同目录、同 stem 的 `.docx`；当前 117/117 成对存在。Markdown 结构固定：

```markdown
---
schema_version: 1
id: "分类/模板名"
title: "模板标题"
category: "分类"
doc_type: "文书类型"
source_corpus: "来源语料"
source_path: "来源相对路径"
source_docx: "同名模板.docx"
source_docx_sha256: "小写 SHA-256"
source_license: "许可证"
description: "适用场景"
converted_at: "YYYY-MM-DD"
tags: ["分类", "来源简称"]
---

# 模板标题

## 适用场景

...

## 文书正文 / 条款结构
...
```

`source_docx` / `source_docx_sha256` 用于已生成 Word 母版的模板；`source_path` 仍指向原始来源路径，不随分类改名。67 份 DOCX 与 Downloads 原件一致；37 份筛选后开源模板和 13 份自编补全模板的 DOCX 由现有 Word 版式派生，不是外部原件。D5 自编补全模板另带 `status: needs_legal_review` 与 `asset_id: drafted-*`；同名异文另带 `asset_id` 稳定标识（见 `catalog.yaml` 的 `duplicate_asset_ids`）。这些扩展字段不改动基础结构。

编译脚本在读取边界（`scan_central()`）强制：`status` 只允许空或 `needs_legal_review`，
且 `status` / `source_corpus: 自编补全` / `asset_id: drafted-*` 三者必须指向同一批模板。
这防的是「单点篡改 status 蒙混为已核验」与「漏标 / 错标」，不防有人把一整份模板的
三个字段全部改成自编补全形状——后者属语料内容治理，超出编译期门禁能力范围。

### 2. 占位符

- 占位符统一为双花括号 `{{字段名}}`，例如 `【姓名】` → `{{姓名}}`。
- 下划线填空统一为 `{{字段名}}`；能从标签识别字段时使用语义字段名（如 `{{身份证号码}}`、`{{住所地}}`），无法识别时退化为 `{{待填写}}`。
- 落款日期使用 `{{日期}}` 或 `{{落款日期}}`；出生日期、裁判日期、生效日期、收到日期、履行期限等必须使用可区分的语义字段，如 `{{出生日期}}`、`{{裁定日期}}`、`{{履行期限届满日}}`。同一行有多个日期或金额时，不得合并成一个无法分别填写的槽。一个完整日期只保留一个字段，不得写成 `{{待填写}}年{{日期}}`；`{{二〇二六年〇〇月〇〇日}}` 等示例值不得直接充当字段名。
- 不再保留裸 `____` / `【】` 混用；原件本身的嵌套提示或损坏槽位可转换为等价的 `{{语义字段}}`，但不得改变原意。

### 3. 标题层级

- 每份文件正文保留**唯一一级标题**，原则上与 `title` 一致；历史 `title` 带分类前缀或与原 Word 主标题不同的，暂以原正文标题为准，不在版式生成时擅改。
- 原文重复主标题删除；原 `# ` 标题降级为 `## `。
- “诉讼请求”“事实与理由”“请求事项”等一级章节使用 `##`；其下独立的粗体分项使用 `###`，普通编号正文不要仅因以“一、”开头就升为标题。
- 原件的“附件：”“此致”和落款保持独立段落；附件清单不得误升为章节标题。
- 空标题（`## ` 后无文字）删除。
- `说明` / `模板说明` / `使用说明` 统一为 `## 适用场景`。

### 4. 分类映射

| 来源目录 | 统一分类 |
|---|---|
| 企业函件 | 企业函件 |
| 刑事 | 刑事 |
| 劳动 / labor-employment | 劳动用工 |
| 商事 / contract-commercial | 商事合同 |
| 委托授权 | 委托授权 |
| 执行保全 | 执行与保全 |
| 民事 / litigation | 民事诉讼 |
| 法律报告 | 法律报告 |
| 特殊程序 | 特殊程序 |
| 申请书 | 程序申请 |
| 行政 | 行政诉讼 |
| family-law | 婚姻家庭 |
| firm-management | 律所与咨询管理 |
| personal-debt | 个人债务 |

### 5. 来源与许可

- 每份模板在 frontmatter 保留 `source_corpus` / `source_path` / `source_license`，可回溯；有 DOCX 母版时同时校验 `source_docx` 与 `source_docx_sha256`。
- `legal-docs-cn-master` 原始仓库声明 MIT；docx 模板集未标明许可证，按用户提供的本地语料处理。
- **所有模板均未经执业律师按现行法条核验**，须经复核后方可用于真实案件；本库不替代法律意见。

### 6. Word 版式母版

- `INDEX.md` 和各专家包 `index.md` 同时提供 Markdown 与 Word 母版链接。
- 修改正文时先改中心库 Markdown；如果修改的是 DOCX 原件，必须同步更新 `source_docx_sha256`，并重新核对 Markdown 是否仍与原件一致。
- 编译时 DOCX 与 Markdown 下发到相同包、相同分类；manifest 的 `files` 记录 Markdown，`docx_files` 记录 Word 母版及双方 hash。
- `--verify` 会检查 DOCX 源文件、frontmatter hash、包内副本、manifest 和磁盘孤儿文件。删除或篡改任一资产都会失败。
- **Markdown 不是 Word 的无损替代格式。** 右对齐落款、居中标题、字体字号、首行缩进、分页、页眉页脚、合并单元格和精确列宽以 DOCX 为准；需要这些版式时应复制 DOCX 母版，而不是从 Markdown 重新推断。
- 母版可用不等于 Agent 一定会选择、复制或正确填充它；Word 生成链路仍需单独验证。

## 与现有前端模板的关系

`frontend/subpackages/legal/src/data/templates.ts` 当前 44 套仍是「指令 + 槽位」的提示词模板，适合快速收集信息，但**不是完整法律文书**。本目录提供的是完整正文语料；接入时让模型以本库模板为正文骨架，槽位只负责抽取变量，不能把提示词模板当成最终文书。运行时由技能级精简索引给出 `hint → 模板路径` 映射，模型用 `read` 按 `~/.prismclaw/assets/...` 绝对路径取正文。

## 索引与门禁

- 全量模板：[`INDEX.md`](./INDEX.md) — **编译产物**，`--verify` 逐字比对，链接集合必须与磁盘模板集合一致。
- 前端文书入口覆盖度：[`COVERAGE.md`](./COVERAGE.md) — 分析文档，不由编译生成。
- 编译配置：[`catalog.yaml`](./catalog.yaml) — 分类→专家包映射、`hint_map`、`duplicate_asset_ids`、`element_coverage` 的唯一事实源。
- 生成与校验：在 conda `pyclaw` 环境运行 `python scripts/compile/legal_templates.py`、`--verify`、`--verify-hints`。
- 逐份 Word 对照结论与原件自身异常见 [`COVERAGE.md`](./COVERAGE.md) 第 7 节；该台账不构成法律审查意见。
- 参考资料标注：正文零 `{{字段名}}` 占位的模板由编译期自动标为「（参考资料）」，不可作为起草模板；`--verify-hints` 断言其不得被 `hint_map` 以 `full` 引用。
