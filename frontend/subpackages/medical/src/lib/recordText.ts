import { deliveryLine } from './delivery'
import type { MaterialType, RecordForm, RecordMode, SortOrder, SubmitRecord } from '../types/record'

/**
 * 交接的**唯一参数通道**。
 *
 * 契约同 legal 合同审查（`docs/architecture/biz_domain/domain-package-template.md` §5.6）：
 * 核心不改写 `text`，交接载荷不放模板元数据、提示词、会话 ID。预填配置、输入方式
 * 与交付期望只能写进这段纯文本；工具编排与输出格式归技能契约，域不代写。
 */

/** 域自有键：只存可丢的提交记录，不碰任何核心 localStorage 键。 */
const HISTORY_KEY = 'prismclaw.medical.record.history.v1'
const MAX_RECORDS = 20

export const MAX_SIZE = 50 * 1024 * 1024
/** 用户可选文件白名单；粘贴文本物化的 粘贴病历.md 由页面构造，不经过此校验。 */
export const ALLOWED_EXT: readonly string[] = ['png', 'jpg', 'jpeg', 'webp', 'pdf', 'doc', 'docx', 'txt', 'xls', 'xlsx']
export const MAX_TEXT_CHARS = 200000
/** 粘贴文本物化后的原件名：与 legal 粘贴合同.md 同构的来源名称。 */
export const TEXT_SOURCE_NAME = '粘贴病历.md'

export type SourceKind = 'file' | 'text'

/* ── 表单选项与文案 ───────────────────────────────────────── */

export const MODE_OPTIONS: readonly { value: RecordMode; label: string; title: string }[] = [
  { value: 'panorama', label: '全景病历页', title: '三视图齐全，适合整体浏览' },
  { value: 'timeline', label: '病程时间轴', title: '多次就诊按时间排布' },
  { value: 'mdt', label: 'MDT 投屏页', title: '会诊投屏用，突出进展与待核实项' },
  { value: 'medication', label: '用药整理', title: '处方用法与实际服法并列，差异标待核实' },
]

export const MATERIAL_OPTIONS: readonly { value: MaterialType; label: string }[] = [
  { value: 'discharge', label: '出院记录' },
  { value: 'lab', label: '化验单' },
  { value: 'imaging', label: '影像报告' },
  { value: 'pathology', label: '病理报告' },
  { value: 'medication_list', label: '用药清单' },
  { value: 'other', label: '其它' },
]

export const SORT_OPTIONS: readonly { value: SortOrder; label: string }[] = [
  { value: 'desc', label: '倒序（晚→早）' },
  { value: 'asc', label: '正序（早→晚）' },
]

/** 上传材料时的形态行：与随后交付的 HTML 页面一致。 */
const MODE_LINE: Record<RecordMode, string> = {
  panorama: '全景病历页（三视图齐全）',
  timeline: '病程时间轴',
  mdt: 'MDT 投屏视图（突出进展与待核实项）',
  medication: '用药区块',
}

/**
 * 纯粘贴且默认不产文件时，形态行必须改成文字稿。
 * 不能一边要求「全景病历页 / 三视图」，一边在交付行要求直接回复、不生成文件。
 */
const TEXT_MODE_LINE: Record<RecordMode, string> = {
  panorama: '全景病历文字稿（按健康概览、病程时间轴、指标趋势组织）',
  timeline: '病程时间轴文字稿',
  mdt: 'MDT 讨论要点文字稿（进展、风险与待核实项）',
  medication: '用药整理文字稿（处方用法与实际服法并列，差异标待核实）',
}

/** 上传材料时的产物形态，按整理形态派生（与合同按文件格式派生不同）。 */
const DELIVERABLE: Record<RecordMode, string> = {
  panorama: '单页全景病历 HTML',
  timeline: '病程时间轴页（HTML），待回报项目注明',
  mdt: 'MDT 投屏全景页（HTML），风险卡指向进展与待核实信息',
  medication: '用药区块（HTML），处方用法与实际服法并列，差异标待核实',
}

const SORT_TEXT: Record<SortOrder, string> = {
  asc: '按时间正序排列',
  desc: '按时间倒序排列',
}

const MATERIAL_LABEL: Record<MaterialType, string> = Object.fromEntries(
  MATERIAL_OPTIONS.map((option) => [option.value, option.label]),
) as Record<MaterialType, string>

const INPUT_LABEL: Record<SourceKind, string> = {
  file: '附件上传',
  text: '粘贴文本',
}

/**
 * 预填配置 → 任务文本。空值行整行省略。
 * 「整理口径」为固定尾块；「交付方式」按输入通道分化——上传材料默认随附文件，
 * 纯粘贴默认直接给整理结果（见 `deliveryLine`）。
 */
export function buildRecordText(form: RecordForm, source: { kind: SourceKind; name: string }): string {
  const materials =
    form.materials.length > 0
      ? form.materials.map((item) => MATERIAL_LABEL[item]).join('、')
      : source.kind === 'file'
        ? '以附件内容为准'
        : '以粘贴内容为准'
  const textOnly = source.kind === 'text'
  const modeLabels = textOnly ? TEXT_MODE_LINE : MODE_LINE
  const selectedMode =
    form.mode === 'timeline'
      ? `${modeLabels.timeline}（${SORT_TEXT[form.sortOrder]}）`
      : modeLabels[form.mode]
  const lines = [
    '请整理以下病历资料。',
    '',
    `整理形态：${selectedMode}`,
    `资料类型：${materials}`,
    `输入方式：${INPUT_LABEL[source.kind]}`,
    `来源名称：${source.name}`,
  ]
  const extra = form.extra.trim()
  if (extra) lines.push(`补充信息：${extra}`)
  lines.push(
    '',
    '整理口径：资料缺失项一律标「待确认」，不得补写；互相冲突的信息并列保留，不做裁决。',
    deliveryLine({ uploaded: source.kind === 'file', fileSpec: DELIVERABLE[form.mode] }),
  )
  return lines.join('\n')
}

/* ── 本地提交记录 ─────────────────────────────────────────── */

export function extOf(name: string): string {
  const i = name.lastIndexOf('.')
  return i < 0 ? '' : name.slice(i + 1).toLowerCase()
}

export function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes}B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)}KB`
  return `${(bytes / 1024 / 1024).toFixed(1)}MB`
}

export function formatWhen(iso: string): string {
  const when = new Date(iso)
  if (Number.isNaN(when.getTime())) return iso
  return when.toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' })
}

function isRecordMode(value: unknown): value is RecordMode {
  return MODE_OPTIONS.some((option) => option.value === value)
}

function isMaterialType(value: unknown): value is MaterialType {
  return MATERIAL_OPTIONS.some((option) => option.value === value)
}

function isSortOrder(value: unknown): value is SortOrder {
  return SORT_OPTIONS.some((option) => option.value === value)
}

/** 本地历史必须可直达会话：缺定位字段的旧记录直接过滤，不做回填兼容。 */
function isSubmitRecord(value: unknown): value is SubmitRecord {
  if (!value || typeof value !== 'object') return false
  const record = value as Record<string, unknown>
  return (
    typeof record.id === 'string' &&
    typeof record.fileName === 'string' &&
    typeof record.createdAt === 'string' &&
    isRecordMode(record.mode) &&
    Array.isArray(record.materials) &&
    record.materials.every(isMaterialType) &&
    isSortOrder(record.sortOrder) &&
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
  return `mr_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 8)}`
}

export function makeSubmitRecord(
  form: RecordForm,
  fileName: string,
  session: { sessionId: string; workspaceId: string },
): SubmitRecord {
  return {
    id: newId(),
    fileName,
    createdAt: new Date().toISOString(),
    mode: form.mode,
    materials: [...form.materials],
    sortOrder: form.sortOrder,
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
