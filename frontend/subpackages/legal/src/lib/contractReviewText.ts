import { STANCE_LABEL, STRICTNESS_LABEL, STANCE_OPTIONS, STRICTNESS_OPTIONS } from '../data/contractReviewExpert'
import type { ReviewForm, Stance, Strictness, SubmitRecord } from '../types/contractReview'

/** 域自有键：只存可丢的提交记录与审阅人输入初值，不碰任何核心 localStorage 键。 */
const HISTORY_KEY = 'prismclaw.legal.contract_review.history.v1'
const REVIEWER_KEY = 'prismclaw.legal.contract_review.reviewer.v1'
const MAX_RECORDS = 20

export const MAX_SIZE = 50 * 1024 * 1024
/** 用户可选文件白名单；粘贴文本物化的 粘贴合同.md 由页面构造，不经过此校验。 */
export const ALLOWED_EXT: readonly string[] = ['docx', 'pdf']
export const MAX_TEXT_CHARS = 200000
/** 粘贴文本物化后的原件名：业务域、技能、CLI 三处共用的来源名称。 */
export const TEXT_SOURCE_NAME = '粘贴合同.md'

export type SourceKind = 'file' | 'text'

export function extOf(name: string): string {
  const i = name.lastIndexOf('.')
  return i < 0 ? '' : name.slice(i + 1).toLowerCase()
}

export function formatSize(bytes: number): string {
  return bytes >= 1048576
    ? `${(bytes / 1048576).toFixed(1)} MB`
    : `${Math.max(1, Math.round(bytes / 1024))} KB`
}

export function formatWhen(iso: string): string {
  const when = new Date(iso)
  if (Number.isNaN(when.getTime())) return iso
  return when.toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' })
}

const INPUT_LABEL: Record<SourceKind, string> = {
  file: '合同文件（Word / PDF）',
  text: '粘贴文本',
}

/**
 * 交接的**唯一参数通道**。
 *
 * 契约见 `docs/architecture/biz_domain/domain-package-template.md` §5.6（交接通道）
 * 与 §5.6.1（域不落盘）：核心不改写 `text`，交接载荷不放模板元数据、提示词、会话 ID。
 * 四项配置与输入方式只能写进这段纯文本；交付物规则归技能契约，域不代写。
 */
export function buildReviewText(form: ReviewForm, source: { kind: SourceKind; name: string }): string {
  const reviewer = form.reviewer.trim() || '未署名审阅'
  const type = form.contractType || '未指定，请按合同标题判断'
  return [
    '请审查以下内容中的合同，输出供律师复核的工作底稿。',
    '',
    `我方立场：${STANCE_LABEL[form.stance]}`,
    `审查口径：${STRICTNESS_LABEL[form.strictness]}`,
    `合同类型：${type}`,
    `审阅人：${reviewer}`,
    `输入方式：${INPUT_LABEL[source.kind]}`,
    `来源名称：${source.name}`,
    '',
    '要求：',
    '1. 先按合同标题与结构判断协议类型，再按对应审查剧本逐条审查；合同类型已明确时直接采用，无需再次确认路由。',
    '2. 输出绿 / 黄 / 红分级与理由、条款定位、修订建议、业务影响摘要、待审批事项。',
    '3. 每条结论附来源标注 [序号] 来源名称:条款号 | 原文片段；法条、案例、期限等未经核实的标 [待核验]，不得编造条号或案号。',
    `4. 文末落款「审阅人：${reviewer}」+ 日期；不给「可直接签署」结论。`,
    '5. 用简体中文输出，末尾附「本结果由 AI 生成，仅供执业参考，采用前需自行复核」。',
  ].join('\n')
}

function isStance(value: unknown): value is Stance {
  return STANCE_OPTIONS.some((option) => option.value === value)
}

function isStrictness(value: unknown): value is Strictness {
  return STRICTNESS_OPTIONS.some((option) => option.value === value)
}

/** 本地历史必须可直达会话：缺定位字段的旧记录直接过滤，不做回填兼容。 */
function isSubmitRecord(value: unknown): value is SubmitRecord {
  if (!value || typeof value !== 'object') return false
  const record = value as Record<string, unknown>
  return (
    typeof record.id === 'string' &&
    typeof record.fileName === 'string' &&
    typeof record.createdAt === 'string' &&
    isStance(record.stance) &&
    isStrictness(record.strictness) &&
    typeof record.contractType === 'string' &&
    typeof record.reviewer === 'string' &&
    typeof record.sessionId === 'string' &&
    typeof record.workspaceId === 'string'
  )
}

/** 隐私模式 / 配额不足一律静默降级：历史丢了不影响功能。 */
export function readHistory(): SubmitRecord[] {
  try {
    const raw = localStorage.getItem(HISTORY_KEY)
    if (!raw) return []
    const parsed: unknown = JSON.parse(raw)
    if (!Array.isArray(parsed)) throw new Error('bad shape')
    return parsed.filter(isSubmitRecord).slice(0, MAX_RECORDS)
  } catch {
    clearHistoryStorage()
    return []
  }
}

function writeHistory(list: SubmitRecord[]): void {
  try {
    localStorage.setItem(HISTORY_KEY, JSON.stringify(list))
  } catch {
    /* 隐私模式 / 配额不足：静默降级 */
  }
}

export function clearHistoryStorage(): void {
  try {
    localStorage.removeItem(HISTORY_KEY)
  } catch {
    /* 隐私模式：静默降级 */
  }
}

function newId(): string {
  try {
    if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
      return crypto.randomUUID()
    }
  } catch {
    /* 非安全上下文：回落时间戳 */
  }
  return `cr_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 8)}`
}

export function makeSubmitRecord(
  form: ReviewForm,
  fileName: string,
  session: { sessionId: string; workspaceId: string },
): SubmitRecord {
  return {
    id: newId(),
    fileName,
    createdAt: new Date().toISOString(),
    stance: form.stance,
    strictness: form.strictness,
    contractType: form.contractType,
    reviewer: form.reviewer.trim(),
    sessionId: session.sessionId,
    workspaceId: session.workspaceId,
  }
}

/** 核心确认建会话后调用；读取最新存储，避免并发回传互相覆盖。 */
export function saveSubmitRecord(record: SubmitRecord): SubmitRecord[] {
  const next = [record, ...readHistory()].slice(0, MAX_RECORDS)
  writeHistory(next)
  return next
}

export function readReviewer(): string {
  try {
    return localStorage.getItem(REVIEWER_KEY) ?? ''
  } catch {
    return ''
  }
}

/** 只存输入初值，不从账号 / 档案 / 服务端代填任何具体个人。 */
export function writeReviewer(value: string): void {
  try {
    if (value) localStorage.setItem(REVIEWER_KEY, value)
    else localStorage.removeItem(REVIEWER_KEY)
  } catch {
    /* 隐私模式：静默降级 */
  }
}
