/** PrismDoc 前端消费的七个 REST 端点（§6.2 共八个，create 由后端产出
 * 路由负责，不经前端）；请求路径带 sessionId，鉴权走 Bearer，
 * 领域错误码原样上抛给 reducer。
 */
import { apiUrl } from '../system-adapter'
import type {
  CommitResult, DocumentEnvelope, DocEvent, DocQuote, JSONNode, NodePatch, PrismDoc, ReviewBatch,
} from '../../types/document'

const docBase = (sessionId: string) =>
  apiUrl(`/api/sessions/${encodeURIComponent(sessionId)}/documents`)

export class DocumentApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    message: string,
    /** 409 的 headRevision / missedEvents 等结构化详情，供 P2-08 重放。 */
    public detail: Record<string, unknown> | null = null,
  ) {
    super(message)
  }
}

function authHeaders(token: string | null): Record<string, string> {
  return {
    'Content-Type': 'application/json',
    ...(token ? { Authorization: `Bearer ${token}` } : {}),
  }
}

async function request<T>(url: string, init: RequestInit): Promise<T> {
  const res = await fetch(url, init)
  if (!res.ok) {
    let detail: unknown = null
    try { detail = await res.json() } catch { /* 非 JSON 错误体 */ }
    const d = detail as { detail?: { code?: string; message?: string } | string } | null
    const obj = typeof d?.detail === 'object' ? d?.detail : null
    const code = obj?.code ?? `HTTP_${res.status}`
    const message = obj?.message ?? (typeof d?.detail === 'string' ? d.detail : res.statusText)
    throw new DocumentApiError(res.status, code, message, obj as Record<string, unknown> | null)
  }
  return res.json() as Promise<T>
}

export interface DocumentSnapshot {
  doc: PrismDoc
  content: JSONNode
  revision: number
  contentHash: string
  /** 服务端派生的当前 pending 批次；null 表示本轮已结算（I5）。 */
  pendingBatchId: string | null
}

export function getDocument(token: string | null, sessionId: string, docId: string) {
  return request<DocumentSnapshot>(
    `${docBase(sessionId)}/${encodeURIComponent(docId)}`,
    { headers: authHeaders(token) },
  )
}

/**
 * 「我的文件」入口：outbox 相对路径 → 对应文稿实体。
 *
 * 右栏手里有 docId，我的文件只有磁盘路径；服务端按 ``PrismDoc.sourcePath``
 * 反查，查不到（文件被移出 outbox / 文稿已归档）抛 404，由调用方退回只读渲染。
 */
export function findDocumentBySource(token: string | null, sessionId: string, sourcePath: string) {
  return request<{ doc: PrismDoc }>(
    `${docBase(sessionId)}/by-source?path=${encodeURIComponent(sourcePath)}`,
    { headers: authHeaders(token) },
  )
}

export function commitDocument(
  token: string | null, sessionId: string, docId: string,
  body: { baseRevision: number; patches: NodePatch[]; actor: 'user' | 'ai' | 'revert'; batchId?: string | null },
) {
  return request<{ result: CommitResult; envelope: DocumentEnvelope }>(
    `${docBase(sessionId)}/${encodeURIComponent(docId)}/commit`,
    { method: 'POST', headers: authHeaders(token), body: JSON.stringify(body) },
  )
}

export function confirmDocument(token: string | null, sessionId: string, docId: string, batchId: string) {
  return request<{ batch: ReviewBatch; envelope: DocumentEnvelope }>(
    `${docBase(sessionId)}/${encodeURIComponent(docId)}/confirm`,
    { method: 'POST', headers: authHeaders(token), body: JSON.stringify({ batchId }) },
  )
}

export function revertDocument(token: string | null, sessionId: string, docId: string, batchId: string) {
  return request<{ outcome: string; result: CommitResult | null; envelope: DocumentEnvelope }>(
    `${docBase(sessionId)}/${encodeURIComponent(docId)}/revert`,
    { method: 'POST', headers: authHeaders(token), body: JSON.stringify({ batchId }) },
  )
}

/** ?since=<revision> 增量补拉（P2-08 / C9）；断线重连或多标签页落后时用。 */
export function listEvents(token: string | null, sessionId: string, docId: string, since = 0) {
  return request<{ docId: string; headRevision: number; events: DocEvent[] }>(
    `${docBase(sessionId)}/${encodeURIComponent(docId)}/events?since=${since}`,
    { headers: authHeaders(token) },
  )
}

/** §16.3：标记时 HEAD 落独立只读快照，只返回 quoteId，不返回正文。 */
export function createQuote(
  token: string | null, sessionId: string, docId: string,
  nodeIds: string[], baseRevision: number,
) {
  return request<{ quote: { quoteId: string } }>(
    `${docBase(sessionId)}/${encodeURIComponent(docId)}/quotes`,
    {
      method: 'POST', headers: authHeaders(token),
      body: JSON.stringify({ nodeIds, baseRevision }),
    },
  )
}

/** doc chip 悬浮预览：快照正文由服务端按 quoteId 派生，前端不持有副本。 */
export interface DocumentQuotePreview {
  quote: DocQuote
  docId: string
  preview: string
  baseRevision: number
  currentRevision: number
  drift: boolean
}

export function getDocumentQuote(
  token: string | null, sessionId: string, quoteId: string,
) {
  return request<DocumentQuotePreview>(
    `${docBase(sessionId)}/quotes/${encodeURIComponent(quoteId)}`,
    { headers: authHeaders(token) },
  )
}

export interface DocumentExportResult {
  blob: Blob
  degraded: string[]
}

export function parseExportDegraded(header: string | null): string[] {
  return (header ?? '').split(',').map((code) => code.trim()).filter(Boolean)
}

/** 同步返回字节流与显式降级代码；调用方负责 objectURL 释放。 */
export async function exportDocument(
  token: string | null, sessionId: string, docId: string,
  theme: 'light' | 'dark' = 'light',
): Promise<DocumentExportResult> {
  const res = await fetch(`${docBase(sessionId)}/${encodeURIComponent(docId)}/export`, {
    method: 'POST', headers: authHeaders(token),
    body: JSON.stringify({ format: 'docx', theme }),
  })
  if (!res.ok) {
    let detail: unknown = null
    try { detail = await res.json() } catch { /* ignore */ }
    const d = detail as { detail?: { code?: string; message?: string } | string } | null
    const obj = typeof d?.detail === 'object' ? d?.detail : null
    throw new DocumentApiError(res.status, obj?.code ?? `HTTP_${res.status}`, obj?.message ?? res.statusText)
  }
  const degraded = parseExportDegraded(res.headers.get('X-PrismDoc-Export-Degraded'))
  return { blob: await res.blob(), degraded }
}
