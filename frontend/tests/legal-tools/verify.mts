import assert from 'node:assert/strict'
import { toLegalRmbUppercase, toChineseReadout, sanitizeAmountInput } from '../../subpackages/legal/src/lib/tools/rmbUpper.ts'
import {
  calcPropertyFee,
  calcPreservationFee,
  calcExecutionFee,
  applyHalfFee,
  calcAppealFee,
  calcFeeShare,
} from '../../subpackages/legal/src/lib/tools/litigationFee.ts'
import { calcSeverance, severanceMonths } from '../../subpackages/legal/src/lib/tools/severance.ts'
import { calcRiskAgencyCap, calcReferenceFee } from '../../subpackages/legal/src/lib/tools/lawyerFee.ts'
import { calcOffset } from '../../subpackages/legal/src/lib/tools/offset.ts'
import { calcDelayInterest, DELAY_DAILY_RATE } from '../../subpackages/legal/src/lib/tools/delayInterest.ts'
import { calcDeposit, calcPenaltyAdjust, calcSimpleInterest } from '../../subpackages/legal/src/lib/tools/breach.ts'

let pass = 0
let fail = 0
const eq = (name, actual, expect) => {
  try {
    assert.equal(actual, expect)
    pass++
    console.log(`PASS ${name} = ${JSON.stringify(actual)}`)
  } catch {
    fail++
    console.log(`FAIL ${name}: 实际 ${JSON.stringify(actual)} ≠ 期望 ${JSON.stringify(expect)}`)
  }
}
const near = (name, actual, expect, tol = 0.01) => {
  if (Math.abs(actual - expect) <= tol) {
    pass++
    console.log(`PASS ${name} = ${actual}`)
  } else {
    fail++
    console.log(`FAIL ${name}: 实际 ${actual} ≠ 期望 ${expect}`)
  }
}

console.log('\n===== 1. 金额大写（票据规则） =====')
eq('0', toLegalRmbUppercase(0), '人民币零元整')
eq('1', toLegalRmbUppercase(1), '人民币壹元整')
eq('10', toLegalRmbUppercase(10), '人民币壹拾元整')
eq('100', toLegalRmbUppercase(100), '人民币壹佰元整')
eq('1000', toLegalRmbUppercase(1000), '人民币壹仟元整')
eq('10000', toLegalRmbUppercase(10000), '人民币壹万元整')
eq('100000', toLegalRmbUppercase(100000), '人民币壹拾万元整')
eq('1000000', toLegalRmbUppercase(1000000), '人民币壹佰万元整')
eq('1234.56', toLegalRmbUppercase(1234.56), '人民币壹仟贰佰叁拾肆元伍角陆分')
eq('1008（中间零）', toLegalRmbUppercase(1008), '人民币壹仟零捌元整')
eq('10000.05（元零分）', toLegalRmbUppercase(10000.05), '人民币壹万元零伍分')
eq('100000000', toLegalRmbUppercase(100000000), '人民币壹亿元整')
eq('100000000.01', toLegalRmbUppercase(100000000.01), '人民币壹亿元零壹分')
eq('0.5', toLegalRmbUppercase(0.5), '人民币零元伍角')
eq('负数', toLegalRmbUppercase(-1234.56), '负壹仟贰佰叁拾肆元伍角陆分')
eq('字符串带逗号', toLegalRmbUppercase('1,234.56'), '人民币壹仟贰佰叁拾肆元伍角陆分')

console.log('\n===== 2. 中文读数 =====')
eq('100', toChineseReadout(100), '一百')
eq('1234.56', toChineseReadout(1234.56), '一千二百三十四点五六')
eq('10000', toChineseReadout(10000), '一万')
eq('0', toChineseReadout(0), '零')

console.log('\n===== 3. 输入清理 =====')
eq('千分位', sanitizeAmountInput('1,234,567.89'), '1234567.89')
eq('过滤字母', sanitizeAmountInput('abc1234元'), '1234')
eq('多个小数点', sanitizeAmountInput('12.3.4'), '12.34')

console.log('\n===== 4. 案件受理费（第13条累进） =====')
near('1万', calcPropertyFee(10000).total, 50)
near('10万', calcPropertyFee(100000).total, 2300)
near('20万', calcPropertyFee(200000).total, 4300)
near('50万', calcPropertyFee(500000).total, 8800)
near('100万', calcPropertyFee(1000000).total, 13800)
near('200万', calcPropertyFee(2000000).total, 22800)
near('500万', calcPropertyFee(5000000).total, 46800)
near('1000万', calcPropertyFee(10000000).total, 81800)
near('2000万', calcPropertyFee(20000000).total, 141800)
near('5000万', calcPropertyFee(50000000).total, 291800)
eq('0元', calcPropertyFee(0).total, 50)

console.log('\n===== 5. 保全费（5000封顶） =====')
eq('1000元', calcPreservationFee(1000).total, 30)
near('10万', calcPreservationFee(100000).total, 1020)
near('50万（未达封顶）', calcPreservationFee(500000).total, 30 + 990 + 2000)
near('89.6万（临界封顶）', calcPreservationFee(896000).total, 5000)
near('100万（封顶）', calcPreservationFee(1000000).total, 5000)

console.log('\n===== 6. 执行费 =====')
near('1万', calcExecutionFee(10000).total, 50)
near('50万', calcExecutionFee(500000).total, 7400)
near('500万', calcExecutionFee(5000000).total, 52400)
near('1000万', calcExecutionFee(10000000).total, 77400)
near('2000万', calcExecutionFee(20000000).total, 87400)

console.log('\n===== 7. 经济补偿月数折算 =====')
eq('满1年', severanceMonths('2020-01-01', '2021-01-01').months, 1)
eq('满1年1天', severanceMonths('2020-01-01', '2021-01-02').months, 1.5)
eq('1年6个月', severanceMonths('2020-01-01', '2021-07-01').months, 2)
eq('1年5个月', severanceMonths('2020-01-01', '2021-06-01').months, 1.5)
eq('跨月1天(0.5N)', severanceMonths('2025-01-31', '2025-02-01').months, 0.5)
eq('同一天(0)', severanceMonths('2025-01-31', '2025-01-31').months, 0)
eq('日期倒挂valid', severanceMonths('2021-01-01', '2020-01-01').valid, false)
eq('2月31日无效', severanceMonths('2024-02-31', '2024-03-01').valid, false)

console.log('\n===== 8. 经济补偿金额 =====')
const s1 = calcSeverance({ startDate: '2020-01-01', endDate: '2023-01-01', monthlyAvgWage: 10000, kind: 'n' })
eq('3年 N', s1.nAmount, 30000)
eq('3年 未封顶', s1.cappedByTripleAvg, false)

const s2 = calcSeverance({
  startDate: '2010-01-01',
  endDate: '2023-01-01',
  monthlyAvgWage: 50000,
  kind: 'n',
  localAvgWage: 10000,
})
eq('13年高薪 → 12年封顶', s2.nMonths, 12)
eq('高薪基数=3倍社平', s2.wageBase, 30000)
eq('高薪 N', s2.nAmount, 360000)
eq('触发12年封顶', s2.cappedByTwelveYears, true)

const s3 = calcSeverance({
  startDate: '2020-01-01',
  endDate: '2023-01-01',
  monthlyAvgWage: 10000,
  kind: 'n_plus_1',
  lastMonthWage: 12000,
})
eq('N+1 代通知金用上月工资', s3.noticePay, 12000)
eq('N+1 合计', s3.total, 30000 + 12000)

const s4 = calcSeverance({ startDate: '2020-01-01', endDate: '2023-01-01', monthlyAvgWage: 10000, kind: 'double_n' })
eq('2N', s4.total, 60000)

// 关键：高薪 + 2N，2N 是封顶后 N 的两倍
const s5 = calcSeverance({
  startDate: '2010-01-01',
  endDate: '2023-01-01',
  monthlyAvgWage: 50000,
  kind: 'double_n',
  localAvgWage: 10000,
})
eq('高薪 2N = 360000*2', s5.total, 720000)

console.log('\n===== 9. 风险代理上限 =====')
near('100万 上限18%', calcRiskAgencyCap(1000000).maxAllowedFee, 180000)
near('500万', calcRiskAgencyCap(5000000).maxAllowedFee, 180000 + 4000000 * 0.15)
near('1000万', calcRiskAgencyCap(10000000).maxAllowedFee, 180000 + 600000 + 5000000 * 0.12)
near('5000万', calcRiskAgencyCap(50000000).maxAllowedFee, 180000 + 600000 + 600000 + 40000000 * 0.09)
eq('分段数(100万)', calcRiskAgencyCap(1000000).breakdown.length, 1)
eq('分段数(5000万)', calcRiskAgencyCap(50000000).breakdown.length, 4)

console.log('\n===== 10. 参考报价 =====')
near('10万 起步6000 vs 8%=8000 → 8000', calcReferenceFee(100000).total, 8000)
near('5万 8%=4000 < 6000 → 6000', calcReferenceFee(50000).total, 6000)
near('100万', calcReferenceFee(1000000).total, 8000 + 400000 * 0.06 + 500000 * 0.05)
near('系数1.5', calcReferenceFee(1000000, 1.5).total, (8000 + 24000 + 25000) * 1.5)

console.log('\n===== 11. 债之冲抵（第561条：费用→利息→本金） =====')
const o1 = calcOffset({
  principal: 100000,
  initialExpense: 2000,
  startDate: '2024-01-01',
  annualRatePercent: 3.65,
  yearBasis: 365,
  repayments: [{ date: '2024-07-01', amount: 20000 }],
})
const r1 = o1.rows[0]
eq('天数', r1.days, 182)
near('期间利息', r1.periodInterest, 1820)
eq('先冲费用', r1.paidToExpense, 2000)
eq('再冲利息', r1.paidToInterest, 1820)
eq('最后冲本金', r1.paidToPrincipal, 16180)
eq('剩余本金', r1.principalAfter, 83820)
eq('剩余费用', r1.unpaidExpenseAfter, 0)
eq('剩余利息', r1.unpaidInterestAfter, 0)

// 还款不足以清息：应全部冲息，本金不动
const o2 = calcOffset({
  principal: 100000,
  startDate: '2024-01-01',
  annualRatePercent: 10,
  repayments: [{ date: '2024-07-01', amount: 1000 }],
})
eq('不足清息时本金不动', o2.rows[0].principalAfter, 100000)
eq('不足清息时已冲利息', o2.rows[0].paidToInterest, 1000)
// 期间利息 100000×10%/365×182 = 4986.30，已付 1000 → 仍欠 3986.30
near('仍欠利息', o2.finalUnpaidInterest, 100000 * 0.1 / 365 * 182 - 1000, 0.01)

// 多笔 + 截止日
const o3 = calcOffset({
  principal: 100000,
  startDate: '2024-01-01',
  annualRatePercent: 3.65,
  repayments: [
    { date: '2024-07-01', amount: 20000 },
    { date: '2025-01-01', amount: 50000 },
  ],
  settleDate: '2025-06-01',
})
eq('两笔还款行数', o3.rows.length, 2)
eq('无初始费用', o3.rows[0].paidToExpense, 0)
console.log('   最终:', JSON.stringify({
  p: o3.finalPrincipal, i: o3.finalUnpaidInterest, e: o3.finalUnpaidExpense, total: o3.totalRemaining,
}))
// 手算校验（独立算过）：
//   第一笔 2024-07-01（182 天）利息 100000×3.65%/365×182 = 1820.00，
//     还 20000 → 冲息 1820，冲本金 18180，余 81820.00
//   第二笔 2025-01-01（184 天）利息 81820×3.65%/365×184 = 1505.49，
//     还 50000 → 冲息 1505.49，冲本金 48494.51，余 33325.49
//   截止 2025-06-01（151 天）只计息：33325.49×3.65%/365×151 = 503.21
near('最终本金', o3.finalPrincipal, 33325.49, 0.01)
near('截止日累计利息', o3.finalUnpaidInterest, 503.21, 0.01)
near('剩余总额', o3.totalRemaining, 33325.49 + 503.21, 0.02)

// 顺序错乱输入应自动排序
const o4 = calcOffset({
  principal: 10000,
  startDate: '2024-01-01',
  annualRatePercent: 0,
  repayments: [
    { date: '2024-06-01', amount: 100 },
    { date: '2024-03-01', amount: 100 },
  ],
})
eq('自动按日期排序', o4.rows[0].payDate, '2024-03-01')

// 无效输入
eq('无效起始日', calcOffset({ principal: 1000, startDate: 'bad', annualRatePercent: 1, repayments: [] }).rows.length, 0)

console.log('\n===== 12. 诉讼费补算：减半 =====')
near('100万 调解减半', applyHalfFee(calcPropertyFee(1000000), 'mediation').total, 6900)
near('100万 撤诉减半', applyHalfFee(calcPropertyFee(1000000), 'withdraw').total, 6900)
near('100万 简易程序减半', applyHalfFee(calcPropertyFee(1000000), 'summary').total, 6900)
near('100万 不减半', applyHalfFee(calcPropertyFee(1000000), 'none').total, 13800)

console.log('\n===== 13. 二审受理费（第17条，按不服部分） =====')
near('不服部分 20万', calcAppealFee(200000).total, 4300)
near('全案 100万', calcAppealFee(1000000).total, 13800)

console.log('\n===== 14. 费用分担（第29条） =====')
const sh = calcFeeShare(13800, 70)
near('被告负担 70%', sh.defendantBears, 9660)
near('原告负担 30%', sh.plaintiffBears, 4140)
near('两者合计守恒', sh.defendantBears + sh.plaintiffBears, 13800)
const sh0 = calcFeeShare(10000, 0)
near('胜诉 0% 全由原告承担', sh0.plaintiffBears, 10000)
const sh100 = calcFeeShare(10000, 100)
near('胜诉 100% 全由被告承担', sh100.defendantBears, 10000)
const shOver = calcFeeShare(10000, 150)
near('比例超 100 被夹紧', shOver.defendantBears, 10000)

console.log('\n===== 15. 迟延履行金（日万分之一点七五） =====')
eq('费率常量', DELAY_DAILY_RATE, 0.000175)
// 10 万本金，届满 2024-01-01，履行 2024-01-31 → 30 天
const d1 = calcDelayInterest({ principal: 100000, dueDate: '2024-01-01', payDate: '2024-01-31' })
eq('迟延 30 天', d1.days, 30)
near('加倍利息 = 100000*0.000175*30', d1.amount, 525)
// 闰年跨 2 月：2024-02-01 → 2024-03-01 = 29 天（2024 是闰年）
const d2 = calcDelayInterest({ principal: 100000, dueDate: '2024-02-01', payDate: '2024-03-01' })
eq('闰年 2 月 29 天', d2.days, 29)
const d3 = calcDelayInterest({ principal: 100000, dueDate: '2023-02-01', payDate: '2023-03-01' })
eq('平年 2 月 28 天', d3.days, 28)
// 履行日 = 届满日 → 无迟延
eq('同日无迟延', calcDelayInterest({ principal: 100000, dueDate: '2024-01-01', payDate: '2024-01-01' }).valid, false)
// 本金为 0
eq('本金为 0 无效', calcDelayInterest({ principal: 0, dueDate: '2024-01-01', payDate: '2024-02-01' }).valid, false)
// 一年：2023-01-01 → 2024-01-01 = 365 天
const d4 = calcDelayInterest({ principal: 200000, dueDate: '2023-01-01', payDate: '2024-01-01' })
eq('整年 365 天', d4.days, 365)
near('20 万一年', d4.amount, 200000 * 0.000175 * 365)

console.log('\n===== 16. 定金罚则（第586、587条） =====')
// 标的 100 万，约定定金 30 万 → 有效 20 万，超出 10 万
const dep1 = calcDeposit({
  contractAmount: 1000000,
  depositAmount: 300000,
  breachedBy: 'payer',
  delivered: true,
})
near('有效定金 = 20%', dep1.effectiveDeposit, 200000)
near('超出部分', dep1.excessAmount, 100000)
near('给付方违约：守约方留存=有效定金', dep1.penaltyAmount, 300000)

const dep2 = calcDeposit({
  contractAmount: 1000000,
  depositAmount: 300000,
  breachedBy: 'receiver',
  delivered: true,
})
near('收受方违约：双倍 20 万 + 超出 10 万', dep2.penaltyAmount, 500000)

const dep3 = calcDeposit({
  contractAmount: 1000000,
  depositAmount: 100000,
  breachedBy: 'receiver',
  delivered: true,
})
near('未超 20%：双倍返还 20 万', dep3.penaltyAmount, 200000)
near('未超 20%：无超出部分', dep3.excessAmount, 0)

// 未交付定金 → 不适用罚则
const dep4 = calcDeposit({
  contractAmount: 1000000,
  depositAmount: 100000,
  breachedBy: 'payer',
  delivered: false,
})
eq('未交付定金无效', dep4.valid, false)
// 恰好 20% 边界
const dep5 = calcDeposit({
  contractAmount: 1000000,
  depositAmount: 200000,
  breachedBy: 'payer',
  delivered: true,
})
near('恰好 20% 无超出', dep5.excessAmount, 0)
near('恰好 20% 有效定金', dep5.effectiveDeposit, 200000)

console.log('\n===== 17. 违约金调整（第585条 + 通则解释65条） =====')
// 损失 10 万 → 临界线 13 万
const p1 = calcPenaltyAdjust({ agreedPenalty: 200000, actualLoss: 100000 })
near('临界线 = 损失×1.3', p1.threshold, 130000)
eq('20 万 > 13 万 → 过分高于', p1.excessive, true)
const p2 = calcPenaltyAdjust({ agreedPenalty: 130000, actualLoss: 100000 })
eq('恰好 13 万 不算过高', p2.excessive, false)
const p3 = calcPenaltyAdjust({ agreedPenalty: 120000, actualLoss: 100000 })
eq('12 万 不算过高', p3.excessive, false)
const p4 = calcPenaltyAdjust({ agreedPenalty: 50000, actualLoss: 100000 })
eq('低于损失也算有效（可请求增加）', p4.valid, true)
eq('损失为 0 无效', calcPenaltyAdjust({ agreedPenalty: 100000, actualLoss: 0 }).valid, false)

console.log('\n===== 18. 约定利率单利 =====')
// 10 万，12%，365 天基数，2024-01-01 → 2025-01-01（366 天，闰年）
const i1 = calcSimpleInterest({
  principal: 100000,
  annualRatePercent: 12,
  startDate: '2024-01-01',
  endDate: '2025-01-01',
  yearBasis: 365,
})
eq('闰年区间 366 天', i1.days, 366)
near('利息', i1.interest, 100000 * 0.12 / 365 * 366)
near('本息合计', i1.total, 100000 + 100000 * 0.12 / 365 * 366)

// 360 基数
const i2 = calcSimpleInterest({
  principal: 100000,
  annualRatePercent: 12,
  startDate: '2024-01-01',
  endDate: '2025-01-01',
  yearBasis: 360,
})
near('360 基数利息更高', i2.interest, 100000 * 0.12 / 360 * 366)

eq('截止日不晚于起算日无效',
  calcSimpleInterest({ principal: 1000, annualRatePercent: 1, startDate: '2024-01-01', endDate: '2024-01-01', yearBasis: 365 }).valid,
  false)

console.log(`\n${'='.repeat(50)}`)
console.log(`PASS ${pass} / FAIL ${fail}`)
if (fail > 0) process.exitCode = 1
