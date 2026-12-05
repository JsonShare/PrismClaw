import type { Direction } from '../data/directions'
import type { QueryTemplate } from '../data/queries'
import type { RecordQueryTemplate } from '../data/recordQueries'

/**
 * 方向 → 开头语。
 *
 *   `中文 → English`      ⇒「中文翻译成English：」
 *   `自动识别 → English`  ⇒「翻译成English：」
 *
 * 方向不是 handoff 协议字段（`HandoffPayload` 没有语言方向），只能写进正文。
 * 用户可手动改写开头语，改写即覆盖——方向是提示语，不是协议约束。
 */
function dirPrefix(dir: Direction): string {
  const [from, to] = dir.split(' → ')
  if (from === '自动识别') return `翻译成${to}：`
  return `${from}翻译成${to}：`
}

/**
 * 模板拼装：开头语 + 原文（引号包裹）+ 交付要求。
 *
 * 约束块（`note`）放在正文**之后**：核心用 `text.slice(0, 200)` 生成会话标题，
 * 开头语与原文在前，标题才读得出「翻的是什么」。
 */
export function buildPrompt(q: QueryTemplate, dir: Direction = q.dir): string {
  return `${dirPrefix(dir)}\n“${q.source}”\n\n${q.note}`
}

/**
 * 病历模板拼装：开头语 + 资料（引号包裹）+ 整理要求。
 *
 * 与翻译页同构，但没有方向参数——病历整理没有「从哪种语言到哪种语言」的概念。
 * 开头语「整理病历：」同样是为了让核心用 `text.slice(0, 200)` 生成的会话标题
 * 读得出任务类型。
 */
export function buildRecordPrompt(q: RecordQueryTemplate): string {
  return `整理病历：\n“${q.source}”\n\n${q.note}`
}
