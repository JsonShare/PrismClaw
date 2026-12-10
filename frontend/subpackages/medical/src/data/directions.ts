/**
 * 目标语言。
 *
 * 只保留中英互译：技能 `medical-translation` 的声明范围就是中英互译，
 * 没有日/德等其他语种。源语言一律自动识别（口径固定行声明），用户只选目标——
 * 旧版「源语言 × 目标语言」2×2 四选项中，显式源语言的唯一价值（混排文档强制
 * 全量翻译）由口径行的「中英混排全部纳入翻译」兜住，不再让用户分辨。
 *
 * 语言不是 handoff 协议字段（`HandoffPayload` 没有语言字段），只能作为预填
 * 参数编译进任务文本，见 `lib/translationText.ts`。
 */
export const TARGET_LANGUAGES = ['English', '中文'] as const

export type TargetLanguage = (typeof TARGET_LANGUAGES)[number]
