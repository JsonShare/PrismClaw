/**
 * 文章数据层 —— 一篇文章 = 一个核心工作区 `article-<8hex>`。
 *
 * 持久化渠道（本域无自有后端）：
 *   - `workbench-data.json` 工作台元数据信封（经核心受控通道 `PUT/GET /api/workspaces/{id}/workbench-meta`）
 *   - `article.md`          正文唯一权威（经核心 `/api/files/*`）
 *
 * 存量 `article.json` 由后台惰性迁移（`migrateLegacyArticles`）转成信封，迁移成功即删；
 * 信封存在即权威，`corrupt` 不回退旧文件，`future` 只读提示。
 *
 * 对外只暴露领域操作（列表 / 加载 / 创建 / 重命名 / 删除 / 导入 / 更新元数据 / 保存状态机），
 * 不向调用方泄漏缓存与串行队列细节；协议异常统一归一为带中文文案的 `ApiError`。
 */

import { ENVELOPE_SCHEMA_VERSION } from '@/lib/workbenchEnvelope'
import type { WorkbenchEnvelope } from '@/lib/workbenchEnvelope'
import {
  ApiError,
  createWorkspace,
  deleteWorkspace,
  deleteWorkspacePath,
  getWorkbenchMeta,
  listWorkbenchMeta,
  listWorkspaces,
  putWorkbenchMeta,
  readTextFile,
  renameWorkspace,
  writeTextFile,
} from '../api/client'
import type {
  ArticleData,
  ArticleMeta,
  DeleteWorkspaceResponse,
  Density,
  SaveState,
  WorkbenchMetaListItem,
  WorkspaceItem,
} from '../types/writing'
import { clearWritingCoord, isArticleId, readWritingCoord } from '../pages/writing/writingDeepLink'
import {
  FALLBACK_TITLE,
  compareUpdatedAtDesc,
  excerptOf,
  hasAllowedNameChars,
  normalizeEnvelopeName,
  sanitizeWorkspaceName,
  wordCount,
} from './articleMeta'

const DOMAIN = 'personal'
const ARTICLE_MARKDOWN_FILE = 'article.md'
/** 存量元数据文件：仅迁移时读取，迁移成功即删。 */
const LEGACY_META_FILE = 'article.json'
/** 域 `data.schemaVersion` 当前版本；更高版本的信封只读，禁止域写回（设计稿 §4.6）。 */
const ARTICLE_DATA_SCHEMA_VERSION = 1
/** 看板逐篇读正文的并发上限（避免 N+1 并发读打爆工作区接口）。 */
const LIST_CONCURRENCY = 6
/** 列表端点单页上限（与核心 `limit` 上限一致）。 */
const LIST_LIMIT = 1000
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
  /** future / corrupt / 高域版本条目为只读，看板隐藏重命名等写入口。 */
  readOnly?: boolean
}

/** 工作区加载结果：正文与截断标记透传给编辑区；只读态（future / 域数据版本过高）由 UI 禁用写操作。 */
interface LoadedArticle {
  meta: ArticleMeta
  markdown: string
  truncated: boolean
  readOnly: boolean
  /** 只读原因文案；可编辑时为空串。 */
  readOnlyReason: string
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
const envelopeCache = new Map<string, WorkbenchEnvelope<ArticleData>>()
/** 已读到旧 `article.json` 的文章 id：信封写入成功后据此清理旧文件。 */
const legacyIds = new Set<string>()

function cacheMeta(meta: ArticleMeta, markdown?: string, readOnly = false): void {
  const cached = articleCache.get(meta.id)
  articleCache.set(meta.id, {
    ...meta,
    readOnly: readOnly || cached?.readOnly === true,
    excerpt: markdown === undefined ? (cached?.excerpt ?? '') : excerptOf(markdown),
    wordCount: markdown === undefined ? (cached?.wordCount ?? 0) : wordCount(markdown),
  })
}

/* ── 信封映射（ArticleMeta ↔ WorkbenchEnvelope<ArticleData>） ── */

function isDensity(value: unknown): value is Density {
  return value === 'compact' || value === 'standard' || value === 'relaxed'
}

/**
 * 归一化域 `data`：已知字段做类型 / 缺省收敛，未知键原样保留（核心视 `data` 为不透明 dict，
 * 域写回走浅合并，不能静默丢弃未来字段）。
 */
function normalizeData(raw: unknown): ArticleData {
  const record = raw && typeof raw === 'object' ? { ...(raw as Record<string, unknown>) } : {}
  return {
    ...record,
    schemaVersion:
      typeof record.schemaVersion === 'number' && Number.isInteger(record.schemaVersion)
        ? record.schemaVersion
        : ARTICLE_DATA_SCHEMA_VERSION,
    templateId:
      typeof record.templateId === 'string' && record.templateId
        ? record.templateId
        : DEFAULT_TEMPLATE_ID,
    density: isDensity(record.density) ? record.density : DEFAULT_DENSITY,
  }
}

/** 域数据版本高于本客户端可处理版本（缺失 / 非法按当前版本处理）。 */
function dataVersionIsFuture(data: unknown): boolean {
  if (!data || typeof data !== 'object') return false
  const version = (data as Record<string, unknown>).schemaVersion
  return (
    typeof version === 'number' &&
    Number.isInteger(version) &&
    version > ARTICLE_DATA_SCHEMA_VERSION
  )
}

/** 写前守卫：future 信封版本由 `ensureEnvelope` 拦截；这里拦截域 `data.schemaVersion` 过高。 */
function assertEnvelopeWritable(envelope: WorkbenchEnvelope<ArticleData>): void {
  if (dataVersionIsFuture(envelope.data)) {
    throw new ApiError(409, null, '文章数据版本过高，请升级客户端后再编辑')
  }
}

function metaFromEnvelope(envelope: WorkbenchEnvelope<ArticleData>): ArticleMeta {
  const data = normalizeData(envelope.data)
  return {
    id: envelope.id,
    title: envelope.name,
    templateId: data.templateId,
    density: data.density,
    createdAt: envelope.createdAt,
    updatedAt: envelope.updatedAt,
  }
}

/**
 * future 信封不走 pydantic / TS 契约（原始内容可能来自更新版本），用最宽松的逐字段读取
 * 组装只读视图；任何字段缺失 / 类型错误都回落缺省，绝不抛错导致只读内容不可见。
 */
function metaFromRaw(raw: Record<string, unknown>, id: string): ArticleMeta {
  const data =
    raw.data && typeof raw.data === 'object' ? (raw.data as Record<string, unknown>) : {}
  return {
    id,
    title:
      typeof raw.name === 'string' && raw.name.trim() ? raw.name : FALLBACK_TITLE,
    templateId:
      typeof data.templateId === 'string' && data.templateId
        ? data.templateId
        : DEFAULT_TEMPLATE_ID,
    density: isDensity(data.density) ? data.density : DEFAULT_DENSITY,
    createdAt: typeof raw.createdAt === 'string' ? raw.createdAt : '',
    updatedAt: typeof raw.updatedAt === 'string' ? raw.updatedAt : '',
  }
}

function fallbackEnvelope(id: string, title: string): WorkbenchEnvelope<ArticleData> {
  return {
    schemaVersion: ENVELOPE_SCHEMA_VERSION,
    id,
    domain: DOMAIN,
    name: normalizeEnvelopeName(title),
    status: 'active',
    owner: '',
    createdAt: '',
    updatedAt: '',
    archivedAt: null,
    data: {
      schemaVersion: ARTICLE_DATA_SCHEMA_VERSION,
      templateId: DEFAULT_TEMPLATE_ID,
      density: DEFAULT_DENSITY,
    },
  }
}

/** 旧 `article.json` → 信封（字段缺失 / 非法 / JSON 损坏一律回落缺省值）。 */
function parseLegacyEnvelope(
  raw: string,
  id: string,
  fallbackTitle: string,
): WorkbenchEnvelope<ArticleData> {
  let data: unknown
  try {
    data = JSON.parse(raw)
  } catch {
    data = null
  }
  const record = data && typeof data === 'object' ? (data as Record<string, unknown>) : {}
  // 旧标题可能超长 / 含控制字符：统一走信封名校验收口，避免迁移 PUT 被核心 400 后无限重试。
  const title =
    typeof record.title === 'string' && record.title.trim() ? record.title : fallbackTitle
  return {
    schemaVersion: ENVELOPE_SCHEMA_VERSION,
    id,
    domain: DOMAIN,
    name: normalizeEnvelopeName(title),
    status: 'active',
    owner: '',
    createdAt: typeof record.createdAt === 'string' ? record.createdAt : '',
    updatedAt: typeof record.updatedAt === 'string' ? record.updatedAt : '',
    archivedAt: null,
    data: {
      schemaVersion: ARTICLE_DATA_SCHEMA_VERSION,
      templateId:
        typeof record.templateId === 'string' && record.templateId
          ? record.templateId
          : DEFAULT_TEMPLATE_ID,
      density: isDensity(record.density) ? record.density : DEFAULT_DENSITY,
    },
  }
}

/** `write_text` 成功返回 `{ok:true}`；显式校验 `ok === false`，避免静默丢数据。 */
function assertWriteOk(result: { ok: boolean }, message = '保存失败，请重试'): void {
  if (!result.ok) throw new ApiError(500, result, message)
}

/** 读旧 `article.json` 组装信封：404（无旧文件）返回 null，其它异常向上抛出。 */
async function readLegacyEnvelope(
  id: string,
  workspaceName: string,
): Promise<WorkbenchEnvelope<ArticleData> | null> {
  let raw: string
  try {
    raw = (await readTextFile(id, LEGACY_META_FILE)).text
  } catch (error) {
    if (error instanceof ApiError && error.status === 404) return null
    throw error
  }
  legacyIds.add(id)
  return parseLegacyEnvelope(raw, id, workspaceName)
}

async function resolveWorkspaceName(id: string): Promise<string> {
  try {
    const list = await listWorkspaces()
    return list.find((workspace) => workspace.id === id)?.name ?? id
  } catch {
    return id
  }
}

/* ── 写入串行队列（同一文章的信封 / 正文 / 删除互斥） ──────── */

const writeQueues = new Map<string, Promise<void>>()
/**
 * 已删除文章的墓碑：删除入队成功后，队列中残留 / 迟到的写任务（如卸载时的 flush）一律 no-op，
 * 避免「删除后仍 PUT 信封 / 正文」。id 为一次性随机值，墓碑随会话生命周期保留，量级 = 删除次数。
 */
const tombstones = new Set<string>()

function enqueueWrite<T>(id: string, task: () => Promise<T>): Promise<T> {
  const prev = writeQueues.get(id) ?? Promise.resolve()
  const guarded = async (): Promise<T> => {
    if (tombstones.has(id)) throw new ApiError(410, null, '文章已删除')
    return task()
  }
  const run = prev.then(guarded, guarded)
  const tail = run.then(
    () => undefined,
    () => undefined,
  )
  writeQueues.set(id, tail)
  void tail.then(() => {
    if (writeQueues.get(id) === tail) writeQueues.delete(id)
  })
  return run
}

/** 写信封（受控通道）并刷新缓存；若该文章来自旧 `article.json`，成功后删除旧文件（迁移成功即删）。 */
async function putEnvelope(
  id: string,
  envelope: WorkbenchEnvelope<ArticleData>,
): Promise<WorkbenchEnvelope<ArticleData>> {
  const saved = await putWorkbenchMeta(id, envelope)
  envelopeCache.set(id, saved)
  if (legacyIds.delete(id)) {
    // 删除失败不回滚迁移（信封已是权威，下次不会再读旧文件），但必须可观测，不能静默吞掉。
    try {
      await deleteWorkspacePath(id, LEGACY_META_FILE)
    } catch (error) {
      console.warn(`[personal] 文章 ${id} 迁移后删除 ${LEGACY_META_FILE} 失败，残留文件不影响使用`, error)
    }
  }
  return saved
}

/**
 * GET 为 `missing` 后的统一兜底解析（列表 / 加载 / 保存共用，消除重复四态分支）：
 * 1. 读存量 `article.json`；
 * 2. 旧文件也不存在时重查一次服务端——可能正撞上后台迁移「PUT 信封成功 → 删除 article.json」，
 *    此时第一次 GET 拿到 `missing`、旧文件已删，重查应拿到 `ok`，绝不能用合成兜底覆盖真实信封；
 * 3. 都没有才是真正的空壳工作区（新建中信箱尚未写入 / 历史孤儿），返回 `empty` 由调用方合成。
 */
async function resolveMissingEnvelope(
  id: string,
  workspaceName: string,
): Promise<
  | { kind: 'legacy'; envelope: WorkbenchEnvelope<ArticleData> }
  | { kind: 'server'; envelope: WorkbenchEnvelope<ArticleData> }
  | { kind: 'empty' }
> {
  const legacy = await readLegacyEnvelope(id, workspaceName)
  if (legacy) return { kind: 'legacy', envelope: legacy }
  const recheck = await getWorkbenchMeta(id)
  if (recheck.status === 'ok' && recheck.envelope) {
    envelopeCache.set(id, recheck.envelope)
    return { kind: 'server', envelope: recheck.envelope }
  }
  return { kind: 'empty' }
}

/**
 * 取当前可写信封：缓存 → 服务端四态 → 旧 `article.json` → 合成兜底。
 * 合成兜底**不写入缓存**：它只用于本次 PUT 修复空壳，缓存它会在迁移竞态下覆盖服务端真实信封。
 */
async function ensureEnvelope(id: string): Promise<WorkbenchEnvelope<ArticleData>> {
  const cached = envelopeCache.get(id)
  if (cached) {
    assertEnvelopeWritable(cached)
    return cached
  }
  const res = await getWorkbenchMeta(id)
  if (res.status === 'ok' && res.envelope) {
    assertEnvelopeWritable(res.envelope)
    envelopeCache.set(id, res.envelope)
    return res.envelope
  }
  if (res.status === 'corrupt') throw new ApiError(500, null, '元数据损坏，无法保存')
  if (res.status === 'future') {
    throw new ApiError(409, null, '工作台元数据版本过高，请升级客户端后再编辑')
  }
  const workspaceName = await resolveWorkspaceName(id)
  const resolution = await resolveMissingEnvelope(id, workspaceName)
  if (resolution.kind === 'empty') return fallbackEnvelope(id, workspaceName)
  assertEnvelopeWritable(resolution.envelope)
  envelopeCache.set(id, resolution.envelope)
  return resolution.envelope
}

/* ── 存量迁移（后台惰性，成功即删 article.json） ─────────── */

let migrationPromise: Promise<void> | null = null

/**
 * 后台迁移：`article-*` 工作区中尚未出现在信封列表里的条目，确认信封 `missing` 后读旧
 * `article.json` 组装信封并 `PUT`（首次写入即绑定 domain），成功后删除旧文件。
 * 不阻塞调用方；单条失败不影响其他条目，下次 `listArticles` 重试失败条目。
 */
function migrateLegacyArticles(workspaces: WorkspaceItem[], listedIds: Set<string>): void {
  if (migrationPromise) return
  const candidates = workspaces.filter(
    (workspace) => isArticleId(workspace.id) && !listedIds.has(workspace.id),
  )
  if (candidates.length === 0) return
  migrationPromise = mapWithConcurrency(candidates, LIST_CONCURRENCY, async (workspace) => {
    try {
      await enqueueWrite(workspace.id, async () => {
        const res = await getWorkbenchMeta(workspace.id)
        if (res.status !== 'missing') return
        const legacy = await readLegacyEnvelope(workspace.id, workspace.name)
        if (!legacy) return
        await putEnvelope(workspace.id, legacy)
      })
    } catch (error) {
      // 单条失败不影响其他条目，下次 listArticles 重试；但必须留日志，避免持续性 400 无人察觉。
      console.warn(`[personal] 存量文章 ${workspace.id} 迁移失败，将在下次列表加载时重试`, error)
    }
  })
    .then(() => undefined)
    .catch(() => undefined)
    .finally(() => {
      migrationPromise = null
    })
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

function metaFromListItem(item: WorkbenchMetaListItem): ArticleMeta {
  const data = normalizeData(item.data)
  return {
    id: item.id,
    title: item.name ?? FALLBACK_TITLE,
    templateId: data.templateId,
    density: data.density,
    createdAt: item.createdAt ?? '',
    updatedAt: item.updatedAt ?? '',
  }
}

function corruptItem(workspace: WorkspaceItem): ArticleListItem {
  return {
    id: workspace.id,
    title: workspace.name || FALLBACK_TITLE,
    templateId: DEFAULT_TEMPLATE_ID,
    density: DEFAULT_DENSITY,
    createdAt: '',
    updatedAt: '',
    excerpt: '元数据损坏，无法读取文章信息',
    wordCount: 0,
    readOnly: true,
  }
}

function futureItem(workspace: WorkspaceItem, listed?: WorkbenchMetaListItem): ArticleListItem {
  return {
    id: workspace.id,
    title: listed?.name || workspace.name || FALLBACK_TITLE,
    templateId: DEFAULT_TEMPLATE_ID,
    density: DEFAULT_DENSITY,
    createdAt: listed?.createdAt ?? '',
    updatedAt: listed?.updatedAt ?? '',
    excerpt: '元数据版本过高，请升级客户端后查看',
    wordCount: 0,
    readOnly: true,
  }
}

/** 列表条目是否应只读展示：核心标记 future，或域 `data.schemaVersion` 高于本端。 */
function listedIsReadOnly(listed: WorkbenchMetaListItem): boolean {
  return listed.readOnly || dataVersionIsFuture(listed.data)
}

async function readListItem(
  workspace: WorkspaceItem,
  listed?: WorkbenchMetaListItem,
): Promise<ListReadResult> {
  const cached = articleCache.get(workspace.id)
  // meta 在正文读取之前解析成功就必须保留：正文临时读失败只降级摘要，不能把标题 / 模板 / 密度也冲掉。
  let meta: ArticleMeta | null = null
  try {
    if (listed) {
      if (listed.corrupt) return { item: corruptItem(workspace), fresh: false }
      if (listedIsReadOnly(listed)) return { item: futureItem(workspace, listed), fresh: false }
      meta = metaFromListItem(listed)
    } else {
      const res = await getWorkbenchMeta(workspace.id)
      if (res.status === 'corrupt') return { item: corruptItem(workspace), fresh: false }
      if (res.status === 'future') return { item: futureItem(workspace), fresh: false }
      if (res.status === 'ok' && res.envelope) {
        if (dataVersionIsFuture(res.envelope.data)) {
          return { item: futureItem(workspace), fresh: false }
        }
        envelopeCache.set(workspace.id, res.envelope)
        meta = metaFromEnvelope(res.envelope)
      } else {
        const resolution = await resolveMissingEnvelope(workspace.id, workspace.name)
        if (resolution.kind === 'empty') {
          meta = metaFromEnvelope(fallbackEnvelope(workspace.id, workspace.name))
        } else {
          if (dataVersionIsFuture(resolution.envelope.data)) {
            return { item: futureItem(workspace), fresh: false }
          }
          envelopeCache.set(workspace.id, resolution.envelope)
          meta = metaFromEnvelope(resolution.envelope)
        }
      }
    }

    // 四态分支要么提前 return（corrupt/future），要么必须给 meta 赋值；
    // 显式收口 null 不变量，避免下方 `{...meta}` 依赖隐式控制流。
    if (!meta) throw new Error(`readListItem: 元数据未解析：${workspace.id}`)

    let markdown = ''
    let markdownReady = true
    try {
      markdown = (await readTextFile(workspace.id, ARTICLE_MARKDOWN_FILE)).text
    } catch (error) {
      // 404 = 空正文（新建尚未写入 / 历史异常），按空串正常展示；其它错误是正文通道故障。
      if (!(error instanceof ApiError && error.status === 404)) markdownReady = false
    }
    if (!markdownReady) {
      // 元数据可信、正文暂不可读：保留刚读到的 meta，摘要沿用缓存（无缓存则空 / 0），且不回填缓存。
      return {
        item: { ...meta, excerpt: cached?.excerpt ?? '', wordCount: cached?.wordCount ?? 0 },
        fresh: false,
      }
    }
    return {
      item: { ...meta, excerpt: excerptOf(markdown), wordCount: wordCount(markdown) },
      fresh: true,
    }
  } catch {
    // 元数据通道本身失败（GET / 旧文件 / 工作区列表）：有缓存用缓存，否则用已解析 meta 或兜底；
    // 降级结果不写回缓存，避免一次临时故障被固化。
    if (cached) return { item: cached, fresh: false }
    const fallbackMeta =
      meta ?? metaFromEnvelope(fallbackEnvelope(workspace.id, workspace.name))
    return {
      item: { ...fallbackMeta, excerpt: '', wordCount: 0 },
      fresh: false,
    }
  }
}

/**
 * 拉全量信封摘要：单页上限 1000，按 `total` 循环翻页，避免 >1000 篇时 listedIds 不全
 * 导致已迁移文章被误判为迁移候选（worker 内虽有 GET 兜底，但会产生无谓请求与竞态窗口）。
 */
async function listAllWorkbenchMeta(): Promise<WorkbenchMetaListItem[]> {
  const items: WorkbenchMetaListItem[] = []
  let offset = 0
  for (;;) {
    const page = await listWorkbenchMeta({ domain: DOMAIN, limit: LIST_LIMIT, offset })
    items.push(...page.items)
    offset += page.items.length
    if (page.items.length === 0 || offset >= page.total) break
  }
  return items
}

/** 看板列表：全量信封摘要 + 工作区列表合并未迁移项，并发 ≤6 读正文，按 `updatedAt` 解析时间降序。 */
export async function listArticles(): Promise<ArticleListItem[]> {
  const [metaItems, workspaces] = await Promise.all([
    listAllWorkbenchMeta(),
    listWorkspaces(),
  ])
  const listedById = new Map(metaItems.map((item) => [item.id, item]))
  // 后台迁移不阻塞首屏；listedIds 已全量，候选只可能是真正的「有工作区、无信封」存量。
  migrateLegacyArticles(workspaces, new Set(listedById.keys()))
  const articles = workspaces.filter((workspace) => isArticleId(workspace.id))
  const results = await mapWithConcurrency(articles, LIST_CONCURRENCY, (workspace) =>
    readListItem(workspace, listedById.get(workspace.id)),
  )
  const liveIds = new Set(articles.map((workspace) => workspace.id))
  for (const id of Array.from(articleCache.keys())) {
    if (!liveIds.has(id)) articleCache.delete(id)
  }
  for (const id of Array.from(envelopeCache.keys())) {
    if (!liveIds.has(id)) envelopeCache.delete(id)
  }
  for (const result of results) {
    if (result.fresh) articleCache.set(result.item.id, result.item)
  }
  return results.map((result) => result.item).sort(compareUpdatedAtDesc)
}

/**
 * 加载单篇文章（打开写作页）：
 * - `ok` 且域数据版本可处理 → 可编辑；`ok` 但 `data.schemaVersion` 过高 → 只读；
 * - `future`（信封版本更高）→ 用原始内容组装只读视图 + 升级提示，正文仍可读，绝不走错误页（设计 §4.3/§5.1）；
 * - `corrupt` → 元数据不可信，显式错误页（不回退 article.json）；
 * - `missing` → 未迁移存量（article.json）或空壳工作区，按统一兜底解析；
 * - `article.md` 缺失视作空正文，`truncated` 透传。
 */
export async function loadArticle(id: string): Promise<LoadedArticle> {
  const res = await getWorkbenchMeta(id)
  let meta: ArticleMeta
  let readOnly = false
  let readOnlyReason = ''

  if (res.status === 'ok' && res.envelope) {
    envelopeCache.set(id, res.envelope)
    meta = metaFromEnvelope(res.envelope)
    if (dataVersionIsFuture(res.envelope.data)) {
      readOnly = true
      readOnlyReason = '文章数据由更新版本创建，请升级客户端后再编辑'
    }
  } else if (res.status === 'corrupt') {
    throw new ApiError(500, null, '元数据损坏，无法加载文章')
  } else if (res.status === 'future') {
    meta = metaFromRaw(res.raw ?? {}, id)
    readOnly = true
    readOnlyReason = '工作台元数据版本过高，请升级客户端后查看'
  } else {
    const workspaceName = await resolveWorkspaceName(id)
    const resolution = await resolveMissingEnvelope(id, workspaceName)
    if (resolution.kind === 'empty') {
      // 合成兜底不进 envelopeCache（见 ensureEnvelope 同源约束），仅用于本次视图。
      meta = metaFromEnvelope(fallbackEnvelope(id, workspaceName))
    } else {
      envelopeCache.set(id, resolution.envelope)
      meta = metaFromEnvelope(resolution.envelope)
    }
  }

  let markdown = ''
  let truncated = false
  try {
    const file = await readTextFile(id, ARTICLE_MARKDOWN_FILE)
    markdown = file.text
    truncated = file.truncated
  } catch (error) {
    if (!(error instanceof ApiError && error.status === 404)) throw error
  }
  cacheMeta(meta, markdown, readOnly)
  return { meta, markdown, truncated, readOnly, readOnlyReason }
}

/* ── 创建 / 导入 / 重命名 / 更新元数据 / 删除 ───────────── */

function randomArticleId(): string {
  const bytes = new Uint8Array(4)
  crypto.getRandomValues(bytes)
  return 'article-' + Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('')
}

/** 建工作区（409 换 id 重试）→ 写信封与 `article.md`；写失败回滚删除工作区。 */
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
      // 极小概率复用了已删除 id（随机碰撞）：新工作区建立即解除墓碑，恢复正常写入。
      tombstones.delete(id)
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
  const envelope: WorkbenchEnvelope<ArticleData> = {
    schemaVersion: ENVELOPE_SCHEMA_VERSION,
    id: createdId,
    domain: DOMAIN,
    name: normalizeEnvelopeName(title),
    status: 'active',
    owner: '',
    createdAt: now,
    updatedAt: now,
    archivedAt: null,
    data: {
      schemaVersion: ARTICLE_DATA_SCHEMA_VERSION,
      templateId,
      density: DEFAULT_DENSITY,
    },
  }
  try {
    const saved = await putEnvelope(createdId, envelope)
    assertWriteOk(
      await writeTextFile(createdId, ARTICLE_MARKDOWN_FILE, markdown),
      '创建失败，请重试',
    )
    const meta = metaFromEnvelope(saved)
    cacheMeta(meta, markdown)
    return meta
  } catch (error) {
    // 补偿回滚：信封 / 正文任一失败都删除刚建的工作区，避免孤儿空壳。
    envelopeCache.delete(createdId)
    try {
      const rollback = await deleteWorkspace(createdId)
      if (!rollback.ok || rollback.failed_sessions > 0) {
        console.warn(`[personal] 创建失败后回滚工作区 ${createdId} 不彻底`, rollback)
      }
    } catch (rollbackError) {
      console.warn(`[personal] 创建失败后回滚工作区 ${createdId} 失败`, rollbackError)
    }
    // 保留核心返回的精确状态 / 文案（400 名字非法、409 冲突等），非协议异常才归一为通用提示。
    if (error instanceof ApiError) throw error
    throw new ApiError(500, null, '创建失败，请重试')
  }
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
 * 重命名文章：空标题保留旧标题；净化后无白名单字符则保留旧工作区名（只写完整标题到信封 `name`）。
 * 核心展示名尽力同步（失败不回滚，下次重命名修正）。
 */
export async function renameArticle(id: string, title: string): Promise<ArticleMeta> {
  const trimmed = title.trim()
  return enqueueWrite(id, async () => {
    const current = await ensureEnvelope(id)
    // 空标题是 UI 取消 / 误清空：保留原标题，不产生一次无意义 PUT。
    if (!trimmed) return metaFromEnvelope(current)
    // 信封 name 走完整校验收口（Cc / 长度）；工作区展示名是更窄的白名单口径，尽力同步、失败不回滚。
    const name = normalizeEnvelopeName(trimmed)
    if (hasAllowedNameChars(name)) {
      await renameWorkspace(id, sanitizeWorkspaceName(name)).catch(() => undefined)
    }
    const saved = await putEnvelope(id, { ...current, name })
    const meta = metaFromEnvelope(saved)
    cacheMeta(meta)
    return meta
  })
}

/** 切换模板 / 密度：只写信封 `data`，不碰 `article.md`；未知 data 字段浅合并保留（m2）。 */
export async function updateMeta(id: string, patch: ArticleMetaPatch): Promise<ArticleMeta> {
  return enqueueWrite(id, async () => {
    const current = await ensureEnvelope(id)
    const data = normalizeData(current.data)
    const nextData: ArticleData = {
      ...data,
      templateId: patch.templateId ?? data.templateId,
      density: patch.density ?? data.density,
    }
    const saved = await putEnvelope(id, { ...current, data: nextData })
    const meta = metaFromEnvelope(saved)
    cacheMeta(meta)
    return meta
  })
}

/**
 * 删除文章（= 删工作区）：409 → 运行中会话提示；HTTP 200 但 `ok:false` → 删除失败；
 * `failed_sessions > 0` → 已删除但部分会话清理失败（通过返回值告知调用方）。
 */
export async function deleteArticle(id: string): Promise<DeleteArticleResult> {
  // 入串行队列：等待该文章在飞 / 排队的自动保存、元数据写落定后再删，杜绝「删后又 PUT」。
  return enqueueWrite(id, async () => {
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
    // 删除成功后立墓碑：迟到的 flush / 写任务在队列入口直接失败，不再访问已删工作区。
    tombstones.add(id)
    articleCache.delete(id)
    envelopeCache.delete(id)
    legacyIds.delete(id)
    if (readWritingCoord() === id) clearWritingCoord()
    return { failedSessions: res.failed_sessions ?? 0 }
  })
}

/* ── 保存状态机 ────────────────────────────────────────── */

/**
 * 保存状态机：
 *   - 状态 `saved / dirty / saving / error`；
 *   - 正文变更后防抖 800ms 自动保存；`flush()` 取消防抖并立即触发（卸载时也调用，做到「卸载即保存」）；
 *   - 串行队列：同一时刻仅一个保存在飞，期间的新变更合并为最新内容补跑一次；
 *   - 写入顺序：先 `article.md`，成功后 `PUT workbench-meta` 刷新 `updatedAt`；
 *   - 任一步失败 → `error`，保留 pending 内容（下次 `markDirty` / `flush` 重试），不丢编辑内容；
 *   - `mdPending` 是待落盘正文的内容代次：在飞写入期间若有新编辑，写入成功后比对代次，
 *     代次已变就不清空，下一轮把新内容写入，杜绝「旧内容写完把新内容脏标记清掉导致跳写」。
 */
export function createArticleSaver(articleId: string): ArticleSaver {
  let state: SaveState = 'saved'
  let timer: ReturnType<typeof setTimeout> | null = null
  /** 最新待保存正文；null 表示没有未保存的正文变更。 */
  let pending: string | null = null
  /** 尚未成功写入 `article.md` 的正文代次；null 表示正文已落盘（重试只需写信封）。 */
  let mdPending: string | null = null
  let active: Promise<boolean> | null = null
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
        await enqueueWrite(articleId, async () => {
          // 先过信封四态 / 域数据版本守卫：future / corrupt / 高版本在写 article.md 之前就中止。
          // /api/files/write_text 通道本身不校验信封状态，顺序不能反，否则只读工作区正文会被穿透改写。
          const current = await ensureEnvelope(articleId)
          if (mdPending !== null) {
            const mdContent = mdPending
            assertWriteOk(await writeTextFile(articleId, ARTICLE_MARKDOWN_FILE, mdContent))
            // 在飞期间若产生新编辑，mdPending 已指向新内容；只有代次未变才确认落盘。
            if (mdPending === mdContent) mdPending = null
          }
          const saved = await putEnvelope(articleId, current)
          cacheMeta(metaFromEnvelope(saved), content)
        })
        if (pending === content) pending = null
      } catch {
        // 墓碑（文章已删）等不可恢复错误也停在 error；卸载场景监听器已清空，不会误提示。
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
      // 真实卸载后 React 不再派发事件，这里无需 disposed 闩锁；dispose() 只拆定时器 / 监听，
      // 不永久停用 saver，以兼容 StrictMode 的 effect setup→cleanup→setup 复用同一实例。
      pending = content
      mdPending = content
      if (state !== 'saving') setState('dirty')
      clearTimer()
      timer = setTimeout(() => {
        timer = null
        void startDrain()
      }, AUTOSAVE_DELAY_MS)
    },

    async flush(): Promise<boolean> {
      clearTimer()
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
      // 只拆定时器与监听器；落盘由卸载 cleanup 中显式 `void flush()` 触发，dispose 不取消在飞写入。
      // 不设永久停用标记：effect 重挂（StrictMode / key 不变的依赖重跑）后同一 saver 仍可继续工作。
      clearTimer()
      listeners.clear()
    },
  }
}
