import { useEffect, useRef, useState } from 'react'
import { X } from 'lucide-react'
import type { NotificationItem } from '../../hooks/useNotifications'

interface NotificationCenterModalProps {
  open: boolean
  onClose: () => void
  items: NotificationItem[]
  loading: boolean
  loadingMore: boolean
  hasMore: boolean
  error: string | null
  onLoadMore: () => void
}

/** 公告时间分组标签：今天 / 昨天 / M月D日，后接 HH:mm。 */
function formatGroupLabel(iso: string): string {
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return ''
  const hh = String(d.getHours()).padStart(2, '0')
  const mm = String(d.getMinutes()).padStart(2, '0')
  const now = new Date()
  const startOfDay = (x: Date) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime()
  const dayDiff = Math.round((startOfDay(now) - startOfDay(d)) / 86400000)
  const day =
    dayDiff === 0 ? '今天' : dayDiff === 1 ? '昨天' : `${d.getMonth() + 1}月${d.getDate()}日`
  return `${day} ${hh}:${mm}`
}

/** 公告图标：后端只下发语义名，这里映射到「图标 + 色相」，避免依赖外部图片资源。 */
function NotificationIcon({ name }: { name: string }) {
  const isRocket = name === 'rocket'
  const tone = isRocket
    ? 'bg-[#12B886] text-white'
    : 'bg-[var(--c-accent-soft)] text-[var(--c-accent)]'
  return (
    <div className={`w-9 h-9 shrink-0 rounded-full grid place-items-center ${tone}`}>
      <svg width="18" height="18" viewBox="0 0 24 24" fill="none" aria-hidden="true">
        {isRocket ? (
          <>
            <path
              d="M14.5 3.5c3 0 6 3 6 6 0 4.5-4.5 8-8 10l-2.5-2.5C12 13.5 14.5 9 14.5 3.5Z"
              stroke="currentColor"
              strokeWidth="1.6"
              strokeLinejoin="round"
            />
            <circle cx="15" cy="9" r="1.6" stroke="currentColor" strokeWidth="1.6" />
            <path
              d="M8 16l-3 3M6.5 12.5 4 13l1.5 2.5M11.5 17.5 11 20l2.5-1.5"
              stroke="currentColor"
              strokeWidth="1.6"
              strokeLinecap="round"
              strokeLinejoin="round"
            />
          </>
        ) : (
          // sparkles：四角星 + 两颗小星，对应「新版本发布」这类公告
          <>
            <path
              d="M12 3.5l1.9 4.6 4.6 1.9-4.6 1.9L12 16.5l-1.9-4.6L5.5 10l4.6-1.9L12 3.5Z"
              stroke="currentColor"
              strokeWidth="1.6"
              strokeLinejoin="round"
            />
            <path
              d="M18.5 15.5l.8 1.9 1.9.8-1.9.8-.8 1.9-.8-1.9-1.9-.8 1.9-.8.8-1.9Z"
              stroke="currentColor"
              strokeWidth="1.3"
              strokeLinejoin="round"
            />
          </>
        )}
      </svg>
    </div>
  )
}

/**
 * 消息中心弹框。
 *
 * 结构对齐设计稿：居中标题 + 右上关闭；正文按时间分组，每条为
 * 「圆形图标 + 加粗标题 + 单行摘要（可展开）」。
 * 摘要默认单行截断，展开后显示完整正文——公告正文可能较长，
 * 全部展开会把列表撑成文章流，失去「消息列表」的扫读性。
 */
export function NotificationCenterModal({
  open,
  onClose,
  items,
  loading,
  loadingMore,
  hasMore,
  error,
  onLoadMore,
}: NotificationCenterModalProps) {
  const [expanded, setExpanded] = useState<Set<string>>(new Set())
  const scrollRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (!open) setExpanded(new Set())
  }, [open])

  useEffect(() => {
    if (!open) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose()
    }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [open, onClose])

  // 一页内容不足一屏时没有滚动事件，主动续载直到出现滚动条或没有更多。
  useEffect(() => {
    if (!open || loading || loadingMore || !hasMore) return
    const el = scrollRef.current
    if (el && el.scrollHeight <= el.clientHeight + 1) onLoadMore()
  }, [open, items.length, hasMore, loading, loadingMore, onLoadMore])

  // 无限下滑：滚动到距底部 80px 内即请求下一页。
  const handleScroll = () => {
    const el = scrollRef.current
    if (!el || !hasMore || loadingMore) return
    if (el.scrollHeight - el.scrollTop - el.clientHeight < 80) onLoadMore()
  }

  if (!open) return null

  const toggle = (id: string) =>
    setExpanded((prev) => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })

  return (
    <div
      className="overlay-scrim fixed inset-0 z-50 grid place-items-center px-4"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) onClose()
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label="消息中心"
        className="overlay-panel modal-opaque w-full max-w-[640px] max-h-[80vh] rounded-[var(--radius-card)] overflow-hidden flex flex-col"
      >
        <div className="relative shrink-0 h-14 flex items-center justify-center px-5">
          <div className="text-[length:var(--fs-lg)] font-semibold text-[var(--c-text)]">消息中心</div>
          <button
            type="button"
            onClick={onClose}
            className="absolute right-4 top-1/2 -translate-y-1/2 h-8 w-8 grid place-items-center rounded-[var(--radius-control)] text-[var(--c-text-secondary)] hover:text-[var(--c-text)] hover:bg-[var(--c-hover-bg)] transition-colors cursor-pointer"
            aria-label="关闭"
          >
            <X size={18} />
          </button>
        </div>

        <div
          ref={scrollRef}
          onScroll={handleScroll}
          className="flex-1 min-h-0 overflow-y-auto overscroll-contain px-5 pb-5"
        >
          {loading && items.length === 0 ? (
            <div className="py-10 text-center text-[length:var(--fs-sm)] text-[var(--c-text-tertiary)]">
              加载中…
            </div>
          ) : error ? (
            <div className="py-10 text-center text-[length:var(--fs-sm)] text-[var(--c-text-tertiary)]">
              {error}
            </div>
          ) : items.length === 0 ? (
            <div className="py-10 text-center text-[length:var(--fs-sm)] text-[var(--c-text-tertiary)]">
              暂无消息
            </div>
          ) : (
            <>
              {items.map((item) => {
                const isOpen = expanded.has(item.id)
                return (
                  <div key={item.id} className="pt-4">
                    <div className="text-[length:var(--fs-sm)] text-[var(--c-text-tertiary)]">
                      {formatGroupLabel(item.publishedAt)}
                    </div>
                    <div className="mt-3 flex items-start gap-3">
                      <NotificationIcon name={item.icon} />
                      <div className="min-w-0 flex-1">
                        <div className="text-[length:var(--fs-md)] font-semibold text-[var(--c-text)]">
                          {item.title}
                        </div>
                        <div className="mt-1 flex items-start gap-2">
                          <p
                            className={`min-w-0 flex-1 text-[length:var(--fs-sm)] leading-[1.6] text-[var(--c-text-secondary)] ${
                              isOpen ? 'whitespace-pre-line' : 'truncate'
                            }`}
                          >
                            {isOpen ? item.body : item.summary}
                          </p>
                          <button
                            type="button"
                            onClick={() => toggle(item.id)}
                            className="shrink-0 text-[length:var(--fs-sm)] text-[var(--c-text-tertiary)] hover:text-[var(--c-text)] transition-colors cursor-pointer"
                          >
                            {isOpen ? '收起' : '展开'}
                          </button>
                        </div>
                      </div>
                    </div>
                  </div>
                )
              })}
              {/* 分页尾部：加载中 / 到底提示。到底后不再显示任何占位，避免列表尾部空一块。 */}
              {loadingMore ? (
                <div className="pt-4 text-center text-[length:var(--fs-sm)] text-[var(--c-text-tertiary)]">
                  加载中…
                </div>
              ) : !hasMore && items.length > 0 ? (
                <div className="pt-4 text-center text-[length:var(--fs-xs)] text-[var(--c-text-tertiary)]">
                  没有更多了
                </div>
              ) : null}
            </>
          )}
        </div>
      </div>
    </div>
  )
}
