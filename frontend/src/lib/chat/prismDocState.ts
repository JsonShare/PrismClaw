/** 文档编辑态的单一互斥状态机（§7.1 / P2-01）。
 *
 * 实施裁决：既有右栏的「文件预览 / office 审阅 / RAG 来源 / 文件树」四分支
 * 属于既有 file viewer 链路，产品定案明确不改；本 reducer 只接管
 * view='document' 及其 load/save/review/export/quote 子态，不把不相干的
 * 状态机强行合并。所有事件（点击 / WS / 自动保存回包 / 导出回包）都经它。
 */
import { PRISMDOC_EXTENSION, type JSONNode } from '../../types/document'

export type LoadState = 'loading' | 'ready' | 'error'
export type SaveState = 'idle' | 'pending' | 'saved' | 'conflict'
export type ReviewState = 'none' | 'pending' | 'settling'
export type ExportState = 'idle' | 'running' | 'done' | 'error'

export interface QuoteSelection {
  selection: string[]
  pending: boolean
}

export interface DocumentViewState {
  view: 'document'
  docId: string
  revision: number
  content: JSONNode | null
  /** §7.2 第 2 步：diff(parent, HEAD) 的派生渲染视图，非第二份存储。 */
  reviewContent: JSONNode | null
  title: string
  load: LoadState
  save: SaveState
  review: ReviewState
  export: ExportState
  exportDegraded: string[]
  batchId: string | null
  quote: QuoteSelection | null
  error: string | null
}

const EXPORT_DEGRADED_LABELS: Record<string, string> = {
  image: '图片已替换为文字占位',
  table_layout: '合并单元格/列宽未保留，表格文字已保留',
}

export function exportStatusText(status: ExportState, degraded: string[]): string | null {
  if (status === 'running') return '导出中…'
  if (status === 'done') {
    return degraded.length
      ? `已导出；${degraded.map((code) => EXPORT_DEGRADED_LABELS[code] ?? code).join('；')}`
      : '已导出'
  }
  return null
}

export type RightPanelState = { view: 'none' } | DocumentViewState

export const initialDocumentState: RightPanelState = { view: 'none' }

export type DocAction =
  | { type: 'open'; docId: string }
  | { type: 'loaded'; docId: string; revision: number; content: JSONNode; title: string; batchId: string | null; token: number }
  | { type: 'loadError'; docId: string; message: string; token: number }
  /** 异步回包守卫：docId + token 与当前 state 不符一律丢弃（防串台）。 */
  | { type: 'committed'; docId: string; revision: number; token: number }
  | { type: 'savePending'; docId: string; token: number }
  | { type: 'saved'; docId: string; revision: number; token: number }
  | { type: 'conflict'; docId: string; message: string; token: number }
  | { type: 'review'; status: ReviewState }
  | { type: 'reviewDiff'; docId: string; content: JSONNode; revision: number; batchId: string | null }
  | { type: 'reviewSettled'; docId: string; revision: number; status: 'confirmed' | 'reverted' }
  | { type: 'export'; status: ExportState; message?: string; degraded?: string[] }
  | { type: 'quoteSelection'; nodeIds: string[] }
  | { type: 'quotePending'; pending: boolean }
  | { type: 'quoteClear' }
  | { type: 'close' }

function isCurrent(state: RightPanelState, docId: string, token: number): state is DocumentViewState {
  return state.view === 'document' && state.docId === docId && token === (state as DocumentViewState & { token?: number }).token
}

/** token 由调用方在每次 open 时单调递增，作为异步回包的世代标识。 */
interface WithToken { token?: number }

export function documentReducer(state: RightPanelState & WithToken, action: DocAction): RightPanelState & WithToken {
  switch (action.type) {
    case 'open':
      return {
        view: 'document', docId: action.docId, revision: 0, content: null,
        reviewContent: null, title: '', load: 'loading', save: 'idle',
        review: 'none', export: 'idle', exportDegraded: [],
        batchId: null, quote: null, error: null,
        token: (state.token ?? 0) + 1,
      }
    case 'loaded':
      if (state.view !== 'document' || state.docId !== action.docId || state.token !== action.token) return state
      return { ...state, load: 'ready', revision: action.revision, content: action.content,
        reviewContent: null, title: action.title,
        batchId: action.batchId,
        review: action.batchId ? 'pending' : 'none' }
    case 'loadError':
      if (!isCurrent(state, action.docId, action.token)) return state
      return { ...state, load: 'error', error: action.message }
    case 'savePending':
      if (!isCurrent(state, action.docId, action.token)) return state
      return { ...state, save: 'pending' }
    case 'committed':
    case 'saved':
      if (!isCurrent(state, action.docId, action.token)) return state
      return { ...state, revision: action.revision, save: action.type === 'saved' ? 'saved' : 'idle' }
    case 'conflict':
      if (!isCurrent(state, action.docId, action.token)) return state
      return { ...state, save: 'conflict', error: action.message }
    case 'review':
      return state.view === 'document' ? { ...state, review: action.status } : state
    case 'reviewDiff':
      if (state.view !== 'document' || state.docId !== action.docId) return state
      return { ...state, reviewContent: action.content, review: 'pending',
        revision: action.revision, batchId: action.batchId, save: 'idle' }
    case 'reviewSettled':
      if (state.view !== 'document' || state.docId !== action.docId) return state
      return { ...state, review: 'none', reviewContent: null, batchId: null,
        revision: action.revision, save: 'saved' }
    case 'export':
      return state.view === 'document'
        ? {
          ...state,
          export: action.status,
          exportDegraded: action.degraded ?? (action.status === 'running' ? [] : state.exportDegraded),
          error: action.message ?? (action.status === 'running' || action.status === 'done' ? null : state.error),
        }
        : state
    case 'quoteSelection':
      // 审阅视图只读，不允许在派生视图上标记段落送进咨询框。
      return state.view === 'document' && !state.reviewContent
        ? { ...state, quote: { selection: action.nodeIds, pending: false } }
        : state
    case 'quotePending':
      return state.view === 'document' && state.quote
        ? { ...state, quote: { ...state.quote, pending: action.pending } }
        : state
    case 'quoteClear':
      return state.view === 'document' ? { ...state, quote: null } : state
    case 'close':
      return { view: 'none' }
    default:
      return state
  }
}


/** §6.3 / C8：历史回放可用的文稿指针（纯数据，不含 React / store 依赖）。 */
export interface PrismDocHistoryRef {
  docId: string
  revision: number
  /** outbox 里的 .pdoc 交付物路径；缺失时右栏仍可只还原 docId。 */
  filePath: string | null
}

export interface HistoryDocumentMessage {
  metadata?: {
    documentRefs?: Array<{
      docId: string
      revision?: number
    }>
    outputFiles?: string[]
  } | null
}

/** 从会话历史还原最新一份 PrismDoc。
 *
 * document_ref 经 useSessionLoader 回到 message.metadata.documentRefs，
 * 同一条消息的 outputFiles（event:outbox 帧写入）含对应 .pdoc 路径。
 * 审阅批次不在这里还原：它由 GET /documents/{id} 的 pendingBatchId 派生，
 * 历史 batchId 仅作审计元数据，不参与前端决策（I5 单向派生）。
 * 倒序取最新，refs 内也取最后一个（一轮可能有多个文稿，取最后登记的那份）。
 * 纯函数：不碰 store、不发请求，便于直接跑回放探针。
 */
export function resolveDocFromHistory(
  messages: readonly HistoryDocumentMessage[] | null | undefined,
  extension: string = PRISMDOC_EXTENSION,
): PrismDocHistoryRef | null {
  if (!messages) return null
  const ext = extension.toLowerCase()
  for (let i = messages.length - 1; i >= 0; i--) {
    const refs = messages[i].metadata?.documentRefs
    if (!Array.isArray(refs)) continue
    const ref = [...refs].reverse().find(
      (r) => !!r && typeof r.docId === 'string' && r.docId.length > 0,
    )
    if (!ref) continue
    const files = messages[i].metadata?.outputFiles ?? []
    const filePath = [...files].reverse().find(
      (f) => typeof f === 'string' && f.toLowerCase().endsWith(ext),
    ) ?? null
    return {
      docId: ref.docId,
      revision: typeof ref.revision === 'number' ? ref.revision : 0,
      filePath,
    }
  }
  return null
}
