import { useCallback, useEffect, useRef, useState } from 'react'
import { apiUrl } from '../lib/system-adapter'

/** 消息中心条目（后端 snake_case 已在此归一化为 camelCase）。 */
export interface NotificationItem {
  id: string
  title: string
  summary: string
  body: string
  icon: string
  publishedAt: string
  read: boolean
}

interface RawNotificationItem {
  id: string
  title: string
  summary: string
  body: string
  icon: string
  published_at: string
  read: boolean
}

interface RawNotificationList {
  items: RawNotificationItem[]
  unread: number
  has_more: boolean
}

/** 每页条数：与后端默认 limit 对齐，翻页时显式传同一个值。 */
const PAGE_SIZE = 20

function normalize(it: RawNotificationItem): NotificationItem {
  return {
    id: it.id,
    title: it.title,
    summary: it.summary,
    body: it.body,
    icon: it.icon,
    publishedAt: it.published_at,
    read: it.read,
  }
}

/**
 * 消息中心数据源（分页）。
 *
 * 公告内容与已读状态都由后端 `/api/notifications` 提供（已读按用户持久化），
 * 前端不落 localStorage —— 换设备登录后未读数必须一致。
 * 拉取失败只置 error，不抛：铃铛是辅助入口，不能因公告接口异常影响主界面。
 *
 * 分页口径：首屏拉第一页，弹框滚到底再拉下一页（loadMore 幂等，重复触发由
 * loadingMore 挡住）。`unread` 始终取服务端全量值，不随翻页累加。
 */
export function useNotifications(token: string | null) {
  const [items, setItems] = useState<NotificationItem[]>([])
  const [unread, setUnread] = useState(0)
  const [hasMore, setHasMore] = useState(false)
  const [loading, setLoading] = useState(false)
  const [loadingMore, setLoadingMore] = useState(false)
  const [error, setError] = useState<string | null>(null)
  // 已加载条数即下一页 offset；用 ref 避免 loadMore 依赖 items 导致回调身份抖动。
  const loadedRef = useRef(0)
  const loadingMoreRef = useRef(false)
  const markingReadRef = useRef(false)

  const fetchPage = useCallback(
    async (offset: number) => {
      if (!token) return null
      const res = await fetch(
        apiUrl(`/api/notifications?limit=${PAGE_SIZE}&offset=${offset}`),
        { headers: { Authorization: `Bearer ${token}` } },
      )
      if (!res.ok) throw new Error(`请求失败（${res.status}）`)
      return (await res.json()) as RawNotificationList
    },
    [token],
  )

  const refresh = useCallback(async () => {
    if (!token) {
      setItems([])
      setUnread(0)
      setHasMore(false)
      loadedRef.current = 0
      return
    }
    setLoading(true)
    setError(null)
    try {
      const data = await fetchPage(0)
      if (!data) return
      const page = (data.items || []).map(normalize)
      setItems(page)
      setUnread(data.unread || 0)
      setHasMore(Boolean(data.has_more))
      loadedRef.current = page.length
    } catch (err) {
      setError(err instanceof Error ? err.message : '加载失败')
    } finally {
      setLoading(false)
    }
  }, [token, fetchPage])

  useEffect(() => {
    void refresh()
  }, [refresh])

  /** 追加下一页；无更多 / 正在加载 / 未登录时直接返回。 */
  const loadMore = useCallback(async () => {
    if (!token || !hasMore || loadingMoreRef.current) return
    loadingMoreRef.current = true
    setLoadingMore(true)
    try {
      const data = await fetchPage(loadedRef.current)
      if (!data) return
      const page = (data.items || []).map(normalize)
      // 按 id 去重：翻页期间若有新公告插入，offset 会错位导致重复条目。
      setItems((prev) => {
        const seen = new Set(prev.map((it) => it.id))
        return [...prev, ...page.filter((it) => !seen.has(it.id))]
      })
      setUnread(data.unread || 0)
      setHasMore(Boolean(data.has_more))
      loadedRef.current += page.length
    } catch {
      // 追加失败保留已有列表，滚动到底会再次触发。
    } finally {
      loadingMoreRef.current = false
      setLoadingMore(false)
    }
  }, [token, hasMore, fetchPage])

  /** 打开消息中心即全部标记已读：本地先清角标，再回写服务端。 */
  const markAllRead = useCallback(async () => {
    if (!token || markingReadRef.current) return
    markingReadRef.current = true
    setUnread(0)
    setItems((prev) => prev.map((it) => ({ ...it, read: true })))
    try {
      const res = await fetch(apiUrl('/api/notifications/read-all'), {
        method: 'POST',
        headers: { Authorization: `Bearer ${token}` },
      })
      if (!res.ok) throw new Error(`请求失败（${res.status}）`)
    } catch {
      // 回写失败时以服务端为准，不用闭包里的旧快照覆盖期间新增的公告。
      await refresh()
    } finally {
      markingReadRef.current = false
    }
  }, [token, refresh])

  return { items, unread, hasMore, loading, loadingMore, error, refresh, loadMore, markAllRead }
}
