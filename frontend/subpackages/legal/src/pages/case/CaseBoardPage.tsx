import { useCallback, useEffect, useRef, useState } from 'react'
import { ChevronRight, FolderOpen, Plus, Search, Upload, X } from 'lucide-react'
import * as api from '../../api/client'
import type { CaseSummary } from '../../types/case'
import { clearCaseCoord, saveCaseCoord } from './caseDeepLink'
import { ImportModal } from './ImportModal'
import { btn, btnPrimary, CaseStatusTag, formatDateDisplay, muted, useToast } from './ui'

type StatusFilter = 'all' | 'active' | 'archived'

const FILTERS: Array<{ key: StatusFilter; label: string }> = [
  { key: 'all', label: '全部' },
  { key: 'active', label: '办理中' },
  { key: 'archived', label: '已归档' },
]

/** 首屏骨架：避免「加载中…」文字造成的页面空跳（3 张占位卡，与真实网格同列宽）。 */
function SkeletonCards() {
  return (
    <div className="grid grid-cols-1 gap-3.5 md:grid-cols-2 xl:grid-cols-3" aria-hidden="true">
      {[0, 1, 2].map((index) => (
        <div
          key={index}
          className="flex min-h-[132px] animate-pulse flex-col gap-3 rounded-[var(--radius-card)] bg-[var(--legal-surface-2)] p-4"
        >
          <div className="h-[22px] w-1/2 rounded bg-[var(--legal-btn-hover)]" />
          <div className="h-[14px] w-1/3 rounded bg-[var(--legal-btn-hover)]" />
          <div className="mt-auto h-[14px] w-2/3 rounded bg-[var(--legal-btn-hover)]" />
        </div>
      ))}
    </div>
  )
}

/**
 * 案件看板（多案件维护入口）。
 *
 * 侧栏高亮由 LegalWorkbenchApp 统一 `reportDomainPage`；进入本页 = 未选择案件，
 * 清掉残留坐标与快照（§1.4：回看板即离开案件）。打开案件 = 写坐标 + `onOpen`
 * 反向回调切到工作区视图（board↔workspace 由 LegalWorkbenchApp 协调）。
 *
 * 交互约定：搜索 220ms 防抖 + 请求序号丢弃过期响应（快切筛选/连打关键字不闪不串）；
 * 筛选/搜索期间保留上一批结果（刷新失败时错误条浮在旧列表上方，不白屏）；
 * 首屏加载用骨架卡；空态区分「还没有案件」（引导导入/新建）与「筛选无结果」（给清除筛选）。
 */
export function CaseBoardPage({ onOpen }: { onOpen: (caseId: string) => void }) {
  const [status, setStatus] = useState<StatusFilter>('all')
  const [queryInput, setQueryInput] = useState('')
  const [query, setQuery] = useState('')
  const [items, setItems] = useState<CaseSummary[]>([])
  const [loading, setLoading] = useState(true)
  const [loadedOnce, setLoadedOnce] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [importKind, setImportKind] = useState<'import' | 'empty' | null>(null)
  const [toastNode, toast] = useToast()
  const requestSeq = useRef(0)

  // 输入防抖：连打关键字只在停顿时打一次接口
  useEffect(() => {
    const next = queryInput.trim()
    if (next === query) return
    const timer = window.setTimeout(() => setQuery(next), 220)
    return () => window.clearTimeout(timer)
  }, [queryInput, query])

  const load = useCallback(async () => {
    const seq = requestSeq.current + 1
    requestSeq.current = seq
    setLoading(true)
    try {
      const list = await api.fetchCaseList({
        status: status === 'all' ? undefined : status,
        q: query || undefined,
      })
      if (requestSeq.current !== seq) return
      setItems(list)
      setError(null)
    } catch (err) {
      if (requestSeq.current !== seq) return
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      if (requestSeq.current === seq) {
        setLoading(false)
        setLoadedOnce(true)
      }
    }
  }, [status, query])

  useEffect(() => {
    clearCaseCoord()
  }, [])

  useEffect(() => {
    void load()
  }, [load])

  const openCase = (caseId: string) => {
    saveCaseCoord({ caseId, area: 'overview' })
    onOpen(caseId)
  }

  const clearSearch = () => {
    setQueryInput('')
    setQuery('')
  }

  const clearFilters = () => {
    clearSearch()
    setStatus('all')
  }

  // 用输入框此刻的值判断「是否有筛选」，清除按钮/空态提示即时响应，不等防抖
  const hasFilter = status !== 'all' || queryInput.trim() !== ''

  return (
    <div className="legal-page case-page">
      <div className="case-stage flex flex-col gap-4">
        {toastNode}
        {/* 页头两层：第一层 标题 + 页面级动作（导入为主、新建为辅）；
            第二层 列表工具条（状态筛选 + 结果数 + 搜索），动作与筛选不再挤在同一行。 */}
        <div className="flex flex-wrap items-start justify-between gap-3">
          <h1 className="legal-head__title">案件看板</h1>
          <div className="flex flex-wrap items-center gap-2">
            <button type="button" className={btn} onClick={() => setImportKind('empty')}>
              <span className="flex items-center gap-1.5">
                <Plus size={14} aria-hidden="true" /> 新建空案件
              </span>
            </button>
            <button type="button" className={btnPrimary} onClick={() => setImportKind('import')}>
              <span className="flex items-center gap-1.5">
                <Upload size={14} aria-hidden="true" /> 导入案件
              </span>
            </button>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-3">
          <div className="legal-seg legal-seg--case" role="tablist" aria-label="案件状态筛选">
            {FILTERS.map((item) => (
              <button
                key={item.key}
                type="button"
                role="tab"
                aria-selected={status === item.key}
                onClick={() => setStatus(item.key)}
                className={`legal-seg__item${status === item.key ? ' is-active' : ''}`}
              >
                {item.label}
              </button>
            ))}
          </div>
          {loadedOnce && !loading && items.length > 0 && <span className={muted}>共 {items.length} 个</span>}
          <label className="ml-auto flex h-[36px] w-[240px] items-center gap-1.5 rounded-[var(--radius-control)] bg-[var(--legal-surface-2)] px-2.5 focus-within:outline-2 focus-within:outline-offset-2 focus-within:outline-[var(--legal-accent-2)]">
            <Search size={14} className="shrink-0 text-[var(--legal-text-3)]" aria-hidden="true" />
            <input
              value={queryInput}
              onChange={(event) => setQueryInput(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === 'Escape') clearSearch()
              }}
              placeholder="搜索案件名"
              aria-label="搜索案件名"
              className="min-w-0 grow bg-transparent text-[length:var(--fs-sm)] text-[var(--legal-text)] outline-none placeholder:text-[var(--legal-text-3)]"
            />
            {queryInput && (
              <button
                type="button"
                aria-label="清空搜索"
                onClick={clearSearch}
                className="grid h-5 w-5 shrink-0 place-items-center rounded-full text-[var(--legal-text-3)] hover:bg-[var(--legal-btn-hover)] hover:text-[var(--legal-text)]"
              >
                <X size={12} aria-hidden="true" />
              </button>
            )}
          </label>
        </div>

        {error && (
          <div className="flex items-center gap-3 rounded-[var(--radius-control)] bg-[var(--legal-danger-bg)] px-3 py-2 text-[length:var(--fs-sm)] text-[var(--legal-danger)]">
            <span className="min-w-0 grow">{error}</span>
            <button
              type="button"
              className="shrink-0 rounded px-2 py-0.5 font-medium hover:bg-[var(--legal-surface)]"
              onClick={() => void load()}
            >
              重试
            </button>
          </div>
        )}

        {loading && !loadedOnce ? (
          <SkeletonCards />
        ) : items.length === 0 ? (
          error ? null : hasFilter ? (
            <div className="mt-4 flex flex-col items-center gap-3 rounded-[var(--radius-card)] bg-[var(--legal-surface-2)] px-6 py-12 text-center">
              <Search size={22} className="text-[var(--legal-text-3)]" aria-hidden="true" />
              <p className="text-[length:var(--fs-sm)] text-[var(--legal-text-2)]">没有符合条件的案件</p>
              <button type="button" className={btn} onClick={clearFilters}>
                清除筛选
              </button>
            </div>
          ) : (
            <div className="mt-4 flex flex-col items-center gap-3 rounded-[var(--radius-card)] bg-[var(--legal-surface-2)] px-6 py-14 text-center">
              <span className="grid h-12 w-12 place-items-center rounded-full bg-[var(--legal-surface)] text-[var(--legal-text-3)]">
                <FolderOpen size={22} aria-hidden="true" />
              </span>
              <div>
                <p className="text-[length:var(--fs-md)] font-medium text-[var(--legal-text)]">还没有案件</p>
                <p className={`${muted} mt-1`}>导入已有材料开始办理，或先建一个空案件。</p>
              </div>
              <div className="mt-2 flex flex-wrap justify-center gap-2">
                <button type="button" className={btnPrimary} onClick={() => setImportKind('import')}>
                  <span className="flex items-center gap-1.5">
                    <Upload size={14} aria-hidden="true" /> 导入案件
                  </span>
                </button>
                <button type="button" className={btn} onClick={() => setImportKind('empty')}>
                  <span className="flex items-center gap-1.5">
                    <Plus size={14} aria-hidden="true" /> 新建空案件
                  </span>
                </button>
              </div>
            </div>
          )
        ) : (
          <div className="grid grid-cols-1 gap-3.5 md:grid-cols-2 xl:grid-cols-3">
            {items.map((item) => {
              /* 只留有信息量的字段（v3.12 卡片信息分级）：
                 · 办理中 是常态、无区分度，卡片只在「已归档」这个例外态出标签；
                 · 导入案件的案由常与案件名重复（name 由案由派生），重复则不显示；
                 · 阶段未填 不占位；内部技术 id 不进卡片；
                 · 计数只列非零项（全 0 显示「暂无资料」）；待确认 AI 建议是待办动作，单独强调；
                 · 更新时间走案件域统一日期格式（YYYY-MM-DD，去时间/秒）。 */
              const cause = item.cause.trim()
              const stage = item.stage.trim()
              const meta = [cause && cause !== item.name.trim() ? cause : '', stage].filter(Boolean)
              const metrics: Array<[string, number]> = (
                [
                  ['资料', item.counts.materials],
                  ['证据', item.counts.evidence],
                  ['争点', item.counts.issues],
                ] as Array<[string, number]>
              ).filter(([, value]) => value > 0)
              const updated = formatDateDisplay(item.updatedAt)
              const archived = item.status === 'archived'
              return (
                <button
                  key={item.id}
                  type="button"
                  onClick={() => openCase(item.id)}
                  className="group flex min-h-[132px] flex-col gap-2 rounded-[var(--radius-card)] bg-[var(--legal-surface-2)] p-4 text-left transition-[background-color,box-shadow,transform] duration-150 hover:-translate-y-0.5 hover:bg-[var(--legal-btn-hover)] hover:shadow-[0_10px_24px_-16px_rgba(15,23,42,0.35)] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--legal-accent-2)]"
                >
                  <div className="flex items-start justify-between gap-2">
                    <span
                      className={`min-w-0 truncate text-[length:var(--fs-lg)] font-semibold leading-[1.4] ${
                        archived ? 'text-[var(--legal-text-2)]' : 'text-[var(--legal-title)]'
                      }`}
                    >
                      {item.name}
                    </span>
                    <span className="flex shrink-0 items-center gap-1.5">
                      {archived && <CaseStatusTag status={item.status} />}
                      {/* 可进入提示：hover/focus 时右箭头淡入并右移到位 */}
                      <ChevronRight
                        size={16}
                        aria-hidden="true"
                        className="shrink-0 -translate-x-1 text-[var(--legal-text-3)] opacity-0 transition-all duration-150 group-hover:translate-x-0 group-hover:opacity-100 group-focus-visible:translate-x-0 group-focus-visible:opacity-100"
                      />
                    </span>
                  </div>
                  {meta.length > 0 && (
                    <div className="flex flex-wrap items-center gap-x-2 text-[length:var(--fs-xs)] text-[var(--legal-text-3)]">
                      {meta.map((part, index) => (
                        <span key={`${part}-${index}`} className="flex items-center gap-2">
                          {index > 0 && <span aria-hidden="true">·</span>}
                          {part}
                        </span>
                      ))}
                    </div>
                  )}
                  <div className="mt-auto flex flex-wrap items-center gap-x-3 gap-y-1 pt-1.5 text-[length:var(--fs-xs)] text-[var(--legal-text-2)]">
                    {metrics.map(([label, value]) => (
                      <span key={label}>
                        {label}{' '}
                        <b
                          className={`font-semibold ${
                            archived ? 'text-[var(--legal-text-2)]' : 'text-[var(--legal-text)]'
                          }`}
                        >
                          {value}
                        </b>
                      </span>
                    ))}
                    {metrics.length === 0 && <span className="text-[var(--legal-text-3)]">暂无资料</span>}
                    {updated && <span className="ml-auto text-[var(--legal-text-3)]">更新 {updated}</span>}
                  </div>
                </button>
              )
            })}
          </div>
        )}

        {importKind && (
          <ImportModal
            mode={importKind}
            onClose={() => setImportKind(null)}
            onOpenCase={(caseId) => {
              setImportKind(null)
              openCase(caseId)
            }}
            toast={toast}
          />
        )}
      </div>
    </div>
  )
}
