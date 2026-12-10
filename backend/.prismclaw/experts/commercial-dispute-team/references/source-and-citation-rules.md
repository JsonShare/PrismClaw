# 来源、引用与待核验规则

## 来源登记

每个 `sources[]` 至少记录：

- `source_id`：本任务内唯一，例如 `S-STATUTE-001`、`S-CASE-001`、`S-MATERIAL-001`；
- `title`：法规、案例、合同或证据名称；
- `source_type`：`statute`、`judicial_interpretation`、`regulation`、`case`、`court_material`、`contract`、`communication`、`payment_record`、`other`；
- `verification_status`：`verified_primary`（实际取得可复核正式原文）、`user_provided`（仅证明用户提供该材料，不证明内容真实）、`snippet_only`、`unverified`；
- `locator`：条款项、页码、案号、URL、文件路径或案卷定位；
- `content_status`：`full_relevant_text`、`excerpt`、`summary_only`、`metadata_only`；
- 实际检索/读取工具、取得时间和限制（如可记录）。

## 命题绑定

`claims[]` 中每项至少包含 `claim_id`、`text`、`source_ids`、`verification_status`。

1. 法律命题没有真实来源时，`source_ids` 为空、状态为 `unverified`，并把该 `claim_id` 放入 `unverified_items`；不得编造来源 ID。
2. 搜索摘要、模型记忆和未打开的链接不得标为 `verified_primary`。
3. 用户陈述可以作为案情来源，但不能据此证明法律规定或客观事实必然为真。
4. 案例须区分案号线索与完整裁判文书；未核对审级、程序和后续结果时明确标注。
5. 引用合同或证据须定位到文件、版本、条款/页码；无法定位时写“材料位置待补”。
6. 主理人汇编时不得删除 `[待核验]`，不得把“一方主张”改写成“法院已查明”。

## 检索失败

按顺序处理：记录实际工具与错误；只重试失败查询或更换可用来源；仍失败则输出已取得材料、检索式、未覆盖问题和补检计划。不得用虚构法条、案号、检索数量或“通常认为”填补空白。

## 期限特别规则

任何答辩、举证、上诉、保全、执行或时效结论，须区分：文书作出日、送达日、当事人/程序类型、节假日与顺延、起算和届满规则、是否存在中止/中断。缺少关键事实时只能给紧急核验提示，不能给确定日期。
