/**
 * 金额大写转换（财务/票据口径）。
 *
 * 依据《正确填写票据和结算凭证的基本规定》（中国人民银行 1997）：
 *   - 中文大写金额数字到「元」为止的，在「元」之后写「整」（或「正」）字；
 *     到「角」为止的，在「角」之后可以不写「整」字；有「分」的，「分」后不写「整」。
 *   - 阿拉伯数字中间有「0」时，中文大写要写「零」字；连续几个「0」只写一个「零」。
 *   - 万位或元位是「0」，或数字中间连续有几个「0」，万位、元位也是「0」，
 *     但千位、角位不是「0」时，中文大写可只写一个零字，也可不写「零」字。
 *
 * 另外提供「读数」形态（非财务）：1234.56 → 一千二百三十四点五六。
 */

const DIGITS_UPPER = ['零', '壹', '贰', '叁', '肆', '伍', '陆', '柒', '捌', '玖']
const DIGITS_LOWER = ['零', '一', '二', '三', '四', '五', '六', '七', '八', '九']

/** 节内单位：个、拾、佰、仟 */
const SECTION_UNITS_UPPER = ['', '拾', '佰', '仟']
const SECTION_UNITS_LOWER = ['', '十', '百', '千']
/** 节单位：个、万、亿、兆 */
const BIG_UNITS = ['', '万', '亿', '兆']

/** 一组 4 位数字（0–9999）转中文，units 决定用大写还是读数。 */
function sectionToText(section: number, digits: string[], units: string[]): string {
  let out = ''
  let zeroPending = false
  let started = false

  for (let pos = 3; pos >= 0; pos -= 1) {
    const divisor = 10 ** pos
    const digit = Math.floor(section / divisor) % 10

    if (digit === 0) {
      // 只有已经出现过非零数字，才记「待补零」；前导零不出零
      if (started) zeroPending = true
      continue
    }
    if (zeroPending) {
      out += digits[0]
      zeroPending = false
    }
    out += digits[digit] + units[pos]
    started = true
  }
  return out
}

/** 非负整数转中文，digits/units 决定大写或读数。 */
function integerToText(value: number, digits: string[], units: string[], bigUnits: string[]): string {
  if (value === 0) return digits[0]

  const sections: number[] = []
  let rest = value
  while (rest > 0) {
    sections.push(rest % 10000)
    rest = Math.floor(rest / 10000)
  }

  let out = ''
  // 从高位到低位拼，处理「亿」后接「万」时的补零
  for (let i = sections.length - 1; i >= 0; i -= 1) {
    const section = sections[i]
    if (section === 0) {
      // 整节为 0：若后面还有非零节，需要补一个「零」
      const hasLowerNonZero = sections.slice(0, i).some((s) => s > 0)
      if (hasLowerNonZero && out && !out.endsWith(digits[0])) out += digits[0]
      continue
    }
    // 高位节不为 0、但本节不足 4 位（例如 100000 的「10」在万位），补零
    if (out && section < 1000 && !out.endsWith(digits[0])) out += digits[0]
    out += sectionToText(section, digits, units) + bigUnits[i]
  }
  return out
}

/**
 * 数字 → 财务大写金额。
 * 100 → 人民币壹佰元整；1234.56 → 人民币壹仟贰佰叁拾肆元伍角陆分；0 → 人民币零元整
 */
export function toLegalRmbUppercase(amount: number | string): string {
  const raw = typeof amount === 'number' ? amount : Number(String(amount).replace(/[,，\s]/g, ''))
  if (!Number.isFinite(raw)) return ''
  const negative = raw < 0
  const abs = Math.abs(raw)

  // 四舍五入到分。用字符串修正避免 1.005 → 1.00 这类浮点误差。
  const cents = Math.round(abs * 100 + Number.EPSILON * Math.max(1, abs))
  const yuan = Math.floor(cents / 100)
  const jiao = Math.floor(cents / 10) % 10
  const fen = cents % 10

  let out = integerToText(yuan, DIGITS_UPPER, SECTION_UNITS_UPPER, BIG_UNITS) + '元'
  if (jiao === 0 && fen === 0) {
    out += '整'
  } else {
    if (jiao === 0) {
      // 元位后直接是分：按票据规则要写「零X分」
      out += '零' + DIGITS_UPPER[fen] + '分'
    } else {
      out += DIGITS_UPPER[jiao] + '角'
      if (fen > 0) out += DIGITS_UPPER[fen] + '分'
    }
  }
  return (negative ? '负' : '人民币') + out
}

/**
 * 数字 → 中文读数（非财务，日常表达）。
 * 100 → 一百；1234.56 → 一千二百三十四点五六
 */
export function toChineseReadout(amount: number | string): string {
  const raw = typeof amount === 'number' ? amount : Number(String(amount).replace(/[,，\s]/g, ''))
  if (!Number.isFinite(raw)) return ''
  const negative = raw < 0
  const abs = Math.abs(raw)
  const intPart = Math.floor(abs)
  const decimals = String(Number((abs - intPart).toFixed(6))).split('.')[1] ?? ''

  let out = integerToText(intPart, DIGITS_LOWER, SECTION_UNITS_LOWER, BIG_UNITS)
  if (decimals) {
    out += '点' + decimals.split('').map((d) => DIGITS_LOWER[Number(d)]).join('')
  }
  return (negative ? '负' : '') + out
}

/** 清理输入：只留数字、小数点和负号，逗号千分位直接去掉。 */
export function sanitizeAmountInput(raw: string): string {
  const cleaned = raw.replace(/[,，\s]/g, '').replace(/[^\d.\-]/g, '')
  const negative = cleaned.startsWith('-')
  const body = cleaned.replace(/-/g, '')
  const parts = body.split('.')
  const merged = parts.length > 1 ? `${parts[0]}.${parts.slice(1).join('')}` : parts[0]
  return (negative ? '-' : '') + merged
}
