# 借贷本息计算工作底表

> 本表只规范算术和来源，不提供未经核验的利率、天数或抵充法律规则。所有参数须由案件事实及 research 已核验依据确定。

## 1. 法律参数与算术输入分开记录

下列事项需要证据和法律判断，不能由计算器补出：

```yaml
contract_formed_at: "【日期或待核】"
agreed_annual_rate: "【百分数／无约定／待核】"
default_rate: "【百分数／无约定／待核】"
other_financing_charges: "【金额、性质和证据；脚本不支持费用】"
repayment_allocation_agreement: "【有／无／待核】"
authority_for_allocation: "【真实来源 ID 或待核验】"
rate_cap_authority: "【真实来源 ID、条款及适用版本；未取得则待核验】"
```

每次运行计算器还必须显式提供：

- `valuation_date`：本次暂计基准日，不取系统当天，也不自动替换材料落款日；
- `annual_rate` 与各 `rate_change` 事件：名义年利率小数，例如 `0.06` 表示 6%；
- `day_count`：正整数，例如 365；工具输出 `actual/<day_count>`；
- `include_start`、`include_end`：首段及边界日口径；相邻事件已经计入的一端不重复计数，同日相邻事件不计息；
- `allocation`：`interest_first`（先息后本）或 `principal_first`（先本后息）；
- `rounding.money_quantum`、`rounding.mode`、`rounding.interest_scope`：金额舍入步长、模式和逐段利息舍入。`money_quantum` 可为任意正 Decimal（如 `0.01`、`0.05`、`1`），按 `round(value / quantum) × quantum` 取最近整数倍；当前 `interest_scope` 只接受 `per_segment`；
- `currency` 和按日期、输入顺序排列的 `events`。

金额和利率在 JSON 中使用字符串，避免二进制浮点和 JSON 解析精度损失。现金事件必须已经是 `money_quantum` 的整数倍；例如步长为 `0.05` 时 `6000.00` 可接受，`6000.03` 会被拒绝，脚本不会静默改账。利息按每个计息段及步长独立舍入后计入未付利息，未付利息不再生息。

支持的事件只有：

```json
{"date": "2025-01-10", "type": "disbursement", "amount": "100000.00"}
{"date": "2025-07-10", "type": "repayment", "amount": "6000.00"}
{"date": "2026-01-10", "type": "rate_change", "annual_rate": "0.08"}
```

事件可带 `note`、`source`。不支持费用、复利、利息资本化、以物抵债或自动适用逾期利率；这些事项未核实前不得塞入还款金额或利率字段。未知字段、缺失必填字段、晚于 `valuation_date` 的事件均报错。

## 2. 资金流水

| 序号 | 日期 | 类型：交付／还款／利率变更 | 金额或新年利率 | 付款方 | 收款方 | 凭证编号 | 备注／抵扣约定 |
|---:|---|---|---:|---|---|---|---|
| 1 | 【待填】 | 交付 | 【待填】 | 【待填】 | 【待填】 | 【待填】 | 【待填】 |

## 3. 分段计算

每一段本金或利率变化均单列：

```text
计息天数 = actual 日历间隔按 include_start / include_end 调整，事件共享日不重复
当期原始利息 = 期初本金 × 该段名义年利率 ÷ day_count × 计息天数
当期入账利息 = 原始利息按 rounding.mode 舍入至 money_quantum
先息后本：还款依次冲抵累计未付利息、本金
先本后息：还款依次冲抵本金、累计未付利息
期末本金 = 期初本金 - 本次分配至本金的金额
```

超过当前本金和累计未付利息的还款列为 `unapplied_or_excess`，不自动冲抵其他债务或后续交付。

| 段 | 起止日期 | 天数 | 期初本金 | 年利率 | 当期利息 | 还款 | 抵扣利息 | 抵扣本金 | 期末本金 | 期末未付利息 | 依据／假设 |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| 1 | 【待填】 | 【待填】 | 【待填】 | 【待填】 | 【待填】 | 【待填】 | 【待填】 | 【待填】 | 【待填】 | 【待填】 | 【待填】 |

## 4. 可复现 r6 输入

`tests/fixtures/lending-r6.json` 固定以下事实口径：2025-01-10 交付 100,000 元、年利率 6%、2025-07-10 还款 6,000 元、2026-02-10 还款 10,000 元、暂计至 2026-12-08；`actual/365`、`include_start=true`、`include_end=false`、利息逐段 `ROUND_HALF_UP` 至分。它是待凭证核实的合成测算输入，不是对实际交付或抵扣约定的认定。

```bash
conda run --no-capture-output -n pyclaw python \
  "${PRISMCLAW_PLUGIN_ROOT}/scripts/calculate_lending.py" \
  --input "${PRISMCLAW_PLUGIN_ROOT}/tests/fixtures/lending-r6.json"
```

该 fixture 未提供独立逾期利率，因此 6% 延续至基准日只是“无 `rate_change` 时沿用初始利率”的算术假设，不是对逾期利率或应获支持金额的认定；如主张不同借期内／逾期利率，应提供明确日期并增加 `rate_change` 事件后重算。

同一 fixture 将 `allocation` 改为 `principal_first` 即得到另一独立算术分支；`backend/tests/test_legal_calculation_tools.py` 逐段断言两种顺序的天数、利息、抵扣和余额。另一简化示例为 `tests/fixtures/lending-events.example.json`。

## 5. 结果披露

- 实际交付本金：【金额／无法确定】。
- 累计还款：【金额／无法确定】，其中【待核】现金或第三人代付。
- 按用户主张口径暂计至基准日：本金【】、未付利息【】、其他费用【不纳入本工具】。
- 按另一合理抵扣假设分支（如有）：【金额及差异原因】，不得只给单一顺序而不标假设。
- 后续利息：以【明确本金基数】按【利率／计算公式】自【日期】计算至实际清偿之日；参数待核时不得写成确定诉请。
- 以上为 Decimal 算术测算，不判断时效中断、共同债务或条款效力，不判断利率上限、抵扣约定效力，也不代表法院支持金额或裁判结果。
