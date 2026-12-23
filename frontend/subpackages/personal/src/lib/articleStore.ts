/**
 * 文章数据层 —— 一篇文章 = 一个核心工作区 `article-<8hex>`。
 *
 * 唯一持久化渠道是核心工作区文件 API（本域无自有后端）：
 *   - `article.json` 元数据唯一真源
 *   - `article.md`   正文唯一真源
 *
 * 对外只暴露领域操作（列表 / 加载 / 创建 / 重命名 / 删除 / 导入 / 更新元数据 / 保存状态机），
 * 不向调用方泄漏缓存与串行队列细节；协议异常统一归一为带中文文案的 `ApiError`。
 */

import {
  ApiError,
  createWorkspace,
  deleteWorkspace,
  listWorkspaces,
  readTextFile,
  renameWorkspace,
  writeTextFile,
} from '../api/client'
import type {
  ArticleMeta,
  DeleteWorkspaceResponse,
  Density,
  SaveState,
  WorkspaceItem,
} from '../types/writing'
import { clearWritingCoord, isArticleId, readWritingCoord } from '../pages/writing/writingDeepLink'
import { FALLBACK_TITLE, excerptOf, hasAllowedNameChars, sanitizeWorkspaceName, wordCount } from './articleMeta'

const ARTICLE_META_FILE = 'article.json'
const ARTICLE_MARKDOWN_FILE = 'article.md'
/** 看板逐篇读文件的并发上限（避免 N+1 并发读打爆工作区接口）。 */
const LIST_CONCURRENCY = 6
/** 新建工作区 id 冲突（409）后的重试次数上限。 */
const MAX_ID_RETRIES = 3
/** 正文自动保存防抖。 */
const AUTOSAVE_DELAY_MS = 800

export const DEFAULT_TEMPLATE_ID = 'classic'
export const DEFAULT_DENSITY: Density = 'standard'

/* ── 类型 ─────────────────────────────────────────────── */

/** 看板卡片视图：元数据 + 由正文派生的摘要与字数（派生字段不落盘、不进 `ArticleMeta`）。 */
export interface ArticleListItem extends ArticleMeta {
  excerpt: string
  wordCount: number
}

/** 工作区加载结果：正文与截断标记透传给编辑区。 */
interface LoadedArticle {
  meta: ArticleMeta
  markdown: string
  truncated: boolean
}

/** 导入源（由调用方读文件，数据层不耦合浏览器 `File`）。 */
interface ImportFile {
  name: string
  text: string
}

interface ImportResult {
  ok: number
  failed: number
}

/** `updateMeta` 只接受模板 / 密度：标题变更涉及工作区名，走 `renameArticle`。 */
type ArticleMetaPatch = Partial<Pick<ArticleMeta, 'templateId' | 'density'>>

interface DeleteArticleResult {
  /** 删除已成功但部分会话清理失败的数量（> 0 时提示但文章已移除）。 */
  failedSessions: number
}

/** 保存状态机对外接口（`WritingWorkspace` 使用）。 */
interface ArticleSaver {
  /** 正文变更：标记 dirty 并启动 800ms 防抖自动保存。 */
  markDirty(content: string): void
  /** ⌘S / 离开前立即保存：取消防抖并等待在飞请求与补跑全部落定；失败返回 false。 */
  flush(): Promise<boolean>
  getState(): SaveState
  subscribe(listener: (state: SaveState) => void): () => void
  dispose(): void
}

/* ── 内存缓存（看板列表与当前文章） ─────────────────────── */

const articleCache = new Map<string, ArticleListItem>()

function pickMeta(item: ArticleListItem): ArticleMeta {
  return {
    id: item.id,
    title: item.title,
    templateId: item.templateId,
    density: item.density,
    createdAt: item.createdAt,
    updatedAt: item.updatedAt,
  }
}

function cacheMeta(meta: ArticleMeta, markdown?: string): void {
  const cached = articleCache.get(meta.id)
  articleCache.set(meta.id, {
    ...meta,
    excerpt: markdown === undefined ? (cached?.excerpt ?? '') : excerptOf(markdown),
    wordCount: markdown === undefined ? (cached?.wordCount ?? 0) : wordCount(markdown),
  })
}

/* ── article.json 解析 / 写入 ──────────────────────────── */

function fallbackMeta(id: string, title: string): ArticleMeta {
  return {
    id,
    title: title.trim() || FALLBACK_TITLE,
    templateId: DEFAULT_TEMPLATE_ID,
    density: DEFAULT_DENSITY,
    createdAt: '',
    updatedAt: '',
  }
}

function isDensity(value: unknown): value is Density {
  return value === 'compact' || value === 'standard' || value === 'relaxed'
}

/**
 * 读取容错：字段缺失 / 非法 / JSON 损坏一律回落缺省值，不阻塞看板。
 * `fallbackTitle` 为空串时返回空标题，交由调用方用工作区名兜底。
 */
function parseArticleMeta(raw: string, id: string, fallbackTitle: string): ArticleMeta {
  let data: unknown
  try {
    data = JSON.parse(raw)
  } catch {
    data = null
  }
  const record =
    data && typeof data === 'object' ? (data as Record<string, unknown>) : {}
  return {
    id,
    title:
      typeof record.title === 'string' && record.title.trim()
        ? record.title
        : fallbackTitle,
    templateId:
      typeof record.templateId === 'string' && record.templateId
        ? record.templateId
        : DEFAULT_TEMPLATE_ID,
    density: isDensity(record.density) ? record.density : DEFAULT_DENSITY,
    createdAt: typeof record.createdAt === 'string' ? record.createdAt : '',
    updatedAt: typeof record.updatedAt === 'string' ? record.updatedAt : '',
  }
}

function serializeMeta(meta: ArticleMeta): string {
  return JSON.stringify(meta, null, 2)
}

/** `write_text` 成功返回 `{ok:true}`；显式校验 `ok === false`，避免静默丢数据。 */
function assertWriteOk(result: { ok: boolean }, message = '保存失败，请重试'): void {
  if (!result.ok) throw new ApiError(500, result, message)
}

/** 读 `article.json` 原始文本：404（文件缺失）返回 null，其它异常向上抛出。 */
async function readMetaText(id: string): Promise<string | null> {
  try {
    return (await readTextFile(id, ARTICLE_META_FILE)).text
  } catch (error) {
    if (error instanceof ApiError && error.status === 404) return null
    throw error
  }
}

async function resolveWorkspaceName(id: string): Promise<string> {
  try {
    const list = await listWorkspaces()
    return list.find((workspace) => workspace.id === id)?.name ?? id
  } catch {
    return id
  }
}

/** 取当前元数据：优先内存缓存，其次服务端；`article.json` 缺失时用工作区名兜底。 */
async function ensureMeta(id: string): Promise<ArticleMeta> {
  const cached = articleCache.get(id)
  if (cached) return pickMeta(cached)
  const raw = await readMetaText(id)
  if (raw !== null) {
    const parsed = parseArticleMeta(raw, id, '')
    if (parsed.title) return parsed
  }
  return fallbackMeta(id, await resolveWorkspaceName(id))
}

/* ── 列表 / 加载 ───────────────────────────────────────── */

async function mapWithConcurrency<T, R>(
  items: T[],
  limit: number,
  worker: (item: T) => Promise<R>,
): Promise<R[]> {
  const results = new Array<R>(items.length)
  let cursor = 0
  const runnerCount = Math.min(limit, items.length)
  const runners = Array.from({ length: runnerCount }, async () => {
    while (cursor < items.length) {
      const index = cursor++
      results[index] = await worker(items[index])
    }
  })
  await Promise.all(runners)
  return results
}

interface ListReadResult {
  item: ArticleListItem
  /** 仅当元数据与正文均成功读取（或确认 404 兜底）时为 true，可用于回填缓存。 */
  fresh: boolean
}

async function readListItem(workspace: WorkspaceItem): Promise<ListReadResult> {
  const cached = articleCache.get(workspace.id)
  try {
    const raw = await readMetaText(workspace.id)
    const meta =
      raw === null
        ? fallbackMeta(workspace.id, workspace.name)
        : parseArticleMeta(raw, workspace.id, workspace.name || FALLBACK_TITLE)
    let markdown = ''
    try {
      markdown = (await readTextFile(workspace.id, ARTICLE_MARKDOWN_FILE)).text
    } catch (error) {
      if (!(error instanceof ApiError && error.status === 404)) throw error
    }
    return {
      item: { ...meta, excerpt: excerptOf(markdown), wordCount: wordCount(markdown) },
      fresh: true,
    }
  } catch {
    // 单个工作区读失败不拖垮看板：有缓存用缓存，否则按 §3.1 兜底（空摘要、0 字）；
    // 且不把降级结果写回缓存，避免临时故障被固化。
    if (cached) return { item: cached, fresh: false }
    return {
      item: { ...fallbackMeta(workspace.id, workspace.name), excerpt: '', wordCount: 0 },
      fresh: false,
    }
  }
}

/** 看板列表：仅 `article-<8hex>` 工作区，并发 ≤6 读元数据与正文，按 `updatedAt` 降序。 */
export async function listArticles(): Promise<ArticleListItem[]> {
  const workspaces = await listWorkspaces()
  const articles = workspaces.filter((workspace) => isArticleId(workspace.id))
  const results = await mapWithConcurrency(articles, LIST_CONCURRENCY, readListItem)
  const liveIds = new Set(articles.map((workspace) => workspace.id))
  for (const id of Array.from(articleCache.keys())) {
    if (!liveIds.has(id)) articleCache.delete(id)
  }
  for (const result of results) {
    if (result.fresh) articleCache.set(result.item.id, result.item)
  }
  return results
    .map((result) => result.item)
    .sort((a, b) => (a.updatedAt < b.updatedAt ? 1 : a.updatedAt > b.updatedAt ? -1 : 0))
}

/** 加载单篇文章：`article.json` 缺失容错，`article.md` 缺失视作空正文，`truncated` 透传。 */
export async function loadArticle(id: string): Promise<LoadedArticle> {
  const raw = await readMetaText(id)
  let meta = raw === null ? null : parseArticleMeta(raw, id, '')
  if (!meta || !meta.title) meta = fallbackMeta(id, await resolveWorkspaceName(id))
  let markdown = ''
  let truncated = false
  try {
    const res = await readTextFile(id, ARTICLE_MARKDOWN_FILE)
    markdown = res.text
    truncated = res.truncated
  } catch (error) {
    if (!(error instanceof ApiError && error.status === 404)) throw error
  }
  articleCache.set(id, { ...meta, excerpt: excerptOf(markdown), wordCount: wordCount(markdown) })
  return { meta, markdown, truncated }
}

/* ── 创建 / 导入 / 重命名 / 更新元数据 / 删除 ───────────── */

function randomArticleId(): string {
  const bytes = new Uint8Array(4)
  crypto.getRandomValues(bytes)
  return 'article-' + Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('')
}

/** 建工作区（409 换 id 重试）→ 写 `article.json` 与 `article.md`；写失败回滚删除工作区。 */
async function createArticleInternal(
  title: string,
  templateId: string,
  markdown: string,
): Promise<ArticleMeta> {
  const workspaceName = sanitizeWorkspaceName(title)
  let createdId: string | null = null
  for (let attempt = 0; ; attempt++) {
    const id = randomArticleId()
    try {
      await createWorkspace({ id, name: workspaceName })
      createdId = id
      break
    } catch (error) {
      const conflict = error instanceof ApiError && error.status === 409
      if (conflict && attempt < MAX_ID_RETRIES) continue
      if (conflict) throw new ApiError(409, error.detail, '创建失败，请重试')
      throw error
    }
  }
  const now = new Date().toISOString()
  const meta: ArticleMeta = {
    id: createdId,
    title,
    templateId,
    density: DEFAULT_DENSITY,
    createdAt: now,
    updatedAt: now,
  }
  try {
    assertWriteOk(await writeTextFile(createdId, ARTICLE_META_FILE, serializeMeta(meta)), '创建失败，请重试')
    assertWriteOk(await writeTextFile(createdId, ARTICLE_MARKDOWN_FILE, markdown), '创建失败，请重试')
  } catch {
    await deleteWorkspace(createdId).catch(() => undefined)
    throw new ApiError(500, null, '创建失败，请重试')
  }
  cacheMeta(meta, markdown)
  return meta
}

/** 新建文章：初始正文 `# <title>\n\n`，`density` 固定 `standard`。 */
export async function createArticle(
  title: string,
  templateId = DEFAULT_TEMPLATE_ID,
): Promise<ArticleMeta> {
  const cleanTitle = title.trim() || FALLBACK_TITLE
  return createArticleInternal(cleanTitle, templateId, `# ${cleanTitle}\n\n`)
}

/** 导入标题：首个 H1 文本，否则文件名去 `.md/.markdown/.txt` 扩展名。 */
function titleFromImport(file: ImportFile): string {
  const match = file.text.match(/^#\s+(.+)$/m)
  if (match) return match[1].trim()
  const base = file.name.replace(/\.(md|markdown|txt)$/i, '').trim()
  return base || FALLBACK_TITLE
}

/** 逐文件顺序导入：单文件失败不阻塞其余文件，返回成功 / 失败计数。 */
export async function importMarkdown(files: ImportFile[]): Promise<ImportResult> {
  let ok = 0
  let failed = 0
  for (const file of files) {
    const title = titleFromImport(file)
    const markdown = file.text || `# ${title}\n\n`
    try {
      await createArticleInternal(title, DEFAULT_TEMPLATE_ID, markdown)
      ok++
    } catch {
      failed++
    }
  }
  return { ok, failed }
}

/**
 * 重命名文章：空标题保留旧标题；净化后无白名单字符则保留旧工作区名（只写完整标题到 `article.json`）。
 */
export async function renameArticle(id: string, title: string): Promise<ArticleMeta> {
  const current = await ensureMeta(id)
  const trimmed = title.trim()
  if (!trimmed) return current
  const next: ArticleMeta = {
    ...current,
    title: trimmed,
    updatedAt: new Date().toISOString(),
  }
  if (hasAllowedNameChars(trimmed)) {
    await renameWorkspace(id, sanitizeWorkspaceName(trimmed))
  }
  assertWriteOk(await writeTextFile(id, ARTICLE_META_FILE, serializeMeta(next)))
  cacheMeta(next)
  return next
}

/** 切换模板 / 密度：只写 `article.json`，不碰 `article.md`。 */
export async function updateMeta(id: string, patch: ArticleMetaPatch): Promise<ArticleMeta> {
  const current = await ensureMeta(id)
  const next: ArticleMeta = {
    ...current,
    templateId: patch.templateId ?? current.templateId,
    density: patch.density ?? current.density,
    updatedAt: new Date().toISOString(),
  }
  assertWriteOk(await writeTextFile(id, ARTICLE_META_FILE, serializeMeta(next)))
  cacheMeta(next)
  return next
}

/**
 * 删除文章（= 删工作区）：409 → 运行中会话提示；HTTP 200 但 `ok:false` → 删除失败；
 * `failed_sessions > 0` → 已删除但部分会话清理失败（通过返回值告知调用方）。
 */
export async function deleteArticle(id: string): Promise<DeleteArticleResult> {
  let res: DeleteWorkspaceResponse
  try {
    res = await deleteWorkspace(id)
  } catch (error) {
    if (error instanceof ApiError && error.status === 409) {
      throw new ApiError(409, error.detail, '该文章有运行中的会话，请先结束会话')
    }
    throw error
  }
  if (!res.ok) throw new ApiError(500, res, '删除失败，请重试')
  articleCache.delete(id)
  if (readWritingCoord() === id) clearWritingCoord()
  return { failedSessions: res.failed_sessions ?? 0 }
}

/* ── 保存状态机 ────────────────────────────────────────── */

/**
 * 保存状态机：
 *   - 状态 `saved / dirty / saving / error`；
 *   - 正文变更后防抖 800ms 自动保存；`flush()` 取消防抖并立即触发；
 *   - 串行队列：同一时刻仅一个保存在飞，期间的新变更合并为最新内容补跑一次；
 *   - 写入顺序：先 `article.md`，成功后写 `article.json` 刷新 `updatedAt`；
 *   - 任一步失败 → `error`，保留 pending 内容（下次 `markDirty` / `flush` 重试），不丢编辑内容。
 */
export function createArticleSaver(articleId: string): ArticleSaver {
  let state: SaveState = 'saved'
  let timer: ReturnType<typeof setTimeout> | null = null
  let pending: string | null = null
  let active: Promise<boolean> | null = null
  let disposed = false
  const listeners = new Set<(next: SaveState) => void>()

  function setState(next: SaveState): void {
    if (state === next) return
    state = next
    for (const listener of listeners) listener(next)
  }

  function clearTimer(): void {
    if (timer !== null) {
      clearTimeout(timer)
      timer = null
    }
  }

  async function drain(): Promise<boolean> {
    while (pending !== null) {
      const content = pending
      setState('saving')
      try {
        assertWriteOk(await writeTextFile(articleId, ARTICLE_MARKDOWN_FILE, content))
        const base = await ensureMeta(articleId)
        const nextMeta: ArticleMeta = { ...base, updatedAt: new Date().toISOString() }
        assertWriteOk(await writeTextFile(articleId, ARTICLE_META_FILE, serializeMeta(nextMeta)))
        articleCache.set(articleId, {
          ...nextMeta,
          excerpt: excerptOf(content),
          wordCount: wordCount(content),
        })
        if (pending === content) pending = null
      } catch {
        setState('error')
        return false
      }
    }
    clearTimer()
    setState('saved')
    return true
  }

  function startDrain(): Promise<boolean> {
    if (!active) {
      active = drain().finally(() => {
        active = null
      })
    }
    return active
  }

  return {
    markDirty(content: string): void {
      if (disposed) return
      pending = content
      if (state !== 'saving') setState('dirty')
      clearTimer()
      timer = setTimeout(() => {
        timer = null
        if (!disposed) void startDrain()
      }, AUTOSAVE_DELAY_MS)
    },

    async flush(): Promise<boolean> {
      clearTimer()
      if (disposed) return false
      for (;;) {
        if (active) {
          const ok = await active
          if (pending === null) return ok
          if (!ok) return false
          continue
        }
        if (pending === null) return true
        const ok = await startDrain()
        if (pending === null) return ok
        if (!ok) return false
      }
    },

    getState(): SaveState {
      return state
    },

    subscribe(listener: (next: SaveState) => void): () => void {
      listeners.add(listener)
      return () => {
        listeners.delete(listener)
      }
    },

    dispose(): void {
      disposed = true
      clearTimer()
      listeners.clear()
    },
  }
}
