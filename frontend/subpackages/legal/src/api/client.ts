/**
 * 案件看板传输层 —— 域内唯一 API 出口（设计 §3.3：案件相关 fetch 全部收敛于此）。
 *
 * 两组接口：
 *   - legal 案件看板端点（`/api/legal/case/*`，后端 `api/case.py` 为请求/响应权威）；
 *   - 核心既有 REST（workspaces / sessions / files / outbox，设计 §6.2 只消费不改），
 *     已在 `domain-bundle-design.md` §8.5 接触面登记。
 *
 * token 只走 `@/lib/system-adapter`（`getAuthToken` / `authedUrl`）；
 * 错误统一归一为 `ApiError`（HTTP status + detail）。
 */

import { apiUrl, authedUrl, getAuthToken } from '@/lib/system-adapter'
import type {
  ArchiveAction,
  CaseDetail,
  CasePatch,
  CaseSummary,
  CreateCaseRequest,
  DeleteWorkspaceResponse,
  HandoffCompleteRequest,
  HandoffRequest,
  ListFilesResponse,
  OutboxResponse,
  ReconcileRequest,
  ReconcileResponse,
  SearchFilesResponse,
  SessionListItem,
  UploadResponse,
  WorkspaceItem,
} from '../types/case'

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

/**
 * 域内唯一请求出口：`knowledge.ts` 等其它传输模块也必须复用本函数，不得自行调 `fetch`
 * （domain-imports 闸门：域内 `fetch(` 只允许出现在 `src/api/client.ts` 且首参为变量）。
 */
export async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers)
  for (const [key, value] of Object.entries(authHeaders())) headers.set(key, value)
  // FormData 由浏览器自带 multipart boundary，不能设 content-type
  if (init.body && !(init.body instanceof FormData) && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json')
  }
  let res: Response
  try {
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

/* ── legal 案件看板端点 ─────────────────────────────────── */

/** GET /api/legal/case —— 看板列表（status: active|archived，q: 案件名模糊）。 */
export async function fetchCaseList(params: { status?: 'active' | 'archived'; q?: string } = {}): Promise<CaseSummary[]> {
  const query = new URLSearchParams()
  if (params.status) query.set('status', params.status)
  if (params.q) query.set('q', params.q)
  const suffix = query.toString() ? `?${query.toString()}` : ''
  const data = await request<{ items: CaseSummary[] }>(`/api/legal/case${suffix}`)
  return data.items ?? []
}

/** POST /api/legal/case —— 导入第 ③ 步 / 新建空案件（同 id 已有信封 → 409）。 */
export async function createCase(payload: CreateCaseRequest): Promise<CaseDetail> {
  const data = await request<{ case: CaseDetail }>('/api/legal/case', {
    method: 'POST',
    body: jsonBody(payload),
  })
  return data.case
}

/** GET /api/legal/case/{caseId} —— 聚合详情（含 materials 文件事实）。 */
export async function fetchCase(caseId: string): Promise<CaseDetail> {
  const data = await request<{ case: CaseDetail }>(`/api/legal/case/${caseId}`)
  return data.case
}

/** PATCH /api/legal/case/{caseId} —— 业务写（archived → 409）。 */
export async function patchCase(caseId: string, patch: CasePatch): Promise<CaseDetail> {
  const data = await request<{ case: CaseDetail }>(`/api/legal/case/${caseId}`, {
    method: 'PATCH',
    body: jsonBody({ patch }),
  })
  return data.case
}

/** POST …/handoff —— 分配 R 编号并落 pending 记录（**先于 submitHandoff**，D1）。 */
export async function createCaseHandoff(caseId: string, payload: HandoffRequest): Promise<string> {
  const data = await request<{ runRecordId: string }>(`/api/legal/case/${caseId}/handoff`, {
    method: 'POST',
    body: jsonBody(payload),
  })
  return data.runRecordId
}

/** POST …/handoff/{rid}/complete —— 终态补全（只补一次，重复 → 409）。 */
export async function completeCaseHandoff(
  caseId: string,
  runRecordId: string,
  payload: HandoffCompleteRequest,
): Promise<CaseDetail> {
  const data = await request<{ case: CaseDetail }>(
    `/api/legal/case/${caseId}/handoff/${runRecordId}/complete`,
    { method: 'POST', body: jsonBody(payload) },
  )
  return data.case
}

/** POST …/reconcile —— 导入对账（续传第 ③ 步）。 */
export async function reconcileCase(caseId: string, payload: ReconcileRequest): Promise<ReconcileResponse> {
  return request<ReconcileResponse>(`/api/legal/case/${caseId}/reconcile`, {
    method: 'POST',
    body: jsonBody(payload),
  })
}

/** POST …/archive —— 归档 / 恢复。 */
export async function setCaseArchive(caseId: string, action: ArchiveAction): Promise<CaseDetail> {
  const data = await request<{ case: CaseDetail }>(`/api/legal/case/${caseId}/archive`, {
    method: 'POST',
    body: jsonBody({ action }),
  })
  return data.case
}

/* ── v9.3 文件管理（目录权威在 fs；rename/move 物理改名并同步 path/folder） ── */

/** GET …/materials/dirs —— 目录清单（递归、相对 materials/、排序）。 */
export async function fetchMaterialDirs(caseId: string): Promise<string[]> {
  const data = await request<{ dirs: string[] }>(`/api/legal/case/${caseId}/materials/dirs`)
  return data.dirs ?? []
}

/** POST …/materials/dirs —— 新建目录（同路径已存在 → 409）。返回最新清单。 */
export async function createMaterialDir(caseId: string, path: string): Promise<string[]> {
  const data = await request<{ dirs: string[] }>(`/api/legal/case/${caseId}/materials/dirs`, {
    method: 'POST',
    body: jsonBody({ path }),
  })
  return data.dirs ?? []
}

/** POST …/materials/dirs/rename —— 目录重命名（叶子名；目录下登记 path 同步）。 */
export async function renameMaterialDir(
  caseId: string,
  path: string,
  name: string,
): Promise<string[]> {
  const data = await request<{ dirs: string[] }>(
    `/api/legal/case/${caseId}/materials/dirs/rename`,
    { method: 'POST', body: jsonBody({ path, name }) },
  )
  return data.dirs ?? []
}

/** POST …/materials/{id}/rename —— 文件重命名（磁盘缺失/同名 → 409）。 */
export async function renameMaterial(
  caseId: string,
  materialId: string,
  name: string,
): Promise<CaseDetail> {
  const data = await request<{ case: CaseDetail }>(
    `/api/legal/case/${caseId}/materials/${materialId}/rename`,
    { method: 'POST', body: jsonBody({ name }) },
  )
  return data.case
}

/** POST …/materials/{id}/move —— 移动文件（`dir` 空串 = materials 根；目标缺失/同名 → 409）。 */
export async function moveMaterial(
  caseId: string,
  materialId: string,
  dir: string,
): Promise<CaseDetail> {
  const data = await request<{ case: CaseDetail }>(
    `/api/legal/case/${caseId}/materials/${materialId}/move`,
    { method: 'POST', body: jsonBody({ dir }) },
  )
  return data.case
}

/* ── 核心 REST（§6.2） ────────────────────────────────── */

/** POST /api/workspaces —— 导入第 ① 步（同 id → 409，前端转续传）。 */
export async function createWorkspace(payload: { id: string; name: string }): Promise<WorkspaceItem> {
  const data = await request<{ workspace: WorkspaceItem }>('/api/workspaces', {
    method: 'POST',
    body: jsonBody(payload),
  })
  return data.workspace
}

/** PATCH /api/workspaces/{id} —— G1 改名（案件改名的 best-effort 同步）。 */
export async function renameWorkspace(workspaceId: string, name: string): Promise<WorkspaceItem> {
  const data = await request<{ workspace: WorkspaceItem }>(`/api/workspaces/${workspaceId}`, {
    method: 'PATCH',
    body: jsonBody({ name }),
  })
  return data.workspace
}

/** DELETE /api/workspaces/{id} —— G3 四分支：409 / ok:false / failed_sessions / 全成功。 */
export async function deleteWorkspace(workspaceId: string): Promise<DeleteWorkspaceResponse> {
  return request<DeleteWorkspaceResponse>(`/api/workspaces/${workspaceId}`, { method: 'DELETE' })
}

/** GET /api/sessions —— 分页列会话（`limit≤200`，删除弹层现查 N）。 */
export async function fetchSessions(params: {
  workspaceId: string
  limit?: number
  offset?: number
}): Promise<{ items: SessionListItem[]; hasMore: boolean }> {
  const query = new URLSearchParams({ workspace_id: params.workspaceId })
  query.set('limit', String(params.limit ?? 200))
  query.set('offset', String(params.offset ?? 0))
  const data = await request<{ items: SessionListItem[]; has_more: boolean }>(
    `/api/sessions?${query.toString()}`,
  )
  return { items: data.items ?? [], hasMore: !!data.has_more }
}

/** GET /api/workspaces/outbox —— 底稿聚合（2000 上限 + truncated）。 */
export async function fetchOutbox(workspaceId: string): Promise<OutboxResponse> {
  const query = new URLSearchParams({ workspace_id: workspaceId })
  return request<OutboxResponse>(`/api/workspaces/outbox?${query.toString()}`)
}

/**
 * POST /api/files/upload_project —— 导入第 ② 步（R4 豁免：工作区资料入库，
 * `path` 固定 `materials`，session_id 恒 null）。`filename` 带相对路径保留层级。
 */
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

/** GET /api/files/list —— 目录浏览（非递归；重新指向选择器用）。 */
export async function fetchFileList(params: {
  workspaceId: string
  path?: string
}): Promise<ListFilesResponse> {
  const query = new URLSearchParams({ workspace_id: params.workspaceId, path: params.path ?? '' })
  return request<ListFilesResponse>(`/api/files/list?${query.toString()}`)
}

/** GET /api/files/search —— 关键词递归定位（重新指向按文件名找候选）。 */
export async function searchFiles(params: {
  workspaceId: string
  query: string
  path?: string
}): Promise<SearchFilesResponse> {
  const query = new URLSearchParams({ workspace_id: params.workspaceId, query: params.query })
  if (params.path) query.set('path', params.path)
  return request<SearchFilesResponse>(`/api/files/search?${query.toString()}`)
}

/** 预览地址（raw，25MB 上限 → 413；`_token` 查询鉴权，后端 get_current_user 双通道）。 */
export function fileRawUrl(workspaceId: string, path: string): string {
  const query = new URLSearchParams({ workspace_id: workspaceId, path })
  return authedUrl(`/api/files/raw?${query.toString()}`, getAuthToken())
}

/** 下载地址（无大小上限；raw 413 时的兜底出口）。 */
export function fileDownloadUrl(workspaceId: string, path: string): string {
  const query = new URLSearchParams({ workspace_id: workspaceId, path })
  return authedUrl(`/api/files/download?${query.toString()}`, getAuthToken())
}

/**
 * HEAD 预探 raw 是否可在线预览（文件事实无 size 时的 413 降级判断）。
 * HEAD 与 GET 同路由同鉴权（Starlette 自动补 HEAD）；仅 200 → true，
 * 413 及其他错误（404/500/网络异常）一律 → false，降级到下载入口。
 */
export async function probeFileRaw(workspaceId: string, path: string): Promise<boolean> {
  const query = new URLSearchParams({ workspace_id: workspaceId, path })
  try {
    await request(`/api/files/raw?${query.toString()}`, { method: 'HEAD' })
    return true
  } catch {
    return false
  }
}
