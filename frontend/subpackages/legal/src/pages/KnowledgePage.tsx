import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { ChevronRight, Search, X } from 'lucide-react'
import {
  fetchDocument,
  fetchHealth,
  fetchJob,
  fetchScopes,
  fetchStats,
  startSearch,
} from '../api/knowledge'
import type {
  KbDocument,
  KbHit,
  KbJobView,
  KbScope,
  KbScopeDef,
  KbStats,
} from '../types/knowledge'
import { parseDocBlocks } from '../lib/docBlocks'

/**
 * 法律知识库页。
 *
 * ## 为什么是「提交任务 + 轮询」而不是一次 fetch
 *
 * china-law-mcp 在 1,231,353 个语料文件上跑 `git grep`，实测：
 * 一次全量检索 69 秒（且结果全挤在一个目录），最慢的单目录「地方」15–17 秒。
 * 同步接口体验不可接受，所以后端做成任务，这里每 1.5 秒轮询一次进度。
 * 用户可以切走、切回，任务在服务端继续跑。
 *
 * ## 每个 tab 各自检索自己的目录集合
 *
 * 后端把语料拆成三组顶层目录，对每个目录各发一次检索（`search_scope`）。
 * 因此切 tab 是**重新发起检索**（单 tab 0.2–17 秒），不是一个 job 换视图。
 * 注意：上游是单 worker 串行应答，并发发出的请求实际排队执行、耗时相加。
 *
 * ## 单目录 100 行上限是真实截断
 *
 * 单次最多回 100 行（实测传 `max_results=200` 也只回 100），
 * 命中更多的目录（实测「地方」838 行、案例 669 行）只取前 100。
 * 收录范围条与分组标题必须如实标注「已取回 / 共 N」，
 * 不能假装结果完整。
 *
 * ## 筛选只做「本次已取回的结果内」
 *
 * 左栏分组（法律 / 行政法规 / 地方 · 浙江省 …）是对已取回命中的聚合，
 * 计数只代表这一次取回的部分；「/ 共 N」才是该分类的真实总数。
 */

/**
 * 后端拿不到分类定义时的兜底。字段与 `/api/legal/kb/scopes` 一致。
 *
 * 注意：UI 不提供「搜索类型」下拉。MCP 的 `search_law` 只有 `query` 一个
 * 检索词参数，没有按标题 / 正文 / 发文字号做字段限定的能力。早先版本有过
 * 一个只改显示文字、不影响检索结果的假下拉，已删除。
 */
const SCOPE_FALLBACK: KbScopeDef[] = [
  { key: 'laws', label: '法律法规' },
  { key: 'cases', label: '司法案例' },
  { key: 'legis', label: '立法资料' },
]

/** 目录名 → 展示名。语料目录叫「地方」，用户看到的是「地方性法规」。 */
const DIR_LABEL: Record<string, string> = {
  宪法: '宪法',
  法律: '法律',
  行政法规: '行政法规',
  监察法规: '监察法规',
  部门规章: '部门规章',
  司法解释: '司法解释',
  地方: '地方性法规',
  党内法规: '党内法规',
  规范性文件: '规范性文件',
  法律解释: '法律解释',
  案例: '案例',
  法律文书: '法律文书',
  行政复议决定: '行政复议决定',
  公报: '立法公报',
  决定: '决定',
  修改和废止: '修改和废止',
  条约: '条约',
}

const PREVIEW = 5
const POLL_MS = 2000

type Phase = 'idle' | 'searching' | 'done' | 'failed'

/* ── 小工具 ── */

function highlight(text: string | null | undefined, query: string): React.ReactNode {
  // 防御：MCP 字段类型不稳定（cite 等可能是对象），非字符串一律转成字符串，
  // 否则会触发 `Objects are not valid as a React child` 并整页崩溃。
  const safe = typeof text === 'string' ? text : text == null ? '' : String(text)
  const q = query.trim()
  if (!q) return safe
  const parts: React.ReactNode[] = []
  const lower = safe.toLowerCase()
  const needle = q.toLowerCase()
  let from = 0
  let hit = lower.indexOf(needle)
  let key = 0
  while (hit !== -1) {
    if (hit > from) parts.push(safe.slice(from, hit))
    parts.push(
      <mark className="kb-hl" key={key++}>
        {safe.slice(hit, hit + q.length)}
      </mark>,
    )
    from = hit + q.length
    hit = lower.indexOf(needle, from)
  }
  if (from < safe.length) parts.push(safe.slice(from))
  return parts.length ? parts : safe
}

function groupHits(hits: KbHit[]): Array<{ name: string; items: KbHit[] }> {
  const map = new Map<string, KbHit[]>()
  for (const h of hits) {
    const list = map.get(h.group)
    if (list) list.push(h)
    else map.set(h.group, [h])
  }
  return [...map.entries()].map(([name, items]) => ({ name, items }))
}

/**
 * 稳定唯一 key。
 *
 * 不能只用 `path:line`：实测同一 path 的同一行会在结果里出现两次
 * （MCP 对同一行可能有两条命中记录），React 会刷 48 条
 * `Encountered two children with the same key` 并可能错乱复用 DOM。
 * 这里把它在结果集中的序号也带上，保证唯一。
 */
function hitKey(hit: KbHit, index: number): string {
  return `${hit.path}:${hit.line}:${index}`
}

/* ── 页面 ── */

export function KnowledgePage() {
  const [scopes, setScopes] = useState<KbScopeDef[]>(SCOPE_FALLBACK)
  const [scope, setScope] = useState<KbScope>('laws')
  const [query, setQuery] = useState('')
  const [submitted, setSubmitted] = useState('')

  const [phase, setPhase] = useState<Phase>('idle')
  const [job, setJob] = useState<KbJobView | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [elapsed, setElapsed] = useState(0)

  const [selectedGroups, setSelectedGroups] = useState<Set<string>>(new Set())
  const [view, setView] = useState<'groups' | 'list'>('groups')
  const [activeGroup, setActiveGroup] = useState<string | null>(null)
  const [page, setPage] = useState(1)

  const [doc, setDoc] = useState<KbDocument | null>(null)
  const [docLoading, setDocLoading] = useState(false)
  const [docLoadingMore, setDocLoadingMore] = useState(false)
  const [docError, setDocError] = useState<string | null>(null)

  // 只记「可用 / 不可用」，不保存探测地址或底层错误文本：
  // 页面只对用户交代功能是否可用，不暴露服务地址、端口、传输方式等实现细节。
  const [svcDown, setSvcDown] = useState(false)
  // 语料规模：索引不可用时 available=false，此时只显示目录名、不显示数量
  const [stats, setStats] = useState<KbStats | null>(null)

  const jobIdRef = useRef<string | null>(null)
  // 检索发起序号：仲裁「连点搜索 / 连切 tab」时多个在途请求的归属
  const seqRef = useRef(0)
  const pollRef = useRef<number | null>(null)
  const tickRef = useRef<number | null>(null)

  /* 分类定义 + 探活，进页各做一次 */
  useEffect(() => {
    let alive = true
    fetchScopes()
      .then((list) => {
        if (alive && list.length) setScopes(list)
      })
      .catch(() => {
        /* 拿不到就用本地兜底，不阻塞页面 */
      })
    fetchHealth()
      .then((h) => {
        if (alive) setSvcDown(!h.available)
      })
      .catch(() => {
        if (alive) setSvcDown(true)
      })
    fetchStats()
      .then((s) => {
        if (alive) setStats(s)
      })
      .catch(() => {
        /* 拿不到规模就只显示目录名，不阻塞页面 */
      })
    return () => {
      alive = false
    }
  }, [])

  /* 轮询 + 秒表 */
  const stopTimers = useCallback(() => {
    if (pollRef.current !== null) {
      window.clearInterval(pollRef.current)
      pollRef.current = null
    }
    if (tickRef.current !== null) {
      window.clearInterval(tickRef.current)
      tickRef.current = null
    }
  }, [])

  useEffect(() => stopTimers, [stopTimers])

  const poll = useCallback(
    async (jobId: string) => {
      try {
        const v = await fetchJob(jobId)
        // 竞态防护：用户可能在本次请求在途时又发起了一次检索（连点搜索 /
        // 连续切 tab），旧 job 的响应晚到会把新界面覆盖成旧结果。
        // jobIdRef 始终指向「当前有效」的 job，不匹配就丢弃这次响应。
        if (jobIdRef.current !== jobId) return
        setJob(v)
        if (v.status === 'succeeded') {
          stopTimers()
          setPhase('done')
        } else if (v.status === 'failed') {
          stopTimers()
          setPhase('failed')
          setError(v.error || '检索失败')
        }
      } catch (e) {
        if (jobIdRef.current !== jobId) return
        stopTimers()
        setPhase('failed')
        setError((e as Error).message)
      }
    },
    [stopTimers],
  )

  /** 发起一次检索。`sc` 显式传入，避免切 tab 时读到旧 state。 */
  const launch = useCallback(
    async (q: string, sc: KbScope) => {
      stopTimers()
      // 立刻作废旧 job 的轮询权，避免 startSearch 在途时旧响应落到新界面
      jobIdRef.current = null
      // 连点搜索 / 连续切 tab 会有多个 startSearch 同时在途，后返回的不一定
      // 是后发起的。用自增序号仲裁：只有最新一次发起的才能认领 job。
      const seq = ++seqRef.current
      setPhase('searching')
      setError(null)
      setJob(null)
      setDoc(null)
      setSelectedGroups(new Set())
      setView('groups')
      setActiveGroup(null)
      setPage(1)
      setSubmitted(q)
      setElapsed(0)

      const startedAt = Date.now()
      tickRef.current = window.setInterval(() => {
        setElapsed(Math.floor((Date.now() - startedAt) / 1000))
      }, 500)

      try {
        const res = await startSearch(q, sc)
        if (seq !== seqRef.current) return // 已被更新的一次检索取代
        jobIdRef.current = res.job_id
        pollRef.current = window.setInterval(() => {
          void poll(res.job_id)
        }, res.poll_interval_ms || POLL_MS)
        void poll(res.job_id)
      } catch (e) {
        if (seq !== seqRef.current) return
        stopTimers()
        setPhase('failed')
        setError((e as Error).message)
      }
    },
    [poll, stopTimers],
  )

  const runSearch = useCallback(() => {
    const q = query.trim()
    if (q) void launch(q, scope)
  }, [query, scope, launch])

  /* 切 tab：每个 tab 检索各自的目录集合，所以必须重新检索。
     已有关键词就自动重检，否则回到空态。 */
  const switchScope = useCallback(
    (next: KbScope) => {
      if (next === scope) return
      setScope(next)
      jobIdRef.current = null
      if (submitted) void launch(submitted, next)
      else {
        stopTimers()
        setPhase('idle')
        setJob(null)
        setSelectedGroups(new Set())
        setView('groups')
        setActiveGroup(null)
        setPage(1)
      }
    },
    [scope, submitted, launch, stopTimers],
  )

  /* 打开原文 */
  const openDoc = useCallback(async (hit: KbHit) => {
    setDoc({
      path: hit.path,
      title: hit.title,
      provision: hit.provision,
      text: '',
      text_part: null,
      citation: { text: '', as_of: '', raw: '' },
      official_url: '',
      version_date: '',
      version_law: '',
      as_of: '',
      in_force: null,
      why: '',
      caveats: [],
      changes_count: null,
    })
    setDocLoading(true)
    setDocError(null)
    try {
      const d = await fetchDocument(hit.path)
      setDoc(d)
    } catch (e) {
      setDocError((e as Error).message)
    } finally {
      setDocLoading(false)
    }
  }, [])

  /**
   * 长文续读。
   *
   * MCP 对超长文件只返回前一段（实测 57,589 字符的案例首段给 39,963），
   * `text_part.next_offset` 就是继续读的起点。追加而不是替换，
   * 否则用户读到一半会跳回开头。
   */
  const loadMoreDoc = useCallback(async () => {
    const next = doc?.text_part?.next_offset
    if (!doc || next == null || docLoadingMore) return
    setDocLoadingMore(true)
    try {
      const d = await fetchDocument(doc.path, next)
      // 合并：保留首段已有的元信息，只把正文与分片游标换成本次的
      setDoc((prev) =>
        prev
          ? {
              ...prev,
              text: prev.text + (d.text || ''),
              text_part: d.text_part,
            }
          : d,
      )
    } catch (e) {
      setDocError((e as Error).message)
    } finally {
      setDocLoadingMore(false)
    }
  }, [doc, docLoadingMore])

  useEffect(() => {
    if (!doc) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setDoc(null)
    }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [doc])

  /* 本地聚合：已取回的命中 → 分组 */
  const allHits = job?.hits ?? []
  const visibleHits = useMemo(
    () =>
      selectedGroups.size === 0
        ? allHits
        : allHits.filter((h) => selectedGroups.has(h.group)),
    [allHits, selectedGroups],
  )
  const groups = useMemo(() => groupHits(visibleHits), [visibleHits])
  const groupCounts = useMemo(() => {
    const m = new Map<string, number>()
    for (const h of allHits) m.set(h.group, (m.get(h.group) ?? 0) + 1)
    return [...m.entries()].sort((a, b) => b[1] - a[1])
  }, [allHits])

  /**
   * 当前 tab 的收录总量（各顶层目录条文文件数之和）。
   *
   * 只统计本 tab 的 `top_dirs`，不是全语料——「法律法规」tab 说 1,230,998
   * 会把案例、公报也算进去，用户会以为这个 tab 有那么多。索引不可用时
   * 返回 undefined，此时不显示汇总，绝不编造。
   */
  const scopeTotal = useMemo(() => {
    if (!stats?.available || !stats.dir_counts) return undefined
    const dirs = scopes.find((s) => s.key === scope)?.top_dirs ?? []
    if (!dirs.length) return undefined
    let sum = 0
    let seen = false
    for (const d of dirs) {
      const n = stats.dir_counts[d]
      if (typeof n === 'number') {
        sum += n
        seen = true
      }
    }
    return seen ? sum : undefined
  }, [stats, scopes, scope])

  /**
   * 某分组在语料里的真实命中总数（含未取回部分）。
   *
   * 只有分组名与顶层目录名**完全一致**时才给数字。
   *
   * 「地方 · 浙江省」这类带二级后缀的分组必须返回 undefined：语料是按
   * 「地方」整个目录统计的（实测 838 行），这个数不是浙江省的行数。
   * 早先版本按「·」切分回查，导致 31 个省份都显示「/ 共 838」——
   * 数字看着精确，实际是错的，比不显示更糟。
   */
  const dirTotalOf = useCallback(
    (group: string): number | undefined => {
      if (group.includes(' · ')) return undefined
      const t = job?.dir_totals?.[group]
      return typeof t === 'number' && t > 0 ? t : undefined
    },
    [job],
  )

  const toggleGroup = (name: string) => {
    setSelectedGroups((prev) => {
      const next = new Set(prev)
      if (next.has(name)) next.delete(name)
      else next.add(name)
      return next
    })
    setPage(1)
  }

  const searching = phase === 'searching'

  return (
    // 必须同时挂 legal-page：--legal-* 令牌定义在 `.legal-page` 上，
    // 只写 kb-page 会导致所有变量为空（实测选中 tab 变透明）。
    <div className="legal-page kb-page">
      <div className="kb-stage">
        <header className="legal-head">
          <h1 className="legal-head__title">法律知识库</h1>
        </header>

        {/* 语料分类：样式与起草 / 工具页共用 .legal-seg，见 legal.css */}
        <nav className="legal-seg legal-seg--kb" role="tablist" aria-label="收录分类">
          {scopes.map((s) => (
            <button
              key={s.key}
              type="button"
              role="tab"
              aria-selected={s.key === scope}
              className={`legal-seg__item${s.key === scope ? ' is-active' : ''}`}
              onClick={() => switchScope(s.key)}
            >
              {s.label}
            </button>
          ))}
        </nav>

        {/* 搜索条 */}
        <div className="kb-search-row">
          <div className="kb-search-bar">
            <input
              className="kb-search-input"
              type="text"
              value={query}
              placeholder={
                scope === 'laws'
                  ? '请输入法律法规关键词'
                  : scope === 'cases'
                    ? '请输入案例名称、案号或文书关键词'
                    : '请输入文件名、文号或正文关键词'
              }
              onChange={(e) => setQuery(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && !searching) runSearch()
              }}
            />
            <button
              type="button"
              className="kb-search-submit"
              onClick={runSearch}
              disabled={searching || !query.trim()}
            >
              <Search size={16} />
              {searching ? '检索中' : '检索'}
            </button>
          </div>
        </div>

        {/* 收录范围 / 服务状态 */}
        {svcDown ? (
          <div className="kb-note is-warn">
            <span className="kb-note__label">服务未就绪</span>
            法律知识库暂时无法访问，请稍后重试。
          </div>
        ) : (
          <div className="kb-note">
            <span className="kb-note__label">收录范围</span>
            {scopeTotal != null && (
              <span className="kb-note__total">
                共 <strong>{scopeTotal.toLocaleString()}</strong> 份条文文件
              </span>
            )}
            <span className="kb-note__scope">
              {(scopes.find((s) => s.key === scope)?.top_dirs ?? []).map((dir) => {
                const n = stats?.available ? stats.dir_counts?.[dir] : undefined
                return (
                  <span className="kb-note__dir" key={dir}>
                    {DIR_LABEL[dir] ?? dir}
                    {n != null && (
                      <span className="kb-note__num">{n.toLocaleString()}</span>
                    )}
                  </span>
                )
              })}
            </span>
            {job?.corpus_total_lines != null && (
              <>
                {' '}
                本次命中 {job.corpus_total_exact ? '' : '至少 '}
                {job.corpus_total_lines.toLocaleString()} 行
                {job.corpus_provision_count != null &&
                  `、${job.corpus_provision_count.toLocaleString()} 部（条）文件`}
                ，已取回 {allHits.length} 行。
              </>
            )}
            {job?.truncated_dirs?.length ? (
              <span style={{ color: 'var(--legal-warn-text)' }}>
                「{job.truncated_dirs.join('、')}」命中超过单次上限（100 行），
                结果已截断，请用更精确的关键词。
              </span>
            ) : null}
            {job?.failed_dirs?.length ? (
              <span style={{ color: 'var(--legal-danger)' }}>
                「{job.failed_dirs.join('、')}」检索失败，结果不含这些分类。
              </span>
            ) : null}
          </div>
        )}

        {/* 主区 */}
        <div className="kb-main">
          <aside className="kb-facet-col">
            <div className="kb-facet-group">
              <div className="kb-facet-head">
                <span className="kb-facet-head__bar" aria-hidden="true" />
                结果分组
              </div>
              {groupCounts.length === 0 ? (
                <div className="kb-facet-empty">
                  {phase === 'idle' ? '检索后显示分组' : '暂无可分组的结果'}
                </div>
              ) : (
                groupCounts.map(([name, count]) => (
                  <div className="kb-facet-row" key={name}>
                    <label className="kb-facet-check">
                      <input
                        type="checkbox"
                        checked={selectedGroups.has(name)}
                        onChange={() => toggleGroup(name)}
                      />
                      <span className="kb-facet-box" aria-hidden="true" />
                      <span className="kb-facet-label" title={name}>
                        {name}
                      </span>
                    </label>
                    <span className="kb-facet-count">({count})</span>
                  </div>
                ))
              )}
            </div>
          </aside>

          <section className="kb-result-col">
            {phase === 'idle' && (
              <div className="kb-empty">
                <h3>输入关键词开始检索</h3>
                <p>例如「违约金」「劳动合同」「侵权责任」</p>
              </div>
            )}

            {searching && (
              <div className="kb-empty">
                <div className="kb-spinner" />
                <h3>正在检索…</h3>
                <p>
                  已用 {elapsed} 秒{job?.stage ? ` · ${job.stage}` : ''}
                </p>
              </div>
            )}

            {phase === 'failed' && (
              <div className="kb-empty">
                <h3>检索未完成</h3>
                <p>{error}</p>
              </div>
            )}

            {phase === 'done' && allHits.length === 0 && (
              <div className="kb-empty">
                <h3>未找到匹配的{scope === 'laws' ? '法条' : scope === 'cases' ? '案例' : '资料'}</h3>
                <p>试试更换关键词，或切换到其它分类</p>
              </div>
            )}

            {phase === 'done' && allHits.length > 0 && view === 'groups' && (
              <>
                <div className="kb-result-toolbar">
                  <span>
                    当前分类命中 <b>{allHits.length}</b> 行，分{' '}
                    {groups.length} 组
                  </span>
                  <span>检索耗时 {job?.elapsed_s ?? elapsed} 秒</span>
                </div>
                {groups.map((g, gi) => {
                  const shown = g.items.slice(0, PREVIEW)
                  const corpusTotal = dirTotalOf(g.name)
                  // 只在「语料里确实更多」时标注总数，否则「（5）」会让人
                  // 以为语料只有 5 条
                  const totalLabel =
                    corpusTotal && corpusTotal > g.items.length
                      ? ` / 共 ${corpusTotal.toLocaleString()}`
                      : ''
                  return (
                    <div
                      className="kb-group"
                      key={g.name}
                      style={{ animationDelay: `${gi * 40}ms` }}
                    >
                      <div className="kb-group__head">
                        <div className="kb-group__title">
                          {g.name}
                          <span className="kb-group__count">
                            （{g.items.length}
                            {totalLabel}）
                          </span>
                        </div>
                        {g.items.length > PREVIEW && (
                          <button
                            type="button"
                            className="kb-group__more"
                            onClick={() => {
                              setActiveGroup(g.name)
                              setView('list')
                              setPage(1)
                            }}
                          >
                            查看更多
                            <ChevronRight size={12} />
                          </button>
                        )}
                      </div>
                      <div className="kb-group__body">
                        {shown.map((h, i) => (
                          <HitRow
                            key={hitKey(h, i)}
                            hit={h}
                            query={submitted}
                            onOpen={openDoc}
                          />
                        ))}
                      </div>
                    </div>
                  )
                })}
              </>
            )}

            {phase === 'done' && allHits.length > 0 && view === 'list' && (
              <ListView
                hits={visibleHits}
                activeGroup={activeGroup}
                query={submitted}
                page={page}
                onPage={setPage}
                onBack={() => {
                  setView('groups')
                  setActiveGroup(null)
                }}
                onOpen={openDoc}
                dirTotalOf={dirTotalOf}
              />
            )}
          </section>
        </div>
      </div>

      {doc && (
        <DocReader
          doc={doc}
          loading={docLoading}
          error={docError}
          query={submitted}
          onClose={() => setDoc(null)}
          onLoadMore={loadMoreDoc}
          loadingMore={docLoadingMore}
        />
      )}
    </div>
  )
}

/* ── 条目 ── */

function HitRow({
  hit,
  query,
  onOpen,
}: {
  hit: KbHit
  query: string
  onOpen: (hit: KbHit) => void
}) {
  return (
    <div className="kb-hit" onClick={() => onOpen(hit)} role="button" tabIndex={0}
      onKeyDown={(e) => {
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault()
          onOpen(hit)
        }
      }}
    >
      <div className="kb-hit__title">
        <span className="kb-hit__name">{highlight(hit.title, query)}</span>
        {hit.provision && <span className="kb-hit__provision">{hit.provision}</span>}
      </div>
      {hit.text && <div className="kb-hit__snippet">{highlight(hit.text, query)}</div>}
      <div className="kb-hit__meta">
        <span>{hit.group}</span>
        <span className="sep">|</span>
        <span>第 {hit.line} 行</span>
      </div>
    </div>
  )
}

/* ── 列表页 ── */

function ListView({
  hits,
  activeGroup,
  query,
  page,
  onPage,
  onBack,
  onOpen,
  dirTotalOf,
}: {
  hits: KbHit[]
  activeGroup: string | null
  query: string
  page: number
  onPage: (p: number) => void
  onBack: () => void
  onOpen: (hit: KbHit) => void
  dirTotalOf: (group: string) => number | undefined
}) {
  const list = activeGroup ? hits.filter((h) => h.group === activeGroup) : hits
  const pageSize = PREVIEW
  const totalPages = Math.max(1, Math.ceil(list.length / pageSize))
  const cur = Math.min(page, totalPages)
  const start = (cur - 1) * pageSize
  const pageItems = list.slice(start, start + pageSize)
  const grouped = groupHits(pageItems)

  // 语料里该组真实总数；列表只装了取回的部分
  const corpusTotal = activeGroup ? dirTotalOf(activeGroup) : undefined

  const nums = new Set<number>([1, totalPages, cur - 1, cur, cur + 1])
  if (cur <= 3) [2, 3, 4].forEach((n) => nums.add(n))
  if (cur >= totalPages - 2)
    [totalPages - 1, totalPages - 2, totalPages - 3].forEach((n) => nums.add(n))
  const seq = [...nums].filter((n) => n >= 1 && n <= totalPages).sort((a, b) => a - b)

  return (
    <>
      <div className="kb-list-head">
        <div className="kb-list-head__left">
          <button type="button" className="kb-list-back" onClick={onBack} aria-label="返回分组">
            <ChevronRight size={14} style={{ transform: 'rotate(180deg)' }} />
          </button>
          <span className="kb-list-total">
            {activeGroup ? `${activeGroup}：` : ''}已取回<b>{list.length.toLocaleString()}</b>行
            {corpusTotal && corpusTotal > list.length
              ? `（共 ${corpusTotal.toLocaleString()} 行，超出单次上限未全部取回）`
              : ''}
          </span>
        </div>
      </div>

      {grouped.map((g) => (
        <div className="kb-group" key={g.name}>
          <div className="kb-group__head">
            <div className="kb-group__title">
              {g.name}
              <span className="kb-group__count">（{g.items.length}）</span>
            </div>
          </div>
          <div className="kb-group__body">
            {g.items.map((h, i) => (
              <HitRow key={hitKey(h, i)} hit={h} query={query} onOpen={onOpen} />
            ))}
          </div>
        </div>
      ))}

      {totalPages > 1 && (
        <div className="kb-pager">
          <button type="button" disabled={cur === 1} onClick={() => onPage(cur - 1)}>
            ‹
          </button>
          {seq.map((n, i) => (
            <span key={n} style={{ display: 'contents' }}>
              {i > 0 && n - seq[i - 1] > 1 && <span className="kb-pager__gap">…</span>}
              <button
                type="button"
                className={n === cur ? 'is-active' : ''}
                onClick={() => onPage(n)}
              >
                {n}
              </button>
            </span>
          ))}
          <button type="button" disabled={cur === totalPages} onClick={() => onPage(cur + 1)}>
            ›
          </button>
        </div>
      )}
    </>
  )
}

/* ── 原文阅读器 ── */

function DocReader({
  doc,
  loading,
  error,
  query,
  onClose,
  onLoadMore,
  loadingMore,
}: {
  doc: KbDocument
  loading: boolean
  error: string | null
  query: string
  onClose: () => void
  onLoadMore: () => void
  loadingMore: boolean
}) {
  // 标题与条号都由后端领域层算（处理了 `全文.md` → 上级目录名的兜底）。
  // 早先前端自己 split('/').pop()，公报里大量文件会被显示成「全文」。
  const title = doc.title || doc.path.split('/').pop()?.replace(/\.md$/, '') || doc.path
  const blocks = useMemo(() => {
    const list = parseDocBlocks(doc.text)
    // 案例类正文首块是 `# 案名`，文字与页头标题完全相同（实测
    // 婚姻家庭纠纷典型案例）。保留会在标题下再重复一遍，去掉。
    const first = list[0]
    if (first?.kind === 'heading' && first.level === 1 && first.text.trim() === title.trim()) {
      return list.slice(1)
    }
    return list
  }, [doc.text, title])
  const [citeOpen, setCiteOpen] = useState(false)
  const canLoadMore = doc.text_part?.next_offset != null

  return (
    <>
      <div className="kb-scrim" onClick={onClose} />
      <div className="kb-modal" role="dialog" aria-modal="true">
        <div className="kb-reader-head">
          <h2 className="kb-reader-title">
            {title}
            {doc.provision && <span className="kb-reader-prov">{doc.provision}</span>}
          </h2>
          <button type="button" className="kb-reader-close" onClick={onClose} aria-label="关闭">
            <X size={18} />
          </button>
        </div>

        <div className="kb-reader-body">
          <aside className="kb-reader-side">
            {doc.caveats.length > 0 && (
              <details className="kb-toc-card kb-caveats">
                <summary className="kb-toc-head">
                  <span className="kb-toc-bar" aria-hidden="true" />
                  <span className="kb-toc-title">
                    版本校验说明
                    <span className="kb-caveats__count">{doc.caveats.length}</span>
                  </span>
                </summary>
                <div className="kb-toc-body">
                  {/* 这些文本由 MCP 直接给出，是英文（内容为「记录截止到哪天、
                      最后与官方站点核对于何时、可能缺哪些后续变更」）。
                      不翻译：法律时效表述一旦意译失真，比看不懂更危险。 */}
                  <p className="kb-caveats__note">以下为原始说明（英文），未经翻译，仅供核对</p>
                  {doc.caveats.map((c, i) => (
                    <div key={i} style={{ marginBottom: 6 }}>
                      {c}
                    </div>
                  ))}
                </div>
              </details>
            )}
          </aside>

          <main className="kb-reader-main">
            {/* 引用条：法律人要抄进文书的就是这一行，单独提出来并可一键复制 */}
            {doc.citation?.text && (
              <div className="kb-cite">
                <div className="kb-cite__label">规范引用</div>
                <div className="kb-cite__text">{doc.citation.text}</div>
                <div className="kb-cite__ops">
                  {doc.citation.as_of && (
                    <span className="kb-cite__asof">基准日 {doc.citation.as_of}</span>
                  )}
                  <button
                    type="button"
                    className="kb-cite__copy"
                    onClick={() => {
                      void navigator.clipboard?.writeText(doc.citation.text)
                    }}
                  >
                    复制
                  </button>
                </div>
                {/* MCP 原始 pincite 是英文机器串（案例类实测 2,705 字符），
                    不适合直接展示，折叠起来仅供核对。 */}
                {doc.citation.raw && doc.citation.raw !== doc.citation.text && (
                  <details className="kb-cite__raw" open={citeOpen} onToggle={(e) =>
                    setCiteOpen((e.currentTarget as HTMLDetailsElement).open)
                  }>
                    <summary>原始引用串（英文原文）</summary>
                    <div className="kb-cite__raw-body">{doc.citation.raw}</div>
                  </details>
                )}
              </div>
            )}

            <div className="kb-reader-meta">
              <div className="kb-meta-item">
                <span className="k">该时点状态：</span>
                <span className="v">
                  {doc.in_force === true
                    ? '该时点有生效版本'
                    : doc.in_force === false
                      ? '该时点无生效版本'
                      : '--'}
                </span>
              </div>
              {/* 这里刻意不写「现行有效 / 已失效」。
                  MCP 的 in_force 实测是「该文件在查询日期是否存在生效版本」，
                  不是「这部法律现在是否仍有效」——已被民法典取代的《合同法》
                  依然返回 true。写成「已失效」是错误的法律判断。
                  真正的原因由 MCP 的 why 给出（尚未生效 / 已被移除 等），原样展示。 */}
              {doc.why && (
                <div className="kb-meta-item kb-meta-item--wide">
                  <span className="k">原因：</span>
                  <span className="v">{doc.why}</span>
                </div>
              )}
              <div className="kb-meta-item">
                <span className="k">数据时点：</span>
                <span className="v">{doc.as_of || '--'}</span>
              </div>
              <div className="kb-meta-item">
                <span className="k">该版本生效日：</span>
                <span className="v">{doc.version_date || '--'}</span>
              </div>
              <div className="kb-meta-item">
                <span className="k">来源版本：</span>
                <span className="v" title={doc.version_law}>
                  {doc.version_law || '--'}
                </span>
              </div>
              <div className="kb-meta-item">
                <span className="k">变更次数：</span>
                <span className="v">{doc.changes_count ?? '--'}</span>
              </div>
              <div className="kb-meta-item">
                <span className="k">官方来源：</span>
                <span className="v">
                  {doc.official_url ? (
                    <a
                      className="kb-meta-link"
                      href={doc.official_url}
                      target="_blank"
                      rel="noreferrer"
                    >
                      查看原文 &gt;&gt;
                    </a>
                  ) : (
                    '--'
                  )}
                </span>
              </div>
            </div>

            {loading && (
              <div className="kb-empty">
                <div className="kb-spinner" />
                <h3>正在读取原文…</h3>
                <p>单篇读取约 1–2 秒</p>
              </div>
            )}
            {error && (
              <div className="kb-empty">
                <h3>读取失败</h3>
                <p>{error}</p>
              </div>
            )}
            {!loading && !error && (
              <article className="kb-reader-doc">
                {blocks.length ? (
                  blocks.map((b, i) =>
                    b.kind === 'heading' ? (
                      <h3 key={i} className={`kb-doc-h kb-doc-h--${b.level}`}>
                        {highlight(b.text, query)}
                      </h3>
                    ) : (
                      <p key={i}>{highlight(b.text, query)}</p>
                    ),
                  )
                ) : (
                  // 绝大多数「空正文」不是真空文件，而是 MCP 在该时点没有这个
                  // 路径的生效版本（实测：全文.md 不存在，why 会说明并给相近路径）。
                  // 直接写「正文为空」会让用户以为文件被清空，必须区分开。
                  <p className="kb-doc-empty">
                    {doc.why ? doc.why : '（该文件在该时点没有可读正文）'}
                  </p>
                )}
              </article>
            )}

            {canLoadMore && (
              <div className="kb-reader-more">
                <button type="button" onClick={onLoadMore} disabled={loadingMore}>
                  {loadingMore
                    ? '加载中…'
                    : `继续加载（已读 ${
                        // 每段都是 MCP 按字符切分的，用 next_offset 回推当前进度
                        doc.text_part?.next_offset?.toLocaleString() ?? '?'
                      } / ${doc.text_part?.chars?.toLocaleString() ?? '?'} 字符）`}
                </button>
              </div>
            )}
            {!canLoadMore && doc.text_part?.chars != null && doc.text_part.chars > 0 && (
              <div className="kb-reader-foot">已全部加载（共 {doc.text_part.chars.toLocaleString()} 字符）</div>
            )}
          </main>
        </div>
      </div>
    </>
  )
}
