/**
 * 清偿抵充（债之冲抵）—— 多笔还款如何冲抵本息。
 *
 * 依据《中华人民共和国民法典》第 561 条：
 *   债务人在履行主债务外还应当支付利息和实现债权的有关费用，
 *   其给付不足以清偿全部债务的，除当事人另有约定外，
 *   应当按照下列顺序履行：
 *     （一）实现债权的有关费用；
 *     （二）利息；
 *     （三）主债务。
 *
 * 即「先费用、再利息、后本金」。这是硬性法定顺序，界面上不能给用户
 * 提供「先冲本金」的选项——那样算出来的不是法定结果。
 *
 * 复利不在此计算：民间借贷是否计复利需另行约定且受限，本工具只做单利。
 */

export interface Repayment {
  /** 还款日期 YYYY-MM-DD */
  date: string
  /** 本次还款金额（元） */
  amount: number
  /** 本次随还款一并主张的费用（元），可选 */
  expenseAdded?: number
}

export interface OffsetRow {
  index: number
  fromDate: string
  payDate: string
  days: number
  /** 本期期初本金 */
  principalBefore: number
  /** 本期产生的利息 */
  periodInterest: number
  /** 本期可用于冲抵的利息合计（上期未付 + 本期新增） */
  interestAvailable: number
  /** 本期可用于冲抵的费用合计 */
  expenseAvailable: number
  paymentAmount: number
  paidToExpense: number
  paidToInterest: number
  paidToPrincipal: number
  principalAfter: number
  unpaidInterestAfter: number
  unpaidExpenseAfter: number
}

export interface OffsetResult {
  rows: OffsetRow[]
  finalPrincipal: number
  finalUnpaidInterest: number
  finalUnpaidExpense: number
  totalRemaining: number
  totalPaid: number
  warning: string
}

export interface OffsetInput {
  /** 初始本金 */
  principal: number
  /** 初始已欠费用（如已发生的诉讼费、公证费），可选 */
  initialExpense?: number
  /** 计息起始日 */
  startDate: string
  /** 年利率（百分比，如 3.65 表示 3.65%） */
  annualRatePercent: number
  /** 年基数，默认 365 */
  yearBasis?: 360 | 365
  repayments: Repayment[]
  /** 截止核算日，可选。只累计利息不冲抵。 */
  settleDate?: string
}

const round2 = (v: number): number => Math.round((v + Number.EPSILON) * 100) / 100
const ymd = /^\d{4}-\d{2}-\d{2}$/

function daysBetween(from: string, to: string): number {
  const [y1, m1, d1] = from.split('-').map(Number)
  const [y2, m2, d2] = to.split('-').map(Number)
  const diff = Date.UTC(y2, m2 - 1, d2) - Date.UTC(y1, m1 - 1, d1)
  return Math.max(0, Math.round(diff / 86400000))
}

export function calcOffset(input: OffsetInput): OffsetResult {
  const {
    principal: rawPrincipal,
    initialExpense = 0,
    startDate,
    annualRatePercent,
    yearBasis = 365,
    repayments,
    settleDate,
  } = input

  if (!ymd.test(startDate) || !Number.isFinite(rawPrincipal) || rawPrincipal < 0) {
    return {
      rows: [],
      finalPrincipal: 0,
      finalUnpaidInterest: 0,
      finalUnpaidExpense: 0,
      totalRemaining: 0,
      totalPaid: 0,
      warning: '请填写有效的计息起始日与本金',
    }
  }

  const rate = Number.isFinite(annualRatePercent) ? Math.max(0, annualRatePercent) : 0
  const dailyRate = rate / 100 / yearBasis

  let principal = round2(Math.max(0, rawPrincipal))
  let unpaidInterest = 0
  let unpaidExpense = round2(Math.max(0, initialExpense))
  let cursor = startDate
  let totalPaid = 0

  const sorted = repayments
    .filter((r) => ymd.test(r.date) && r.amount > 0)
    .sort((a, b) => a.date.localeCompare(b.date))

  const rows: OffsetRow[] = []
  sorted.forEach((rep, idx) => {
    const days = daysBetween(cursor, rep.date)
    const periodInterest = round2(principal * dailyRate * days)
    const interestAvailable = round2(unpaidInterest + periodInterest)
    const expenseAvailable = round2(unpaidExpense + (rep.expenseAdded || 0))

    let remaining = round2(rep.amount)
    totalPaid = round2(totalPaid + remaining)

    // 第 561 条法定顺序：费用 → 利息 → 本金
    const paidToExpense = round2(Math.min(remaining, expenseAvailable))
    remaining = round2(remaining - paidToExpense)
    unpaidExpense = round2(expenseAvailable - paidToExpense)

    const paidToInterest = round2(Math.min(remaining, interestAvailable))
    remaining = round2(remaining - paidToInterest)
    unpaidInterest = round2(interestAvailable - paidToInterest)

    const paidToPrincipal = round2(Math.min(remaining, principal))
    const principalBefore = principal
    principal = round2(principal - paidToPrincipal)

    if (rep.date > cursor) cursor = rep.date

    rows.push({
      index: idx + 1,
      fromDate: idx === 0 ? startDate : sorted[idx - 1].date,
      payDate: rep.date,
      days,
      principalBefore,
      periodInterest,
      interestAvailable,
      expenseAvailable,
      paymentAmount: round2(rep.amount),
      paidToExpense,
      paidToInterest,
      paidToPrincipal,
      principalAfter: principal,
      unpaidInterestAfter: unpaidInterest,
      unpaidExpenseAfter: unpaidExpense,
    })
  })

  // 截止日只累计利息，不再冲抵
  if (settleDate && ymd.test(settleDate) && settleDate > cursor && principal > 0) {
    const tailDays = daysBetween(cursor, settleDate)
    unpaidInterest = round2(unpaidInterest + principal * dailyRate * tailDays)
  }

  const warning =
    rate === 0
      ? '年利率为 0，本次仅按本金与费用冲抵，未计利息'
      : '未计复利；如另有约定复利，需另行核算'

  return {
    rows,
    finalPrincipal: principal,
    finalUnpaidInterest: unpaidInterest,
    finalUnpaidExpense: unpaidExpense,
    totalRemaining: round2(principal + unpaidInterest + unpaidExpense),
    totalPaid,
    warning,
  }
}
