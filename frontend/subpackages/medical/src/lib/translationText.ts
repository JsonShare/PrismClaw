import { deliveryLine } from './delivery'
import type { TranslateForm } from '../types/translation'

/**
 * 交接的**唯一参数通道**（契约同 legal 合同审查 / 病历整理，§5.6）：
 * 核心不改写 `text`，交接载荷不放模板元数据、提示词、会话 ID。
 * 目标语言与交付期望只能写进这段纯文本；工具编排与输出格式归技能契约。
 */

export const MAX_SIZE = 50 * 1024 * 1024
export const MAX_TEXT_CHARS = 200000
/** 粘贴原文物化后的原件名：原文走 files 通道，正文不再混入任务指令。 */
export const TEXT_SOURCE_NAME = '粘贴原文.txt'

/** 用户可选文件白名单（与选择器 accept 一致，翻译页无 webp）。 */
export const ALLOWED_EXT: readonly string[] = ['png', 'jpg', 'jpeg', 'pdf', 'doc', 'docx', 'txt', 'xls', 'xlsx']

/**
 * 预填配置 → 任务文本。原文不进本文本（走 files 通道）；用户不做场景分类，
 * 格式由技能按资料类型自行选用。
 * 交付方式是条件句：没上传材料就只要正文译文，上传了才出文件（见 `deliveryLine`）。
 */
export function buildTranslationText(
  form: TranslateForm,
  source: { label: string; name: string; uploaded: boolean },
): string {
  const lines = [
    '请翻译以下医学资料。',
    '',
    `翻译方向：翻译成 ${form.target}（源语言自动识别）`,
    `输入方式：${source.label}`,
    `来源名称：${source.name}`,
  ]
  const extra = form.extra.trim()
  if (extra) lines.push(`补充信息：${extra}`)
  lines.push(
    '',
    '翻译口径：忠实原文，不增译不漏译，不解读或推算数据；源语言自动识别，中英混排全部纳入翻译；格式按资料类型选用惯例写法；术语以补充信息为准，未指定时采用目标语种文献惯用译法。',
    deliveryLine({ uploaded: source.uploaded, fileSpec: '中英对照译文文件' }),
  )
  return lines.join('\n')
}

/* ── 本地校验工具 ─────────────────────────────────────────── */

export function extOf(name: string): string {
  const i = name.lastIndexOf('.')
  return i < 0 ? '' : name.slice(i + 1).toLowerCase()
}

export function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes}B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)}KB`
  return `${(bytes / 1024 / 1024).toFixed(1)}MB`
}
