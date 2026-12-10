/**
 * 语言方向。
 *
 * 只保留中英互译：技能 `medical-translation` 的声明范围就是中英互译，
 * 没有日/德等其他语种。方向不是 handoff 协议字段（`HandoffPayload` 没有
 * 语言方向），只能编译进正文开头语，见 `lib/prompt.ts`。
 */
export const DIRECTIONS = [
  '中文 → English',
  'English → 中文',
  '自动识别 → English',
  '自动识别 → 中文',
] as const

export type Direction = (typeof DIRECTIONS)[number]
