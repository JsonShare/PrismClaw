# 法律 / 商业文书 Markdown 模板库

本目录是文书起草的内容语料层，**不是前端 24 套提示词槽位**。目标是把可直接用于真实法律业务、商业业务的完整文书沉淀为统一 Markdown 模板。

## 当前规模

- 模板总数：**以 [`INDEX.md`](./INDEX.md) 为准**（编译生成，勿手工维护份数）。`INDEX.md` 由 `scripts/compile/legal_templates.py` 编译生成并纳入 `--verify` 逐字比对。
- 来源构成（历史转换批次）：
  - 法律文书模板（docx）：67
  - legal-docs-cn-master（md）：58
  - D5 自编补全（标 `status: needs_legal_review`）：13
- 分类（14 个）：个人债务、企业函件、刑事、劳动用工、商事合同、委托授权、婚姻家庭、律所与咨询管理、执行与保全、民事诉讼、法律报告、特殊程序、程序申请、行政诉讼。各类份数见 `INDEX.md`。

## 统一规范

### 1. 文件结构

每份模板只含一个 Markdown 文件，结构固定：

```markdown
---
schema_version: 1
id: "分类/模板名"
title: "模板标题"
category: "分类"
doc_type: "文书类型"
source_corpus: "来源语料"
source_path: "来源相对路径"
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

D5 自编补全模板另带 `status: needs_legal_review` 与 `asset_id: drafted-*`；同名异文另带 `asset_id` 稳定标识（见 `catalog.yaml` 的 `duplicate_asset_ids`）。三类扩展字段不改动上表的基础结构。

编译脚本在读取边界（`scan_central()`）强制：`status` 只允许空或 `needs_legal_review`，
且 `status` / `source_corpus: 自编补全` / `asset_id: drafted-*` 三者必须指向同一批模板。
这防的是「单点篡改 status 蒙混为已核验」与「漏标 / 错标」，不防有人把一整份模板的
三个字段全部改成自编补全形状——后者属语料内容治理，超出编译期门禁能力范围。

### 2. 占位符

- 占位符统一为双花括号 `{{字段名}}`，例如 `【姓名】` → `{{姓名}}`。
- 下划线填空统一为 `{{字段名}}`；能从标签识别字段时使用语义字段名（如 `{{身份证号码}}`、`{{住所地}}`），无法识别时退化为 `{{待填写}}`。
- 日期统一为 `{{日期}}`、`{{年份}}`、`{{月日}}`。
- 不再保留裸 `____` / `【】` 混用。

### 3. 标题层级

- 每份文件**有且只有一个一级标题**，等于 `title`。
- 原文重复主标题删除；原 `# ` 标题降级为 `## `。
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

- 每份模板在 frontmatter 保留 `source_corpus` / `source_path` / `source_license`，可回溯。
- `legal-docs-cn-master` 原始仓库声明 MIT；docx 模板集未标明许可证，按用户提供的本地语料处理。
- **所有模板均未经执业律师按现行法条核验**，须经复核后方可用于真实案件；本库不替代法律意见。

## 与现有前端模板的关系

`frontend/subpackages/legal/src/data/templates.ts` 当前 24 套仍是「指令 + 槽位」的提示词模板，适合快速收集信息，但**不是完整法律文书**。本目录提供的是完整正文语料；接入时让模型以本库模板为正文骨架，槽位只负责抽取变量，不能把提示词模板当成最终文书。运行时由技能级精简索引给出 `hint → 模板路径` 映射，模型用 `read` 按 `~/.prismclaw/assets/...` 绝对路径取正文。

## 索引与门禁

- 全量模板：[`INDEX.md`](./INDEX.md) — **编译产物**，`--verify` 逐字比对，链接集合必须与磁盘模板集合一致。
- 前端文书入口覆盖度：[`COVERAGE.md`](./COVERAGE.md) — 分析文档，不由编译生成。
- 编译配置：[`catalog.yaml`](./catalog.yaml) — 分类→专家包映射、`hint_map`、`duplicate_asset_ids`、`element_coverage` 的唯一事实源。
- 生成与校验：`python3 scripts/compile/legal_templates.py`、`--verify`、`--verify-hints`。
- 参考资料标注：正文零 `{{字段名}}` 占位的模板由编译期自动标为「（参考资料）」，不可作为起草模板；`--verify-hints` 断言其不得被 `hint_map` 以 `full` 引用（spec §19）。
