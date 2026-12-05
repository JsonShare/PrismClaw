/**
 * 诉讼费用三件套：案件受理费、财产保全费、申请执行费。
 *
 * 依据国务院《诉讼费用交纳办法》（国务院令第 481 号，2007-04-01 施行）：
 *   - 第 13 条(一)：财产案件按诉讼请求金额分段累进
 *       1 万以下每件 50 元；1–10 万 2.5%；10–20 万 2%；20–50 万 1.5%；
 *       50–100 万 1%；100–200 万 0.9%；200–500 万 0.8%；500–1000 万 0.7%；
 *       1000–2000 万 0.6%；2000 万以上 0.5%
 *   - 第 14 条(二)：财产保全费 1000 元以下每件 30 元；
 *       1000 元–10 万 按 1%；超过 10 万 按 0.5%；**最高不超过 5000 元**
 *   - 第 14 条(一)：申请执行费 1 万以下 50 元；1–50 万 1.5%；
 *       50–500 万 1%；500–1000 万 0.5%；1000 万以上 0.1%
 *
 * 三档都是「分段累进 + 逐段列出」，所以返回 steps 供界面展示算式，
 * 不给用户一个无法复核的最终数。
 */

export interface FeeBreakdown {
  total: number
  steps: string[]
}

const yuan = (v: number): string => v.toFixed(2)

/** 财产案件受理费（元）。`amount` 单位：元。 */
export function calcPropertyFee(amount: number): FeeBreakdown {
  if (!(amount > 0)) return { total: 50, steps: ['不超过 1 万元：每件 50 元'] }

  const steps = ['0 – 1 万元部分：50.00 元']
  let total = 50
  let prev = 10000
  const tiers = [
    { max: 100000, rate: 0.025, label: '1 万 – 10 万元部分' },
    { max: 200000, rate: 0.02, label: '10 万 – 20 万元部分' },
    { max: 500000, rate: 0.015, label: '20 万 – 50 万元部分' },
    { max: 1000000, rate: 0.01, label: '50 万 – 100 万元部分' },
    { max: 2000000, rate: 0.009, label: '100 万 – 200 万元部分' },
    { max: 5000000, rate: 0.008, label: '200 万 – 500 万元部分' },
    { max: 10000000, rate: 0.007, label: '500 万 – 1,000 万元部分' },
    { max: 20000000, rate: 0.006, label: '1,000 万 – 2,000 万元部分' },
    { max: Infinity, rate: 0.005, label: '超过 2,000 万元部分' },
  ]
  for (const tier of tiers) {
    if (amount <= prev) break
    const part = Math.min(amount, tier.max) - prev
    const fee = part * tier.rate
    total += fee
    steps.push(`${tier.label}：${part.toLocaleString('zh-CN')} × ${(tier.rate * 100).toFixed(1)}% = ${yuan(fee)} 元`)
    prev = tier.max
  }
  return { total, steps }
}

/** 财产保全费（元），5000 元封顶。 */
export function calcPreservationFee(amount: number): FeeBreakdown {
  if (!(amount > 1000)) {
    return { total: 30, steps: ['财产数额不超过 1,000 元或不涉及财产数额：每件 30 元'] }
  }
  const steps = ['0 – 1,000 元部分：30.00 元']
  let total = 30

  const part1 = Math.min(amount, 100000) - 1000
  const fee1 = part1 * 0.01
  total += fee1
  steps.push(`1,000 元 – 10 万元部分：${part1.toLocaleString('zh-CN')} × 1% = ${yuan(fee1)} 元`)

  if (amount > 100000) {
    const part2 = amount - 100000
    const fee2 = part2 * 0.005
    total += fee2
    steps.push(`超过 10 万元部分：${part2.toLocaleString('zh-CN')} × 0.5% = ${yuan(fee2)} 元`)
  }
  if (total > 5000) {
    steps.push(`累计 ${yuan(total)} 元，依法第 14 条封顶 5,000 元`)
    total = 5000
  }
  return { total, steps }
}

/** 申请执行费（元）。 */
export function calcExecutionFee(amount: number): FeeBreakdown {
  if (!(amount > 0)) {
    return { total: 50, steps: ['没有执行金额或执行金额不超过 1 万元：每件 50 元'] }
  }
  const steps = ['0 – 1 万元部分：50.00 元']
  let total = 50
  const tiers = [
    { min: 10000, max: 500000, rate: 0.015, label: '1 万 – 50 万元部分' },
    { min: 500000, max: 5000000, rate: 0.01, label: '50 万 – 500 万元部分' },
    { min: 5000000, max: 10000000, rate: 0.005, label: '500 万 – 1,000 万元部分' },
    { min: 10000000, max: Infinity, rate: 0.001, label: '超过 1,000 万元部分' },
  ]
  for (const tier of tiers) {
    if (amount <= tier.min) break
    const part = Math.min(amount, tier.max) - tier.min
    const fee = part * tier.rate
    total += fee
    steps.push(`${tier.label}：${part.toLocaleString('zh-CN')} × ${(tier.rate * 100).toFixed(1)}% = ${yuan(fee)} 元`)
  }
  return { total, steps }
}

/**
 * 减半情形（第 15、16 条）：
 *   - 以调解方式结案或者当事人申请撤诉的，减半交纳案件受理费；
 *   - 适用简易程序审理的案件减半交纳案件受理费。
 * 注意：减半的是「案件受理费」，保全费与执行费不减半。
 */
export type HalfReason = 'mediation' | 'withdraw' | 'summary' | 'none'

export const HALF_REASONS: { key: HalfReason; label: string }[] = [
  { key: 'none', label: '不减半' },
  { key: 'mediation', label: '调解结案' },
  { key: 'withdraw', label: '撤诉' },
  { key: 'summary', label: '简易程序' },
]

/** 按减半情形折算受理费。 */
export function applyHalfFee(base: FeeBreakdown, reason: HalfReason): FeeBreakdown {
  if (reason === 'none') return base
  const label = HALF_REASONS.find((r) => r.key === reason)?.label ?? ''
  const half = Math.round((base.total / 2 + Number.EPSILON) * 100) / 100
  return {
    total: half,
    steps: [...base.steps, `${label}，案件受理费减半（第 15 / 16 条）：${yuan(base.total)} ÷ 2 = ${yuan(half)} 元`],
  }
}

/**
 * 二审受理费（第 17 条）：按不服一审判决部分的金额交纳，
 * 不是按全案标的额。`disputedAmount` = 上诉请求涉及的金额。
 */
export function calcAppealFee(disputedAmount: number): FeeBreakdown {
  const base = calcPropertyFee(disputedAmount)
  return {
    total: base.total,
    steps: [
      `上诉请求金额：${disputedAmount.toLocaleString('zh-CN')} 元（仅就不服部分交纳，第 17 条）`,
      ...base.steps,
    ],
  }
}

/**
 * 费用分担（第 29 条）：诉讼费用由败诉方负担，胜诉方自愿承担的除外；
 * 部分胜诉、部分败诉的，由法院根据案件具体情况决定各自负担数额。
 *
 * 这里按「胜诉比例」给一个机械分摊作为参考——实务中法院有裁量权，
 * 所以明确标注这只是按比例的估算，不代表判决结果。
 */
export interface FeeShareResult {
  plaintiffBears: number
  defendantBears: number
  steps: string[]
}

export function calcFeeShare(totalFee: number, winRatioPercent: number): FeeShareResult {
  const ratio = Math.min(100, Math.max(0, winRatioPercent))
  const defendantBears = Math.round((totalFee * (ratio / 100) + Number.EPSILON) * 100) / 100
  const plaintiffBears = Math.round((totalFee - defendantBears + Number.EPSILON) * 100) / 100
  return {
    plaintiffBears,
    defendantBears,
    steps: [
      `受理费合计 ${yuan(totalFee)} 元，原告胜诉比例 ${ratio}%`,
      `按比例估算：被告负担 ${yuan(defendantBears)} 元（${ratio}%），原告负担 ${yuan(plaintiffBears)} 元`,
      '第 29 条：部分胜诉部分败诉的，由法院根据具体情况决定各自负担数额，本结果仅为按比例的估算',
    ],
  }
}
