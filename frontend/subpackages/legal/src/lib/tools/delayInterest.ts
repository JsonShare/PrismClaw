/**
 * 迟延履行期间的债务利息（加倍部分）。
 *
 * 依据《最高人民法院关于执行程序中计算迟延履行期间的债务利息
 * 适用法律若干问题的解释》（法释〔2014〕8 号）：
 *   第 1 条：加倍部分债务利息＝债务人尚未清偿的生效法律文书确定的
 *           除一般债务利息之外的金钱债务 × 日万分之一点七五 × 迟延履行期间。
 *   第 2 条：自生效法律文书确定的履行期间届满之日起计算；
 *           分期履行的，自每次履行期间届满之日起计算。
 *   第 3 条：计算至被执行人履行完毕之日；分次履行的，相应部分
 *           计算至每次履行完毕之日。
 *
 * ## 为什么这个工具不会过期
 *
 * 日万分之一点七五（0.000175）是司法解释写死的固定费率，
 * 不随 LPR 调整。这也是它能放进「离线工具」而 LPR 利息不能的原因。
 *
 * ## 三个必须说清的边界
 *
 * 1. **基数不含一般债务利息**。加倍部分的基数是「本金 / 债务本身」，
 *    不含按文书另行计算的一般利息，因此不产生复利。
 * 2. **一般债务利息另算**。按生效文书确定的方法计算；文书未确定给付利息的，
 *    不计算一般债务利息（同解释第 1 条第 2 款）。
 * 3. **履行期间届满日由用户确定**。判断「届满日」涉及送达、生效、期间顺延
 *    （民诉法第 85 条末日照遇休假日顺延），这些依赖具体程序节点，
 *    本工具不猜，要求直接输入届满日与实际履行日。
 */

export interface DelayInterestInput {
  /** 未清偿的金钱债务本金（元），不含一般债务利息 */
  principal: number
  /** 履行期间届满日 YYYY-MM-DD（迟延起算日的前一日） */
  dueDate: string
  /** 实际履行日 / 计算截止日 YYYY-MM-DD */
  payDate: string
}

export interface DelayInterestResult {
  valid: boolean
  warning: string
  /** 迟延天数 */
  days: number
  /** 日费率，固定 0.000175 */
  dailyRate: number
  /** 加倍部分债务利息 */
  amount: number
  steps: string[]
}

/** 法释〔2014〕8 号第 1 条：日万分之一点七五 */
export const DELAY_DAILY_RATE = 0.000175

const ymd = /^\d{4}-\d{2}-\d{2}$/
const round2 = (v: number): number => Math.round((v + Number.EPSILON) * 100) / 100

function daysBetween(from: string, to: string): number {
  const [y1, m1, d1] = from.split('-').map(Number)
  const [y2, m2, d2] = to.split('-').map(Number)
  return Math.round((Date.UTC(y2, m2 - 1, d2) - Date.UTC(y1, m1 - 1, d1)) / 86400000)
}

export function calcDelayInterest(input: DelayInterestInput): DelayInterestResult {
  const { principal, dueDate, payDate } = input
  const empty: DelayInterestResult = {
    valid: false,
    warning: '',
    days: 0,
    dailyRate: DELAY_DAILY_RATE,
    amount: 0,
    steps: [],
  }

  if (!ymd.test(dueDate) || !ymd.test(payDate)) {
    return { ...empty, warning: '请填写有效的履行期限届满日与实际履行日' }
  }
  if (!Number.isFinite(principal) || principal <= 0) {
    return { ...empty, warning: '请填写未清偿的金钱债务本金' }
  }
  if (payDate <= dueDate) {
    return { ...empty, warning: `实际履行日（${payDate}）不晚于届满日（${dueDate}），不存在迟延期间` }
  }

  const days = daysBetween(dueDate, payDate)
  const amount = round2(principal * DELAY_DAILY_RATE * days)

  return {
    valid: true,
    warning: '',
    days,
    dailyRate: DELAY_DAILY_RATE,
    amount,
    steps: [
      `迟延期间：${dueDate} 届满 → ${payDate} 履行，共 ${days} 天`,
      `日费率：日万分之一点七五 = ${DELAY_DAILY_RATE}（法释〔2014〕8 号第 1 条，固定值）`,
      `加倍部分债务利息 = ${principal.toLocaleString('zh-CN')} × ${DELAY_DAILY_RATE} × ${days} = ${amount.toFixed(2)} 元`,
      '基数不含一般债务利息；一般债务利息按生效文书确定的方法另算',
    ],
  }
}
