import { useCallback, useEffect, useRef } from 'react'
import { apiUrl } from '../../lib/system-adapter'

/**
 * 可用专家目录（仅 id 集合）。
 *
 * 空态「试一试」推荐项 recommended-queries.json 可携带可选 expertId，但该字段由域
 * 子包自行维护，可能指向未部署 / 已移除 / 拼写错误的专家。点击时必须先确认该专家
 * 当前可用，否则静默不选中、按标准模式填正文——不能让无效 expertId 写进草稿态，
 * 否则发送建会话时后端会拒绝（EXPERT_NOT_FOUND / EXPERT_UNAVAILABLE），首条消息发不出。
 *
 * 数据源 `GET /api/experts` 只返回当前已加载的专家，返回的 id 集合即「当前可用」。
 * 模块级缓存保证整个前端生命周期只请求一次；切换登录用户（token 变化）时重新拉取。
 */

let catalogPromise: Promise<Set<string>> | null = null
let cachedIds: Set<string> = new Set()
let loadedForToken: string | null = null

function loadCatalog(token: string): Promise<Set<string>> {
  if (catalogPromise !== null && loadedForToken === token) return catalogPromise
  loadedForToken = token
  catalogPromise = fetch(apiUrl('/api/experts'), {
    headers: { Authorization: `Bearer ${token}` },
  })
    .then(async (res) => {
      if (!res.ok) return new Set<string>()
      const list = (await res.json()) as Array<{ id: string }>
      return new Set(list.map((e) => e.id))
    })
    .catch(() => new Set<string>())
  // 预填缓存，便于同步读取（例如其他组件挂载瞬间）。
  catalogPromise.then((ids) => {
    cachedIds = ids
  })
  return catalogPromise
}

/** 供非组件代码同步查询；未加载完成时返回空集合（安全降级：不选中任何专家）。 */
export function isExpertAvailableSync(id: string): boolean {
  return cachedIds.has(id)
}

export function useExpertsCatalog(token: string | null): {
  isExpertAvailable: (id: string) => boolean
} {
  // 初始即取缓存：若其他组件已加载过，挂载即可用，避免首次点击时集合为空。
  const idsRef = useRef<Set<string>>(cachedIds)

  useEffect(() => {
    if (!token) return
    let alive = true
    loadCatalog(token).then((ids) => {
      if (alive) idsRef.current = ids
    })
    return () => {
      alive = false
    }
  }, [token])

  // 稳定引用：handlePickSuggestion 的依赖数组只认该函数，不随渲染重建。
  const isExpertAvailable = useCallback((id: string) => idsRef.current.has(id), [])

  return { isExpertAvailable }
}
