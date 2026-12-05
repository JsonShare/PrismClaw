import type { DocTemplate, SlotMeta } from '../data/templates'
import { templateSlots } from '../data/templates'

/** 零宽字符：原型用「零宽空格」当光标锚点，复制粘贴时会被一起带出来 */
const ZERO_WIDTH = /[\u200b\u200c\u200d\ufeff]/g

/**
 * 正文标点清理。
 *
 * 空槽会被整体跳过（占位提示永不进正文），代价是句子里留下 `：，` `，，`
 * 这类连排标点。规则来自交接契约 §4.3，另加两条尾部清理：
 * 句末残留的 `，` / `：` 直接去掉，否则整段看起来像被截断。
 */
function cleanupProse(input: string): string {
  return input
    .replace(ZERO_WIDTH, '')
    .replace(/\u00a0/g, ' ')
    .replace(/[ \t]{2,}/g, ' ')
    .replace(/[：:]\s*(?=[，。；、])/g, '')
    .replace(/([，。；、])\s*(?=[，。；、])/g, '')
    .replace(/\s+([，。；、：])/g, '$1')
    .replace(/[，、；：]+(?=。)/g, '')
    .replace(/[，、；：]+$/, '')
    .replace(/\n{3,}/g, '\n\n')
    .trim()
}

/**
 * 从受控槽值组装自然语言正文。
 * 只读 state，不读 DOM；段落换行保留，占位提示不进正文。
 */
export function assembleFromTemplate(
  template: DocTemplate,
  values: Record<string, string>,
): string {
  let out = ''
  template.parts.forEach((part, index) => {
    if (typeof part === 'string') {
      out += part
      return
    }
    out += (values[`s${index}`] ?? '').trim()
  })
  return cleanupProse(out)
}

/**
 * 要素式文书的正文。
 *
 * 交接契约 §4.4 说「不要用 chip 名替用户编一句话」——那是针对**正文为空**的场景
 * （拿 chip 当内容发出去，等于替用户说他没说的话）。用户确实写了内容之后，
 * 末尾补一句指明文书类型，与「传统文书」模板末尾那句
 * 「请基于上述信息起草一份民事起诉状」是同一件事。
 *
 * 不补这句的后果更严重：交接只传纯文本，案由与文书类型没有别的通道能到达模型，
 * 模型只能猜。
 */
export function assembleElementText(
  bodyText: string,
  pick: { caseType: string; subType: string } | null,
): string {
  const body = bodyText.trim()
  if (!body) return ''
  const closing = pick ? `请按要素式要求，基于上述信息起草一份《${pick.caseType}${pick.subType}》。` : ''
  return cleanupProse(`${body}\n\n${closing}`)
}

/** 全部空槽 */
export function emptySlots(template: DocTemplate | null, values: Record<string, string>): SlotMeta[] {
  if (!template) return []
  return templateSlots(template).filter((slot) => (values[slot.id] ?? '').trim().length === 0)
}

/** 空槽里的关键要素（发送前硬门禁会点名） */
export function missingKeySlots(
  template: DocTemplate | null,
  values: Record<string, string>,
): SlotMeta[] {
  return emptySlots(template, values).filter((slot) => slot.required)
}
