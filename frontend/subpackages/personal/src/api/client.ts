/**
 * 公众号写作传输层 —— 域内唯一 API 出口。
 *
 * 本域无自有后端，只消费核心既有 REST（workspaces / files），
 * 接触面已在 `domain-bundle-design.md` §8.5 登记。
 *
 * token 只走 `@/lib/system-adapter`（`getAuthToken` / `authedUrl`）；
 * 错误统一归一为 `ApiError`（HTTP status + detail）。
 */

import { apiUrl, authedUrl, getAuthToken } from '@/lib/system-adapter'
import type { WorkbenchEnvelope } from '@/lib/workbenchEnvelope'
import type {
  ArticleData,
  DeleteWorkspaceResponse,
  ReadTextResponse,
  UploadResponse,
  WorkbenchMetaListResponse,
  WorkbenchMetaResponse,
  WorkspaceItem,
} from '../types/writing'

/* ── 错误归一 ─────────────────────────────────────────── */

export class ApiError extends Error {
  readonly status: number
  /** 原始 `detail`：字符串或对象。 */
  readonly detail: unknown

  constructor(status: number, detail: unknown, message?: string) {
    super(message ?? detailMessage(detail, status))
    this.name = 'ApiError'
    this.status = status
    this.detail = detail
  }
}

function detailMessage(detail: unknown, status: number): string {
  if (typeof detail === 'string' && detail) return detail
  if (detail && typeof detail === 'object') {
    const record = detail as { message?: unknown }
    if (typeof record.message === 'string') return record.message
  }
  return `请求失败（HTTP ${status}）`
}

/* ── 请求基建 ─────────────────────────────────────────── */

function authHeaders(): Record<string, string> {
  const token = getAuthToken()
  if (!token) throw new ApiError(401, null, '登录已过期，请重新登录')
  return { Authorization: `Bearer ${token}` }
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers)
  for (const [key, value] of Object.entries(authHeaders())) headers.set(key, value)
  // FormData 由浏览器自带 multipart boundary，不能设 content-type
  if (init.body && !(init.body instanceof FormData) && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json')
  }
  let res: Response
  try {
    // 硬约束：域内 fetch 只允许出现在本传输层文件，且首参必须是变量（先经 apiUrl 收口）。
    const url = apiUrl(path)
    res = await fetch(url, { ...init, headers })
  } catch {
    throw new ApiError(0, null, '网络异常，请稍后重试')
  }
  if (res.status === 401) throw new ApiError(401, null, '登录已过期，请重新登录')
  const text = await res.text().catch(() => '')
  let detail: unknown = null
  if (text) {
    try {
      const parsed = JSON.parse(text) as { detail?: unknown }
      detail = parsed.detail ?? parsed
    } catch {
      detail = text.slice(0, 300)
    }
  }
  if (!res.ok) throw new ApiError(res.status, detail)
  return (text ? JSON.parse(text) : {}) as T
}

function jsonBody(payload: unknown): string {
  return JSON.stringify(payload)
}

/* ── 核心 workspaces ───────────────────────────────────── */

/** GET /api/workspaces —— 全部工作区（含 `default` 及非文章工作区，调用方自行过滤）。 */
export async function listWorkspaces(): Promise<WorkspaceItem[]> {
  const data = await request<{ workspaces: WorkspaceItem[] }>('/api/workspaces')
  return data.workspaces ?? []
}

/** POST /api/workspaces —— 新建工作区（同 id 已存在 → 409）。 */
export async function createWorkspace(payload: { id: string; name: string }): Promise<WorkspaceItem> {
  const data = await request<{ workspace: WorkspaceItem }>('/api/workspaces', {
    method: 'POST',
    body: jsonBody(payload),
  })
  return data.workspace
}

/** PATCH /api/workspaces/{id} —— 改工作区名。 */
export async function renameWorkspace(workspaceId: string, name: string): Promise<WorkspaceItem> {
  const data = await request<{ workspace: WorkspaceItem }>(`/api/workspaces/${workspaceId}`, {
    method: 'PATCH',
    body: jsonBody({ name }),
  })
  return data.workspace
}

/** DELETE /api/workspaces/{id} —— 删工作区（运行中会话 → 409；可能 200 但 ok:false）。 */
export async function deleteWorkspace(workspaceId: string): Promise<DeleteWorkspaceResponse> {
  return request<DeleteWorkspaceResponse>(`/api/workspaces/${workspaceId}`, { method: 'DELETE' })
}

/* ── 核心 workbench-meta（受控写入通道） ────────────────── */

/** GET /api/workspaces/{id}/workbench-meta —— 读工作台元数据信封（四态）。 */
export async function getWorkbenchMeta(workspaceId: string): Promise<WorkbenchMetaResponse> {
  return request<WorkbenchMetaResponse>(`/api/workspaces/${workspaceId}/workbench-meta`)
}

/** PUT /api/workspaces/{id}/workbench-meta —— 写工作台元数据信封（服务端刷新 updatedAt）。 */
export async function putWorkbenchMeta(
  workspaceId: string,
  envelope: WorkbenchEnvelope<ArticleData>,
): Promise<WorkbenchEnvelope<ArticleData>> {
  return request<WorkbenchEnvelope<ArticleData>>(
    `/api/workspaces/${workspaceId}/workbench-meta`,
    { method: 'PUT', body: jsonBody(envelope) },
  )
}

/** GET /api/workbench-meta —— 按域列工作台元数据信封（`includeData=false` 只返回浅层标量）。 */
export async function listWorkbenchMeta(params: {
  domain: string
  limit?: number
  offset?: number
  includeData?: boolean
}): Promise<WorkbenchMetaListResponse> {
  const query = new URLSearchParams({ domain: params.domain })
  if (params.limit !== undefined) query.set('limit', String(params.limit))
  if (params.offset !== undefined) query.set('offset', String(params.offset))
  if (params.includeData !== undefined) query.set('includeData', String(params.includeData))
  return request<WorkbenchMetaListResponse>(`/api/workbench-meta?${query.toString()}`)
}

/* ── 核心 files ────────────────────────────────────────── */

/** GET /api/files/text —— 读工作区文本文件（上限 200KB，超限 truncated:true）。 */
export async function readTextFile(workspaceId: string, path: string): Promise<ReadTextResponse> {
  const query = new URLSearchParams({ workspace_id: workspaceId, path })
  return request<ReadTextResponse>(`/api/files/text?${query.toString()}`)
}

/** POST /api/files/write_text —— 写工作区文本文件（`workspace_id` 必须在 query）。 */
export async function writeTextFile(
  workspaceId: string,
  path: string,
  content: string,
): Promise<{ ok: boolean }> {
  const query = new URLSearchParams({ workspace_id: workspaceId })
  return request<{ ok: boolean }>(`/api/files/write_text?${query.toString()}`, {
    method: 'POST',
    body: jsonBody({ path, content, overwrite: true }),
  })
}

/** POST /api/files/delete —— 删工作区文件（仅用于存量 `article.json` 迁移成功后的清理）。 */
export async function deleteWorkspacePath(workspaceId: string, path: string): Promise<void> {
  const query = new URLSearchParams({ workspace_id: workspaceId })
  await request<unknown>(`/api/files/delete?${query.toString()}`, {
    method: 'POST',
    body: jsonBody({ path, recursive: false }),
  })
}

/** POST /api/files/mkdir —— 建工作区子目录（幂等）。 */
export async function mkdir(workspaceId: string, path: string): Promise<void> {
  const query = new URLSearchParams({ workspace_id: workspaceId })
  await request<unknown>(`/api/files/mkdir?${query.toString()}`, {
    method: 'POST',
    body: jsonBody({ path }),
  })
}

/** POST /api/files/upload_project —— 上传文件到工作区子目录（`path` 为工作区根相对目录）。 */
export async function uploadProject(
  workspaceId: string,
  path: string,
  files: Array<{ file: File; relativeName: string }>,
): Promise<UploadResponse> {
  const form = new FormData()
  for (const item of files) form.append('files', item.file, item.relativeName)
  const query = new URLSearchParams({ workspace_id: workspaceId, path })
  return request<UploadResponse>(`/api/files/upload_project?${query.toString()}`, {
    method: 'POST',
    body: form,
  })
}

/** GET /api/files/raw 的带鉴权 URL（`_token` 查询参数，供 `<img src>` 使用）。 */
export function fileRawUrl(workspaceId: string, path: string): string {
  const query = new URLSearchParams({ workspace_id: workspaceId, path })
  return authedUrl(`/api/files/raw?${query.toString()}`, getAuthToken())
}
