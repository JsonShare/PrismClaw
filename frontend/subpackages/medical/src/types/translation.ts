import type { TargetLanguage } from '../data/directions'

/**
 * 翻译页预填参数。原文是自由文本，不参与表单——咨询框只放待翻译内容，
 * 交付要求由 `buildTranslationText` 统一组装。
 */
export interface TranslateForm {
  /** 目标语言：用户唯一需要动的参数 */
  target: TargetLanguage
  /** 自由文本，原样拼入「补充信息」；空白则整行省略（术语要求等长尾信息）。 */
  extra: string
}
