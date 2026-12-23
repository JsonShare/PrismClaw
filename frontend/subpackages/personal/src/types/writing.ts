/**
 * 公众号写作类型 —— 域内模型 + 核心 REST 镜像。
 *
 * 本域纯前端、无自有后端；核心 REST 字段与后端 pydantic / 既有 legal 镜像逐字对应，
 * 只做传输层形状声明，不承载业务规则（`article.json` 是元数据权威，见域功能文档 §3.1）。
 */

/* ── 文章元数据（article.json） ─────────────────────────── */

/** 排版密度档位。 */
export type Density = 'compact' | 'standard' | 'relaxed'
/** 工作区编辑视图：分栏 / 纯编辑 / 纯预览。 */
export type ViewMode = 'split' | 'edit' | 'preview'
/** 保存状态机。 */
export type SaveState = 'saved' | 'dirty' | 'saving' | 'error'

/** 工作区根 `article.json` 的形状；缺省字段由读取方兜底。 */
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
