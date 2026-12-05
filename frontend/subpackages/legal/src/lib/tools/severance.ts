/**
 * 解除/终止劳动合同的经济补偿（N）、代通知金（+1）、违法解除赔偿金（2N）。
 *
 * 依据《中华人民共和国劳动合同法》：
 *   - 第 47 条：按劳动者在本单位工作的年限，每满一年支付一个月工资。
 *     六个月以上不满一年的，按一年计算；不满六个月的，支付半个月工资。
 *     劳动者月工资高于本地区上年度职工月平均工资三倍的，按三倍数额支付，
 *     且支付年限**最高不超过十二年**。
 *   - 第 40 条：无过失性辞退未提前 30 日书面通知的，额外支付一个月工资（代通知金）。
 *   - 第 48 条 / 第 87 条：违法解除或终止的，按第 47 条经济补偿标准的**二倍**支付赔偿金。
 *   - 《劳动合同法实施条例》第 20 条：代通知金按该劳动者**上一个月的工资标准**确定，
 *     不是离职前 12 个月平均工资，也不受三倍封顶与 12 年年限限制。
 *
 * 三个易错点，本文件都显式处理：
 *   1. 月数折算用「日历月对齐」，不按天数 / 30 折算。2025-01-31 → 2025-02-01
 *      只干了 1 天，不足 1 个月也不满 6 个月 → 0.5 个月，不能算成 0。
 *   2. 三倍封顶只封「月工资基数」，不封月数；12 年封顶只在高薪情形下适用。
 *   3. 2N 是三倍封顶后标准的 2 倍，不是「2 × 实际工龄月数 × 实际工资」。
 */

export type SeveranceKind = 'n' | 'n_plus_1' | 'double_n'

export interface SeveranceInput {
  /** 入职日期 YYYY-MM-DD */
  startDate: string
  /** 解除 / 终止日期 YYYY-MM-DD */
  endDate: string
  /** 离职前 12 个月月平均工资（元） */
  monthlyAvgWage: number
  /** 解除情形 */
  kind: SeveranceKind
  /** 上年度本地职工月平均工资（元）。填 0 或留空 = 不判三倍封顶 */
  localAvgWage?: number
  /** 代通知金基数（上一个月的工资标准）。留空则用 monthlyAvgWage */
  lastMonthWage?: number
}

export interface SeveranceResult {
  valid: boolean
  warning: string
  /** 折算后的补偿月数（含 0.5 与 12 年封顶） */
  nMonths: number
  /** 未封顶的原始月数 */
  rawNMonths: number
  /** 实际使用的月工资基数 */
  wageBase: number
  /** 是否触发三倍社平封顶 */
  cappedByTripleAvg: boolean
  /** 是否触发 12 年年限封顶 */
  cappedByTwelveYears: boolean
  /** 经济补偿 N */
  nAmount: number
  /** 代通知金（仅 n_plus_1 有值） */
  noticePay: number
  /** 最终应付 */
  total: number
  /** 计算过程，逐行给界面展示 */
  steps: string[]
}

const ymd = /^\d{4}-\d{2}-\d{2}$/
const round2 = (v: number): number => Math.round((v + Number.EPSILON) * 100) / 100

/** 严格校验日期，拒绝 2024-02-31 这类不存在的日期。 */
function isValidYmd(value: string): boolean {
  if (!ymd.test(value)) return false
  const [y, m, d] = value.split('-').map(Number)
  if (m < 1 || m > 12 || d < 1 || d > 31) return false
  const dt = new Date(Date.UTC(y, m - 1, d))
  return dt.getUTCFullYear() === y && dt.getUTCMonth() === m - 1 && dt.getUTCDate() === d
}

/** 日期 + n 个月，日超界时回落到当月最后一天（1-31 + 1 月 = 2-28/29）。 */
function addMonths(ymdStr: string, n: number): string {
  const [y, m, d] = ymdStr.split('-').map(Number)
  const total = y * 12 + (m - 1) + n
  const ny = Math.floor(total / 12)
  const nm = (total % 12) + 1
  const lastDay = new Date(Date.UTC(ny, nm, 0)).getUTCDate()
  const nd = Math.min(d, lastDay)
  return `${ny}-${String(nm).padStart(2, '0')}-${String(nd).padStart(2, '0')}`
}

function daysBetween(from: string, to: string): number {
  const [y1, m1, d1] = from.split('-').map(Number)
  const [y2, m2, d2] = to.split('-').map(Number)
  return Math.round((Date.UTC(y2, m2 - 1, d2) - Date.UTC(y1, m1 - 1, d1)) / 86400000)
}

/**
 * 工龄 → 补偿月数（未封顶）。
 *
 * 满 1 年 → 1；余 6 个月以上 → 再算 1 年；余不满 6 个月 → 0.5。
 * 注意「余 0 个月 0 天」是整年，不能再加 0.5。
 */
export function severanceMonths(startDate: string, endDate: string): {
  months: number
  fullYears: number
  remMonths: number
  remDays: number
  valid: boolean
  warning: string
} {
  if (!isValidYmd(startDate) || !isValidYmd(endDate)) {
    return { months: 0, fullYears: 0, remMonths: 0, remDays: 0, valid: false, warning: '请填写有效的入职日期与解除日期' }
  }
  if (endDate < startDate) {
    return {
      months: 0,
      fullYears: 0,
      remMonths: 0,
      remDays: 0,
      valid: false,
      warning: `解除日期（${endDate}）早于入职日期（${startDate}），请核对`,
    }
  }

  // 先数满整年
  let fullYears = 0
  while (fullYears < 60) {
    const next = addMonths(startDate, (fullYears + 1) * 12)
    if (next > endDate) break
    fullYears += 1
  }
  // 再数余年内的整月
  let remMonths = 0
  while (remMonths < 11) {
    const next = addMonths(startDate, fullYears * 12 + remMonths + 1)
    if (next > endDate) break
    remMonths += 1
  }
  const anchor = fullYears === 0 && remMonths === 0 ? startDate : addMonths(startDate, fullYears * 12 + remMonths)
  const remDays = Math.max(0, daysBetween(anchor, endDate))

  let months: number
  if (fullYears === 0 && remMonths === 0) {
    // 不足 1 个月（含跨月 1 天）—— 只要不是同一天，就按不满 6 个月给 0.5
    months = remDays > 0 ? 0.5 : 0
  } else if (remMonths === 0 && remDays === 0) {
    months = fullYears
  } else if (remMonths >= 6) {
    months = fullYears + 1
  } else {
    months = fullYears + 0.5
  }
  return { months, fullYears, remMonths, remDays, valid: true, warning: '' }
}

export function calcSeverance(input: SeveranceInput): SeveranceResult {
  const { startDate, endDate, monthlyAvgWage, kind, localAvgWage = 0, lastMonthWage } = input

  const tenure = severanceMonths(startDate, endDate)
  const steps: string[] = []

  if (!tenure.valid) {
    return {
      valid: false,
      warning: tenure.warning,
      nMonths: 0,
      rawNMonths: 0,
      wageBase: 0,
      cappedByTripleAvg: false,
      cappedByTwelveYears: false,
      nAmount: 0,
      noticePay: 0,
      total: 0,
      steps: [],
    }
  }

  const tenureText =
    `${tenure.fullYears} 年 ${tenure.remMonths} 个月 ${tenure.remDays} 天 → ` +
    `经济补偿月数 ${tenure.months} 个月`
  steps.push(`工作年限：${tenureText}（劳动合同法第 47 条）`)

  const wage = Math.max(0, monthlyAvgWage)
  const tripleCap = localAvgWage > 0 ? localAvgWage * 3 : 0
  const cappedByTripleAvg = tripleCap > 0 && wage > tripleCap
  const wageBase = cappedByTripleAvg ? tripleCap : wage

  if (cappedByTripleAvg) {
    steps.push(
      `月工资 ${wage.toFixed(2)} 元 ＞ 三倍社平 ${tripleCap.toFixed(2)} 元，` +
        `基数按 ${tripleCap.toFixed(2)} 元封顶（第 47 条第 2 款）`,
    )
  } else {
    steps.push(`月工资基数：${wageBase.toFixed(2)} 元${tripleCap > 0 ? '（未超过三倍社平）' : '（未设社平封顶）'}`)
  }

  // 12 年封顶：仅在高薪（触发三倍封顶）情形下适用
  const cappedByTwelveYears = cappedByTripleAvg && tenure.months > 12
  const nMonths = cappedByTwelveYears ? 12 : tenure.months
  if (cappedByTwelveYears) {
    steps.push(`高薪情形支付年限最高 12 年：${tenure.months} 个月 → 实计 12 个月（第 47 条第 2 款）`)
  }

  const nAmount = round2(wageBase * nMonths)
  steps.push(`经济补偿 N = ${wageBase.toFixed(2)} × ${nMonths} = ${nAmount.toFixed(2)} 元`)

  let noticePay = 0
  if (kind === 'n_plus_1') {
    const base = lastMonthWage && lastMonthWage > 0 ? lastMonthWage : wage
    noticePay = round2(base)
    steps.push(
      `代通知金 +1 = 上一个月工资标准 ${base.toFixed(2)} 元（实施条例第 20 条；` +
        `不受三倍封顶与 12 年限制）`,
    )
  }

  let total = nAmount
  if (kind === 'n_plus_1') {
    total = round2(nAmount + noticePay)
    steps.push(`合计 N+1 = ${nAmount.toFixed(2)} + ${noticePay.toFixed(2)} = ${total.toFixed(2)} 元`)
  } else if (kind === 'double_n') {
    total = round2(nAmount * 2)
    steps.push(`违法解除赔偿金 2N = ${nAmount.toFixed(2)} × 2 = ${total.toFixed(2)} 元（第 87 条）`)
  }

  if (wage <= 0) {
    steps.push('提示：月工资为 0，结果无意义，请填写离职前 12 个月平均工资')
  }
  steps.push('提示：未休年假工资、加班费、双倍工资差额不在本计算范围，需另计')

  return {
    valid: true,
    warning: '',
    nMonths,
    rawNMonths: tenure.months,
    wageBase,
    cappedByTripleAvg,
    cappedByTwelveYears,
    nAmount,
    noticePay,
    total,
    steps,
  }
}
