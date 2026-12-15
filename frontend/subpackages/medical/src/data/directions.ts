/** 翻译输入框内的原语言方向；只用于本次任务文本，不做持久化配置。 */
export const DIRECTIONS = [
  '中文 → English',
  'English → 中文',
  '自动识别 → English',
  '自动识别 → 中文',
] as const

export type Direction = (typeof DIRECTIONS)[number]

export function directionInstruction(direction: Direction): string {
  const [source, target] = direction.split(' → ')
  return source === '自动识别'
    ? `翻译成${target}：`
    : `${source}翻译成${target}：`
}
