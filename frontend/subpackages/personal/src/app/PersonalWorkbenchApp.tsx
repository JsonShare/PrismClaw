import { useCallback, useEffect, useRef, useState } from 'react'
import type { WorkbenchPageProps } from '@/domains/registry'
import { reportDomainPage } from '@/domains/nav-bus'
import { listWorkspaces } from '../api/client'
import { WritingBoardPage } from '../pages/writing/WritingBoardPage'
import { WritingWorkspace } from '../pages/writing/WritingWorkspace'
import {
  clearWritingCoord,
  readWritingCoord,
  saveWritingCoord,
  writeWritingCoordToUrl,
} from '../pages/writing/writingDeepLink'
import { LoaderCircle, ToastHost } from '../pages/writing/ui'

const DOMAIN_KEY = 'personal'

/**
 * 域内页面清单，与 `scripts/compile/domains.yaml` 的 menus 一一对应：
 *   writing  公众号写作（文章看板 + 写作工作区，深链 articleId）
 */
const PAGES = ['writing'] as const
type PersonalPage = (typeof PAGES)[number]
const DEFAULT_PAGE: PersonalPage = 'writing'

function isPersonalPage(value: string | null | undefined): value is PersonalPage {
  return !!value && (PAGES as readonly string[]).includes(value)
}

function pageFromUrl(): PersonalPage | null {
  if (typeof window === 'undefined') return null
  const params = new URLSearchParams(window.location.search)
  if (params.get('domain') !== DOMAIN_KEY) return null
  const page = params.get('page')
  return isPersonalPage(page) ? page : null
}

/**
 * 域工作台外壳：页切换 + URL 同步 + 侧栏回报（与 LegalWorkbenchApp 同构）。
 *
 * 只走 `@/domains` 公开面，不碰核心 store：
 *   - 下行意图：props 的 `page` / `pageNonce`
 *   - 上行回报：`reportDomainPage`
 *   - 深链：自己读写 `?domain=personal&page=writing&articleId=…`
 *
 * 深链恢复必须先 `listWorkspaces()` 精确校验工作区是否存在（`/files/text` 解析会隐式 mkdir，
 * 不能用来探测），不存在或校验失败一律经 `closeWorkspace()`（先清坐标）回看板。
 */
export function PersonalWorkbenchApp({ page, pageNonce }: WorkbenchPageProps) {
  const [active, setActive] = useState<PersonalPage>(() => pageFromUrl() ?? (isPersonalPage(page) ? page : DEFAULT_PAGE))
  const [articleId, setArticleId] = useState<string | null>(null)
  const [writingView, setWritingView] = useState<'board' | 'workspace'>('board')
  const [booting, setBooting] = useState<boolean>(() => readWritingCoord() !== null)

  // 重复点击侧栏同一项时核心只自增 `pageNonce`：换 `key` 重挂载当前页，内部状态整体归零。
  const [resetNonce, setResetNonce] = useState(0)
  const lastNonceRef = useRef(pageNonce ?? 0)
  const seqRef = useRef(0)
  const mountedRef = useRef(true)

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
      seqRef.current += 1
    }
  }, [])

  const openWorkspace = useCallback((id: string) => {
    saveWritingCoord(id)
    writeWritingCoordToUrl(id)
    setArticleId(id)
    setWritingView('workspace')
  }, [])

  const closeWorkspace = useCallback(() => {
    clearWritingCoord()
    setArticleId(null)
    setWritingView('board')
  }, [])

  /** 按坐标恢复：异步校验工作区存在后才挂载工作区，校验期间展示占位。 */
  const restoreCoord = useCallback(async () => {
    const coord = readWritingCoord()
    const seq = ++seqRef.current
    if (!coord) {
      setArticleId(null)
      setWritingView('board')
      setBooting(false)
      return
    }
    setBooting(true)
    try {
      const list = await listWorkspaces()
      if (!mountedRef.current || seq !== seqRef.current) return
      if (list.some((item) => item.id === coord)) {
        openWorkspace(coord)
      } else {
        closeWorkspace()
      }
    } catch {
      if (!mountedRef.current || seq !== seqRef.current) return
      closeWorkspace()
    } finally {
      if (mountedRef.current && seq === seqRef.current) setBooting(false)
    }
  }, [openWorkspace, closeWorkspace])

  // 初次挂载且下行 page 非本域页面（纯 URL 深链进入）：仍需按坐标恢复。
  useEffect(() => {
    if (!isPersonalPage(page) && readWritingCoord() !== null) void restoreCoord()
    // 仅在挂载时判定一次；后续切页由 [page] 效果负责。
  }, [])

  useEffect(() => {
    const next = pageNonce ?? 0
    if (next === lastNonceRef.current) return
    lastNonceRef.current = next
    if (!isPersonalPage(page) || page !== active) return
    setResetNonce(next)
    // 重复点击当前页：坐标一并清掉，回到看板顶层。
    if (page === 'writing') {
      seqRef.current += 1
      clearWritingCoord()
      setArticleId(null)
      setWritingView('board')
      setBooting(false)
    }
  }, [pageNonce, page, active])

  // 下行：侧栏点击 → 切页；切到「公众号写作」时重新按坐标判定视图。
  useEffect(() => {
    if (!isPersonalPage(page)) return
    setActive((prev) => (prev === page ? prev : page))
    if (page === 'writing') void restoreCoord()
  }, [page, restoreCoord])

  // 上行：回报当前页，驱动侧栏高亮
  useEffect(() => {
    reportDomainPage(DOMAIN_KEY, active)
  }, [active])

  // 深链：地址栏跟着页走；卸载时清掉 domain/page/articleId，保留其它参数。
  useEffect(() => {
    const params = new URLSearchParams(window.location.search)
    if (params.get('domain') !== DOMAIN_KEY || params.get('page') !== active) {
      params.set('domain', DOMAIN_KEY)
      params.set('page', active)
      window.history.replaceState({}, '', `${window.location.pathname}?${params.toString()}`)
    }
    return () => {
      const current = new URLSearchParams(window.location.search)
      if (current.get('domain') !== DOMAIN_KEY) return
      current.delete('domain')
      current.delete('page')
      current.delete('articleId')
      const search = current.toString()
      window.history.replaceState(
        {},
        '',
        search ? `${window.location.pathname}?${search}` : window.location.pathname,
      )
    }
  }, [active])

  return (
    <div className="personal-page">
      {booting ? (
        <div className="board-empty">
          <span className="board-empty__ico">
            <LoaderCircle />
          </span>
          <b>正在打开文章…</b>
        </div>
      ) : writingView === 'workspace' && articleId ? (
        <WritingWorkspace
          key={`writing:${resetNonce}:${articleId}`}
          articleId={articleId}
          onExit={closeWorkspace}
        />
      ) : (
        <WritingBoardPage key={`writing:${resetNonce}`} onOpen={openWorkspace} />
      )}
      <ToastHost />
    </div>
  )
}
