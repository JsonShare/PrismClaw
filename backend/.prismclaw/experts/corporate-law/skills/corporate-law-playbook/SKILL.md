---
name: corporate-law-playbook
name_zh: 公司股权与治理资料
description: >
  股东合作、章程、出资、分红、股权转让、公司决议、书面同意和实体合规的包内参考资料。
  按具体任务读取 references/commands 下的对应文件，不加载并购尽调、数据室或交割流程。
category: 公司股权
---

# 公司股权与治理资料

本技能是公司股权专家的按需资料索引，不是斜杠命令集合。

## 资料

- `references/commands/written-consent.md`：书面决议、适用条件和签署检查。
- `references/commands/entity-compliance.md`：实体合规期限和检查思路；其中的工具命令只是历史流程参考，不代表本包提供对应可执行程序。
- 包根 `references/templates/index.md`：商事合同、企业函件和委托授权模板。

## 使用规则

1. 先确认公司类型、股东和董事结构、章程约定、事项日期及当前登记状态，再选择资料。
2. 不把历史命令中的示例主体、日期、法条、期限或数据当成当前事实；需要核验的内容标为 `[待核验]`。材料落款日、事实截止日、约定截止日和本次分析基准日分别记录，不得用运行当天替换材料日或未经核实的期后事实。
3. 输入充分时必须使用 `${PRISMCLAW_PLUGIN_ROOT}/skills/corporate-law-playbook/scripts/calculate_corporate_facts.py` 计算日历天数、持股比例和稀释，不得自行心算精确日期、比例或变动百分点。输入必须显式提供 `as_of_date` 与 `facts`；缺实缴信息时 `paid_status` 填 `unknown`，不得从期限已过推定未缴。
4. 上述工具只输出日历关系、申报状态和算术结果，不输出出资违约、催告完成、失权、股东资格丧失或条款／决议有效无效的判断。即使 `as_of_date` 晚于出资期限，也只能陈述日历经过及截至 `facts_through` 的已知状态；期后是否缴纳、是否催缴及其法律效果另行核查。
5. 涉及收购、投资入股、数据室尽调、披露时间表或交割时，不在本技能中拼凑并购流程；明确记录超出本包范围的事项。
6. 所有决议、协议和合规清单均须按现行法律、章程和登记机关要求复核。

## 确定性计算工具

脚本：`${PRISMCLAW_PLUGIN_ROOT}/skills/corporate-law-playbook/scripts/calculate_corporate_facts.py`。输入为完整 JSON，顶层固定 `operation`、`as_of_date`、`facts`；未知字段会报错，不读取运行当天。

```bash
conda run --no-capture-output -n pyclaw python \
  "${PRISMCLAW_PLUGIN_ROOT}/skills/corporate-law-playbook/scripts/calculate_corporate_facts.py" \
  --input "${PRISMCLAW_PLUGIN_ROOT}/skills/corporate-law-playbook/scripts/examples/contribution-r6.json"
```

支持三种 `operation`：

1. `date_interval`：`start_date`、`end_date`、`include_start`、`include_end`。只计算实际日历日和 `end-start` 的经过天数，允许历史或未来端点；`as_of_date` 仅为显式报告基准，不替换端点，也不把未来端点认定为已发生事实。不判断工作日、法定期限、时效或起算规则。
2. `contribution_calendar`：必填 `material_date`、`due_date`、`as_of_date`；可选 `facts_through`、`paid_status`（`unknown`／`unpaid`／`partially_paid`／`paid`）。状态必须与 `facts_through` 一起提供；省略时按 `unknown`。允许为历史复算传入早于 `material_date` 的 `as_of_date`，只要求 `facts_through <= as_of_date`；输出三者先后关系和带正负号的日历差，不把材料日强制当成基准日，也不把期限经过写成违约、催告完成或失权。
3. `equity_dilution`：必填 `change_date`（不得晚于 `as_of_date`，仅为算术变动日，不证明决议、协议或登记生效）；`basis` 固定为 `units`，`shareholders` 与 `new_shareholders` 分别给出唯一 `id` 和非负 `units`，`rounding.percentage_quantum` 为任意有限正 Decimal（最大 100）及 `ROUND_HALF_UP`／`ROUND_HALF_EVEN`。步长可为 `0.01`、`0.05`、`1` 等；计算为 `round(value / quantum) × quantum`，不是仅按小数位 `quantize`。本操作仅覆盖新增股东认购新发行份额；现有股东追加认购、股权转让、期权、可转债、回购、代持或表决权安排不得套用，需另建明确的发行后份额表复核。输出各股东发行前后比例、变动百分点、相对稀释比例及显示合计尾差，不推断法律效果。

其他样例位于同目录 `scripts/examples/`。金额、份额和比例使用 JSON 字符串。工具结果是算术底稿；章程、股东协议、实缴凭证、登记和期后事实仍须核验，法律有效性由专业判断处理。
