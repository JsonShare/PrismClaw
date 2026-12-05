/**
 * 违约责任测算：定金罚则 + 违约金调整 + 约定利率单利。
 *
 * ## 定金罚则（民法典第 586、587 条）
 *
 *   第 586 条：定金合同自实际交付定金时成立；定金数额由当事人约定，
 *             但不得超过主合同标的额的 20%，超过部分不产生定金的效力。
 *   第 587 条：债务人履行债务的，定金应当抵作价款或者收回；
 *             给付定金的一方不履行债务致不能实现合同目的的，
 *             无权请求返还定金；收受定金的一方不履行的，应当双倍返还定金。
 *   第 588 条：定金与违约金择一适用，不能并用。
 *
 * ## 违约金调整（民法典第 585 条 + 合同编通则解释第 65 条）
 *
 *   第 585 条：约定违约金过分高于造成的损失的，可请求适当减少；
 *             低于损失的，可请求增加。
 *   《合同编通则解释》第 65 条：约定违约金超过造成损失的 30%，
 *   一般可认定为「过分高于造成的损失」。注意是**超过损失的 30%**，
 *   即临界线 = 损失 × 1.3，不是「损失 + 30% 固定值」。
 *
 * ## 约定利率单利（民法典第 670、676 条）
 *
 * 只算当事人明确约定固定年利率的情形，不涉及 LPR 报价。
 * 民间借贷利率上限由司法解释另行规定，本工具不做上限校验，
 * 只如实计算约定利率下的本息。
 */

const round2 = (v: number): number => Math.round((v + Number.EPSILON) * 100) / 100
const ymd = /^\d{4}-\d{2}-\d{2}$/

/* ── 定金罚则 ── */

export interface DepositInput {
  /** 主合同标的额 */
  contractAmount: number
  /** 约定定金数额 */
  depositAmount: number
  /** 违约方：给付定金方 / 收受定金方 */
  breachedBy: 'payer' | 'receiver'
  /** 是否已实际交付定金（第 586 条：未交付则不成立） */
  delivered: boolean
}

export interface DepositResult {
  valid: boolean
  warning: string
  /** 受法律保护的定金数额（≤ 20% 部分） */
  effectiveDeposit: number
  /** 超出 20% 的部分，不产生定金效力，按预付款处理 */
  excessAmount: number
  /** 适用定金罚则后应返还 / 不返还的金额 */
  penaltyAmount: number
  steps: string[]
}

export function calcDeposit(input: DepositInput): DepositResult {
  const { contractAmount, depositAmount, breachedBy, delivered } = input
  if (!(contractAmount > 0) || !(depositAmount > 0)) {
    return {
      valid: false,
      warning: '请填写主合同标的额与定金数额',
      effectiveDeposit: 0,
      excessAmount: 0,
      penaltyAmount: 0,
      steps: [],
    }
  }
  if (!delivered) {
    return {
      valid: false,
      warning: '定金合同自实际交付定金时成立（民法典第 586 条），未交付则不适用定金罚则',
      effectiveDeposit: 0,
      excessAmount: 0,
      penaltyAmount: 0,
      steps: [],
    }
  }

  const cap = round2(contractAmount * 0.2)
  const effectiveDeposit = Math.min(depositAmount, cap)
  const excessAmount = round2(Math.max(0, depositAmount - cap))

  const steps = [
    `定金上限 = 主合同标的额 ${contractAmount.toLocaleString('zh-CN')} × 20% = ${cap.toFixed(2)} 元（第 586 条）`,
    `实际交付 ${depositAmount.toLocaleString('zh-CN')} 元，其中 ${effectiveDeposit.toFixed(2)} 元产生定金效力`,
  ]
  if (excessAmount > 0) {
    steps.push(`超出部分 ${excessAmount.toFixed(2)} 元不产生定金效力，按预付款处理（应予返还或抵作价款）`)
  }

  let penaltyAmount: number
  if (breachedBy === 'payer') {
    // 给付方违约：无权请求返还已交付的有效定金
    penaltyAmount = round2(effectiveDeposit + excessAmount)
    steps.push(
      `给付定金方违约：无权请求返还定金 ${effectiveDeposit.toFixed(2)} 元（第 587 条）` +
        (excessAmount > 0 ? `，超出部分 ${excessAmount.toFixed(2)} 元性质为预付款，应返还` : ''),
    )
    steps.push(`守约方可留存的金额 = ${effectiveDeposit.toFixed(2)} 元`)
  } else {
    // 收受方违约：双倍返还有效定金
    penaltyAmount = round2(effectiveDeposit * 2 + excessAmount)
    steps.push(`收受定金方违约：应双倍返还 ${effectiveDeposit.toFixed(2)} × 2 = ${(effectiveDeposit * 2).toFixed(2)} 元（第 587 条）`)
    if (excessAmount > 0) {
      steps.push(`另需返还超出部分 ${excessAmount.toFixed(2)} 元（非定金性质）`)
    }
    steps.push(`合计应返还 = ${penaltyAmount.toFixed(2)} 元`)
  }
  steps.push('定金与违约金择一适用，不能并用（第 588 条）')

  return { valid: true, warning: '', effectiveDeposit, excessAmount, penaltyAmount, steps }
}

/* ── 违约金调整 ── */

export interface PenaltyInput {
  /** 合同约定的违约金 */
  agreedPenalty: number
  /** 实际损失 */
  actualLoss: number
}

export interface PenaltyResult {
  valid: boolean
  warning: string
  /** 认定「过分高于」的临界线 = 损失 × 1.3 */
  threshold: number
  /** 是否超过临界线 */
  excessive: boolean
  /** 建议的调整区间 */
  suggestLower: number
  suggestUpper: number
  steps: string[]
}

export function calcPenaltyAdjust(input: PenaltyInput): PenaltyResult {
  const { agreedPenalty, actualLoss } = input
  if (!(actualLoss > 0)) {
    return {
      valid: false,
      warning: '请填写实际损失金额（无损失则违约金调整缺乏比较基准）',
      threshold: 0,
      excessive: false,
      suggestLower: 0,
      suggestUpper: 0,
      steps: [],
    }
  }
  if (!(agreedPenalty > 0)) {
    return {
      valid: false,
      warning: '请填写约定的违约金金额；低于损失时当事人可请求增加（第 585 条）',
      threshold: 0,
      excessive: false,
      suggestLower: 0,
      suggestUpper: 0,
      steps: [],
    }
  }

  const threshold = round2(actualLoss * 1.3)
  const excessive = agreedPenalty > threshold
  // 实务中减少后的常见落点：损失本身 至 损失×1.3
  const suggestLower = round2(actualLoss)
  const suggestUpper = threshold

  const steps = [
    `实际损失：${actualLoss.toLocaleString('zh-CN')} 元`,
    `「过分高于」临界线 = 损失 × 1.3 = ${threshold.toFixed(2)} 元（合同编通则解释第 65 条）`,
  ]
  if (excessive) {
    steps.push(
      `约定违约金 ${agreedPenalty.toLocaleString('zh-CN')} 元 ＞ 临界线，可请求适当减少（第 585 条）`,
      `实务调整落点常见于 ${suggestLower.toFixed(2)} – ${suggestUpper.toFixed(2)} 元之间，由法院裁量`,
    )
  } else if (agreedPenalty < actualLoss) {
    steps.push(
      `约定违约金 ${agreedPenalty.toLocaleString('zh-CN')} 元 ＜ 实际损失，守约方可请求增加至损失额（第 585 条）`,
    )
  } else {
    steps.push(`约定违约金未超过临界线（${threshold.toFixed(2)} 元），一般不认定为过分高于损失`)
  }

  return { valid: true, warning: '', threshold, excessive, suggestLower, suggestUpper, steps }
}

/* ── 约定利率单利 ── */

export interface SimpleInterestInput {
  principal: number
  /** 年利率（%），如 12 表示 12% */
  annualRatePercent: number
  startDate: string
  endDate: string
  /** 年基数 */
  yearBasis: 360 | 365
}

export interface SimpleInterestResult {
  valid: boolean
  warning: string
  days: number
  interest: number
  total: number
  steps: string[]
}

export function calcSimpleInterest(input: SimpleInterestInput): SimpleInterestResult {
  const { principal, annualRatePercent, startDate, endDate, yearBasis } = input
  const empty: SimpleInterestResult = { valid: false, warning: '', days: 0, interest: 0, total: 0, steps: [] }

  if (!ymd.test(startDate) || !ymd.test(endDate)) {
    return { ...empty, warning: '请填写有效的起算日与截止日' }
  }
  if (!(principal > 0)) return { ...empty, warning: '请填写本金' }
  if (!(annualRatePercent >= 0)) return { ...empty, warning: '请填写非负的年利率' }
  if (endDate <= startDate) return { ...empty, warning: '截止日必须晚于起算日' }

  const [y1, m1, d1] = startDate.split('-').map(Number)
  const [y2, m2, d2] = endDate.split('-').map(Number)
  const days = Math.round((Date.UTC(y2, m2 - 1, d2) - Date.UTC(y1, m1 - 1, d1)) / 86400000)

  const interest = round2(principal * (annualRatePercent / 100) / yearBasis * days)
  return {
    valid: true,
    warning: '',
    days,
    interest,
    total: round2(principal + interest),
    steps: [
      `计息天数：${startDate} → ${endDate}，共 ${days} 天（年基数 ${yearBasis} 天）`,
      `单利 = ${principal.toLocaleString('zh-CN')} × ${annualRatePercent}% ÷ ${yearBasis} × ${days} = ${interest.toFixed(2)} 元`,
      `本息合计 = ${(principal + interest).toFixed(2)} 元`,
      '本工具只按约定的固定年利率计算，不校验民间借贷利率上限',
    ],
  }
}
