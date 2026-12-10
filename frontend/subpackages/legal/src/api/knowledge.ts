import { apiUrl, getAuthToken } from '@/lib/system-adapter'
import type {
  KbDocument,
  KbHealth,
  KbJobView,
  KbScope,
  KbScopeDef,
  KbStartResponse,
  KbStats,
} from '../types/knowledge'

/**
 * 法律知识库传输层。
 *
 * 全部走本域的 `/api/legal/kb/*`（由 `backend/src/subpackages/legal/api/knowledge.py`
 * 提供），不碰核心接口——核心没有工具调用端点，也不该为某个域加一个。
 *
 * token 走 `getAuthToken()` 门面，与域内其它接口同一约定。
 */

function authHeaders(): Record<string, string> {
  const token = getAuthToken()
  if (!token) throw new Error('登录已过期，请重新登录')
  return { Authorization: `Bearer ${token}` }
}

async function readError(res: Response): Promise<string> {
  const text = await res.text().catch(() => '')
  if (!text) return `HTTP ${res.status}`
  try {
    const data = JSON.parse(text) as {
      detail?: string | { message?: string; code?: string }
    }
    if (typeof data.detail === 'string') return data.detail
    if (data.detail && typeof data.detail.message === 'string') {
      return data.detail.message
    }
    return text.slice(0, 200)
  } catch {
    return text.slice(0, 200)
  }
}

export async function fetchScopes(): Promise<KbScopeDef[]> {
  const res = await fetch(apiUrl('/api/legal/kb/scopes'), { headers: authHeaders() })
  if (res.status === 401) throw new Error('登录已过期，请重新登录')
  if (!res.ok) throw new Error(await readError(res))
  const data = (await res.json()) as { scopes?: KbScopeDef[] }
  return data.scopes ?? []
}

export async function fetchHealth(): Promise<KbHealth> {
  const res = await fetch(apiUrl('/api/legal/kb/health'), { headers: authHeaders() })
  if (res.status === 401) throw new Error('登录已过期，请重新登录')
  if (!res.ok) throw new Error(await readError(res))
  return (await res.json()) as KbHealth
}

/** 语料规模（各顶层目录的条文文件数）。索引不可用时 `available: false`。 */
export async function fetchStats(): Promise<KbStats> {
  const res = await fetch(apiUrl('/api/legal/kb/stats'), { headers: authHeaders() })
  if (res.status === 401) throw new Error('登录已过期，请重新登录')
  if (!res.ok) throw new Error(await readError(res))
  return (await res.json()) as KbStats
}

/** 建检索任务。立刻返回，不等检索完成（单 tab 需 0.2–17 秒）。 */
export async function startSearch(query: string, scope: KbScope): Promise<KbStartResponse> {
  const params = new URLSearchParams({ q: query, scope })
  const res = await fetch(apiUrl(`/api/legal/kb/search?${params.toString()}`), {
    method: 'POST',
    headers: authHeaders(),
  })
  if (res.status === 401) throw new Error('登录已过期，请重新登录')
  if (!res.ok) throw new Error(await readError(res))
  return (await res.json()) as KbStartResponse
}

export async function fetchJob(jobId: string): Promise<KbJobView> {
  const res = await fetch(apiUrl(`/api/legal/kb/jobs/${encodeURIComponent(jobId)}`), {
    headers: authHeaders(),
  })
  if (res.status === 401) throw new Error('登录已过期，请重新登录')
  if (res.status === 404) throw new Error('检索任务已过期，请重新检索')
  if (!res.ok) throw new Error(await readError(res))
  return (await res.json()) as KbJobView
}

/**
 * 读原文。
 *
 * `offset` 用于长文续读：MCP 对超长文件只返回前 N 字符，并给出
 * `text_part.next_offset`（实测案例全文 57,589 字符，首段只回 39,963）。
 * 不传 offset 就是从开头读。
 */
export async function fetchDocument(path: string, offset?: number): Promise<KbDocument> {
  const params = new URLSearchParams({ path })
  if (offset) params.set('offset', String(offset))
  const res = await fetch(apiUrl(`/api/legal/kb/document?${params.toString()}`), {
    headers: authHeaders(),
  })
  if (res.status === 401) throw new Error('登录已过期，请重新登录')
  if (!res.ok) throw new Error(await readError(res))
  return (await res.json()) as KbDocument
}
