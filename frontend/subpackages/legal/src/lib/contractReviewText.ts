import { STANCE_LABEL, STRICTNESS_LABEL, STANCE_OPTIONS, STRICTNESS_OPTIONS } from '../data/contractReviewExpert'
import type { ReviewForm, Stance, Strictness, SubmitRecord } from '../types/contractReview'

/** 用户内容按稳定账号分键，避免跨账号暴露文件名、审阅人和会话定位。 */
const HISTORY_PREFIX = 'prismclaw.legal.contract_review.history'
const REVIEWER_PREFIX = 'prismclaw.legal.contract_review.reviewer'
const MAX_RECORDS = 20

function scopedKey(prefix: string, userId: string): string {
  return `${prefix}.${encodeURIComponent(userId)}`
}

export const MAX_SIZE = 50 * 1024 * 1024
/** 用户可选文件白名单；粘贴文本物化的 粘贴合同.md 由页面构造，不经过此校验。 */
export const ALLOWED_EXT: readonly string[] = ['docx', 'pdf']
export const MAX_TEXT_CHARS = 200000
/** 粘贴文本物化后的展示文件名；提交定位使用上传后生成的 source_ref。 */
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
  const pad = (value: number) => String(value).padStart(2, '0')
  return `${when.getFullYear()}-${pad(when.getMonth() + 1)}-${pad(when.getDate())} ${pad(when.getHours())}:${pad(when.getMinutes())}`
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
 * 四项配置、输入方式与用户可见的交付期望只能写进这段纯文本；工具编排、
 * 调用方式与模型输出格式归技能契约，域不代写，避免形成第二套执行契约。
 */
export function buildReviewText(form: ReviewForm, source: { kind: SourceKind; name: string }): string {
  const reviewer = form.reviewer.trim() || 'PrismClaw'
  const type = form.contractType || '未指定，请按合同标题判断'
  // 交付期望按真实输入能力派生：粘贴文本没有原件副本，不能承诺修订版/批注版。
  const deliverable =
    source.kind === 'text'
      ? '审查意见书（粘贴文本无原件副本，不生成修订版或批注版）'
      : extOf(source.name) === 'pdf'
        ? '审查意见书；实际成功写入高亮时另生成 PDF 审阅批注版'
        : '审查意见书；实际成功写入修订时另生成 Word 审阅修订版'
  return [
    '请审查以下合同。',
    '',
    `我方立场：${STANCE_LABEL[form.stance]}`,
    `审查口径：${STRICTNESS_LABEL[form.strictness]}`,
    `合同类型：${type}`,
    `审阅人：${reviewer}`,
    `输入方式：${INPUT_LABEL[source.kind]}`,
    `来源名称：${source.name}`,
    '',
    `本次交付：${deliverable}`,
    '审查结论以交付文件为准；没有交付文件的回复视为未完成。',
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

/** 无账号身份时不读取任何历史。 */
export function readHistory(userId: string | null): SubmitRecord[] {
  if (!userId) return []
  try {
    const raw = localStorage.getItem(scopedKey(HISTORY_PREFIX, userId))
    if (!raw) return []
    const parsed: unknown = JSON.parse(raw)
    if (!Array.isArray(parsed)) throw new Error('bad shape')
    return parsed.filter(isSubmitRecord).slice(0, MAX_RECORDS)
  } catch {
    clearHistoryStorage(userId)
    return []
  }
}

function writeHistory(userId: string, list: SubmitRecord[]): void {
  try {
    localStorage.setItem(scopedKey(HISTORY_PREFIX, userId), JSON.stringify(list))
  } catch {
    /* 隐私模式 / 配额不足：静默降级 */
  }
}

export function clearHistoryStorage(userId: string | null): void {
  if (!userId) return
  try {
    localStorage.removeItem(scopedKey(HISTORY_PREFIX, userId))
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

/** 核心确认建会话后调用；读取该账号最新存储，避免并发回传互相覆盖。 */
export function saveSubmitRecord(userId: string, record: SubmitRecord): SubmitRecord[] {
  const next = [record, ...readHistory(userId)].slice(0, MAX_RECORDS)
  writeHistory(userId, next)
  return next
}

export function readReviewer(userId: string | null): string {
  if (!userId) return ''
  try {
    return localStorage.getItem(scopedKey(REVIEWER_PREFIX, userId)) ?? ''
  } catch {
    return ''
  }
}

/** 只存当前账号输入初值，不从账号 / 档案 / 服务端代填任何具体个人。 */
export function writeReviewer(userId: string | null, value: string): void {
  if (!userId) return
  try {
    const key = scopedKey(REVIEWER_PREFIX, userId)
    if (value) localStorage.setItem(key, value)
    else localStorage.removeItem(key)
  } catch {
    /* 隐私模式：静默降级 */
  }
}
