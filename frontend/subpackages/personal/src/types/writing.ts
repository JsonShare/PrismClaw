/**
 * 公众号写作类型 —— 域内模型 + 核心 REST 镜像。
 *
 * 本域纯前端、无自有后端；核心 REST 字段与后端 pydantic / 既有 legal 镜像逐字对应，
 * 只做传输层形状声明，不承载业务规则（元数据权威是工作区根 `workbench-data.json` 信封，
 * 见域功能文档 §3.1）。
 */

import type { EnvelopeLoadStatus, WorkbenchEnvelope } from '@/lib/workbenchEnvelope'

/* ── 文章元数据（工作台信封 workbench-data.json） ─────────── */

/** 排版密度档位。 */
export type Density = 'compact' | 'standard' | 'relaxed'
/** 工作区编辑视图：分栏 / 纯编辑 / 纯预览。 */
export type ViewMode = 'split' | 'edit' | 'preview'
/** 保存状态机。 */
export type SaveState = 'saved' | 'dirty' | 'saving' | 'error'

/**
 * 信封 `data` 载荷（域私有，`data.schemaVersion` 归域维护）。
 * 未知键不在类型层声明：归一化 / 更新都经对象 spread 在运行时原样保留（浅合并），不静默丢弃未来字段。
 */
export interface ArticleData {
  schemaVersion: number
  templateId: string
  density: Density
}

/** 文章视图模型：由工作台信封 + `data` 组装（`title` 取信封 `name`）。 */
export interface ArticleMeta {
  id: string
  title: string
  templateId: string
  density: Density
  createdAt: string
  updatedAt: string
}

/* ── 模板 ─────────────────────────────────────────────── */

type TemplateCategory = '简约' | '商务' | '文艺' | '活力' | '暗色'

export interface WritingTemplate {
  id: string
  name: string
  desc: string
  category: TemplateCategory
  appearance: 'light' | 'dark'
  font: { body: string; head: string }
  sizes: { h1: number; h2: number; h3: number; body: number; lh: number; gap: number }
  tokens: {
    bg: string
    body: string
    title: string
    muted: string
    line: string
    accent: string
    soft: string
    tagBg: string
    codeBg: string
    codeFg: string
    preBg: string
    preFg: string
    tableHeadBg: string
    tableHeadFg?: string
    strong: string
  }
  structure: {
    numStyle: 'none' | 'watermark' | 'badge' | 'chip' | 'plain'
    quoteStyle: 'bar' | 'card' | 'warm' | 'big'
    endStyle: 'line' | 'square' | 'dot' | 'classic'
    h2Decor: 'none' | 'bar' | 'underline' | 'rule'
    palette?: string[]
  }
}

/* ── 核心 REST 镜像（域只消费不改，见 domain-bundle-design §8.5） ── */

export interface WorkspaceItem {
  id: string
  name: string
  sandbox_tier?: string
}

export interface DeleteWorkspaceResponse {
  ok: boolean
  deleted_sessions: number
  failed_sessions: number
}

export interface ReadTextResponse {
  path: string
  text: string
  truncated: boolean
}

interface UploadItem {
  original_name: string
  path: string
  size_bytes: number
  mime_type: string | null
}

interface UploadSkippedItem {
  name: string
  code: string
}

export interface UploadResponse {
  files: UploadItem[]
  skipped: UploadSkippedItem[]
  session_id: string | null
}

/**
 * `GET /api/workspaces/{id}/workbench-meta` 响应（四态）。
 * `ok`：`envelope` 为迁移后信封、`raw` 为 null；
 * `future`：`envelope` 为 null、`raw` 为未迁移原始内容且 `readOnly=true`；
 * `missing`：两者皆 null；`corrupt`：`raw` 尽量带原始解析结果、`error/errorCode` 给原因。
 */
export interface WorkbenchMetaResponse {
  status: EnvelopeLoadStatus
  envelope: WorkbenchEnvelope<ArticleData> | null
  raw: Record<string, unknown> | null
  error: string | null
  errorCode: string | null
  readOnly: boolean
}

/** `GET /api/workbench-meta` 列表条目（统一 schema，损坏条目不隐藏）。 */
export interface WorkbenchMetaListItem {
  id: string
  domain: string | null
  name: string | null
  status: string | null
  createdAt: string | null
  updatedAt: string | null
  archivedAt: string | null
  data: Record<string, unknown> | null
  corrupt: boolean
  readOnly: boolean
  error: string | null
  errorCode: string | null
}

export interface WorkbenchMetaListResponse {
  items: WorkbenchMetaListItem[]
  total: number
  limit: number
  offset: number
}
