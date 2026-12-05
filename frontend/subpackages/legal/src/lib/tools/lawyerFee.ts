/**
 * 律师服务收费：风险代理上限校验 + 分段参考报价。
 *
 * ## 风险代理上限（硬性规定）
 *
 * 依据《关于进一步规范律师服务收费的意见》（司发通〔2021〕87 号）：
 * 各标的额分段的风险代理收费比例上限——
 *   不超过 100 万元的部分 ≤ 18%
 *   100 万 – 500 万元的部分 ≤ 15%
 *   500 万 – 1,000 万元的部分 ≤ 12%
 *   1,000 万 – 5,000 万元的部分 ≤ 9%
 *   超过 5,000 万元的部分 ≤ 6%
 * 且**刑事诉讼、行政诉讼、国家赔偿、群体性诉讼，以及婚姻继承、
 * 请求社保待遇/低保/赡养费/抚养费/扶养费/抚恤金/救济金/工伤赔偿/劳动报酬**的案件，
 * 一律**禁止**风险代理。
 *
 * ## 分段参考报价（非强制）
 *
 * 各省指导价不同，这里只给一套常见的民商事分段参考比例，
 * 明确标为「参考」而不是「标准」，且允许整体乘以系数。
 * 不提供任何「法定律师费」结论——律师费是市场定价，没有全国统一标准。
 */

export interface RiskCapTier {
  label: string
  sliceAmount: number
  maxSliceFee: number
}

export interface RiskCapResult {
  maxAllowedFee: number
  breakdown: RiskCapTier[]
}

/** 风险代理分段比例上限，逐段累进。 */
export function calcRiskAgencyCap(amount: number): RiskCapResult {
  const tiers = [
    { max: 1_000_000, rate: 0.18, label: '不超过 100 万元部分（上限 18%）' },
    { max: 5_000_000, rate: 0.15, label: '100 万 – 500 万元部分（上限 15%）' },
    { max: 10_000_000, rate: 0.12, label: '500 万 – 1,000 万元部分（上限 12%）' },
    { max: 50_000_000, rate: 0.09, label: '1,000 万 – 5,000 万元部分（上限 9%）' },
    { max: Infinity, rate: 0.06, label: '超过 5,000 万元部分（上限 6%）' },
  ]

  let prev = 0
  let total = 0
  const breakdown: RiskCapTier[] = []
  for (const tier of tiers) {
    if (amount <= prev) break
    const upper = Math.min(amount, tier.max)
    const slice = upper - prev
    const fee = slice * tier.rate
    total += fee
    breakdown.push({ label: tier.label, sliceAmount: slice, maxSliceFee: fee })
    prev = tier.max
  }
  return { maxAllowedFee: total, breakdown }
}

/** 禁止风险代理的案件类型。 */
export const RISK_AGENCY_FORBIDDEN: Record<string, string> = {
  criminal: '刑事案件禁止风险代理（司发通〔2021〕87 号）',
  administrative: '行政案件禁止风险代理（司发通〔2021〕87 号）',
  state_compensation: '国家赔偿案件禁止风险代理（司发通〔2021〕87 号）',
  group: '群体性诉讼案件禁止风险代理（司发通〔2021〕87 号）',
  marriage: '婚姻、继承案件禁止风险代理',
  social_wage: '请求社保待遇、低保、赡养费、抚养费、扶养费、抚恤金、救济金、工伤赔偿、劳动报酬的案件禁止风险代理',
}

export interface ReferenceTier {
  label: string
  sliceAmount: number
  fee: number
}

export interface ReferenceFeeResult {
  total: number
  breakdown: ReferenceTier[]
}

/**
 * 分段参考报价（民商事 / 非风险代理）。
 *
 * 首段 10 万元以下按 8% 但不低于 6,000 元起步（不少地区指导价的常见形态），
 * 之后逐段递减。`multiplier` 用于按地区/难度整体上下浮动。
 */
export function calcReferenceFee(amount: number, multiplier = 1): ReferenceFeeResult {
  const tiers = [
    { max: 100_000, rate: 0.08, minFlat: 6000, label: '10 万元以下部分（参考 8%，起步 6,000 元）' },
    { max: 500_000, rate: 0.06, label: '10 万 – 50 万元部分（参考 6%）' },
    { max: 1_000_000, rate: 0.05, label: '50 万 – 100 万元部分（参考 5%）' },
    { max: 5_000_000, rate: 0.04, label: '100 万 – 500 万元部分（参考 4%）' },
    { max: 10_000_000, rate: 0.03, label: '500 万 – 1,000 万元部分（参考 3%）' },
    { max: Infinity, rate: 0.02, label: '1,000 万元以上部分（参考 2%）' },
  ]

  const factor = multiplier > 0 ? multiplier : 1
  let prev = 0
  let total = 0
  const breakdown: ReferenceTier[] = []

  if (!(amount > 0)) {
    const fee = 6000 * factor
    return { total: fee, breakdown: [{ label: '标的额为零，按起步价', sliceAmount: 0, fee }] }
  }

  for (const tier of tiers) {
    if (amount <= prev) break
    const upper = Math.min(amount, tier.max)
    const slice = upper - prev
    const fee = prev === 0 ? Math.max(tier.minFlat ?? 0, slice * tier.rate) : slice * tier.rate
    total += fee
    breakdown.push({ label: tier.label, sliceAmount: slice, fee: fee * factor })
    prev = tier.max
  }
  return { total: total * factor, breakdown }
}
