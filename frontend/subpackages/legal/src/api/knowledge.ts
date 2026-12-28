import { request } from './client'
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
 * HTTP / 鉴权 / 错误归一统一复用 `./client` 的 `request`（域内唯一 fetch 出口），
 * 本模块只声明端点路径、查询参数与响应形状。
 */

export async function fetchScopes(): Promise<KbScopeDef[]> {
  const data = await request<{ scopes?: KbScopeDef[] }>('/api/legal/kb/scopes')
  return data.scopes ?? []
}

export async function fetchHealth(): Promise<KbHealth> {
  return request<KbHealth>('/api/legal/kb/health')
}

/** 语料规模（各顶层目录的条文文件数）。索引不可用时 `available: false`。 */
export async function fetchStats(): Promise<KbStats> {
  return request<KbStats>('/api/legal/kb/stats')
}

/** 建检索任务。立刻返回，不等检索完成（单 tab 需 0.2–17 秒）。 */
export async function startSearch(query: string, scope: KbScope): Promise<KbStartResponse> {
  const params = new URLSearchParams({ q: query, scope })
  return request<KbStartResponse>(`/api/legal/kb/search?${params.toString()}`, {
    method: 'POST',
  })
}

export async function fetchJob(jobId: string): Promise<KbJobView> {
  return request<KbJobView>(`/api/legal/kb/jobs/${encodeURIComponent(jobId)}`)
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
  return request<KbDocument>(`/api/legal/kb/document?${params.toString()}`)
}
