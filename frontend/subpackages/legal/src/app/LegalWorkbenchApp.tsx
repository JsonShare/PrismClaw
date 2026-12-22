import { useEffect, useRef, useState } from 'react'
import type { WorkbenchPageProps } from '@/domains/registry'
import { reportDomainPage } from '@/domains/nav-bus'
import { ContractReviewPage } from '../pages/ContractReviewPage'
import { DraftPage } from '../pages/DraftPage'
import { KnowledgePage } from '../pages/KnowledgePage'
import { ToolsPage } from '../pages/ToolsPage'
import { CaseBoardPage } from '../pages/case/CaseBoardPage'
import { CaseWorkspace } from '../pages/case/CaseWorkspace'
import { readCaseCoord } from '../pages/case/caseDeepLink'

const DOMAIN_KEY = 'legal'

/**
 * 域内页面清单。
 *
 * 与 `scripts/compile/domains.yaml` 的 menus 一一对应：
 *   draft            文书起草（前端收集 + handoff 给核心会话）
 *   contract_review  合同审查（同为收集 + handoff，按类型进入 contract-review / equity-dispute / due-diligence-team）
 *   knowledge        法律知识库（本域自有后端 + 与核心共用的 china-law-mcp HTTP 实例）
 *   tools            法律工具（纯前端计算，零网络请求）
 *   case             案件看板（多案件入口 + 案件工作区 5 区，深链 caseId/area）
 *
 * 菜单平铺在系统侧栏（`SidebarNav` 按 `group` 分组），点击即切页。
 */
const PAGES = ['draft', 'contract_review', 'tools', 'knowledge', 'case'] as const
type LegalPage = (typeof PAGES)[number]
const DEFAULT_PAGE: LegalPage = 'draft'

function isLegalPage(value: string | null | undefined): value is LegalPage {
  return !!value && (PAGES as readonly string[]).includes(value)
}

function pageFromUrl(): LegalPage | null {
  if (typeof window === 'undefined') return null
  const params = new URLSearchParams(window.location.search)
  if (params.get('domain') !== DOMAIN_KEY) return null
  const page = params.get('page')
  return isLegalPage(page) ? page : null
}

/** case 页二选一：有合法案件坐标（URL 优先、sessionStorage 兜底，§1.4）→ 工作区，否则看板。 */
function caseRouteFromUrl(): 'board' | 'workspace' {
  return readCaseCoord() ? 'workspace' : 'board'
}

/**
 * 域工作台外壳：页切换 + URL 同步 + 侧栏回报。
 *
 * 三件事都只走 `@/domains` 的公开面，不碰核心 store：
 *   - 下行意图：props 的 `page` / `pageNonce`
 *   - 上行回报：`reportDomainPage`
 *   - 深链：自己读写 `?domain=legal&page=draft`
 *
 * `pageFromUrl` / URL 清理 / 回报都按 `active` 泛化，新增第 4 页无需另写一套
 * 页切换逻辑（ADR-V3-03）。
 */
export function LegalWorkbenchApp({ page, pageNonce }: WorkbenchPageProps) {
  // URL 优先保深链；URL 的 domain/page 被域卸载清理后，用下行 page 意图初始化，
  // 避免重挂载首帧退回默认页闪一帧再被 page effect 纠正。
  const [active, setActive] = useState<LegalPage>(() => pageFromUrl() ?? (isLegalPage(page) ? page : DEFAULT_PAGE))
  // case 页的 board/workspace 二选一：进入时按坐标判定（URL 优先、快照兜底）；
  // CaseWorkspace 的「看板」退出按钮经 onExit 切回列表。
  const [caseView, setCaseView] = useState<'board' | 'workspace'>(() => caseRouteFromUrl())

  // 重复点击侧栏同一项时核心只自增 `pageNonce`、`page` 不变。此前的实现只监听
  // `page`，这类点击被静默丢弃，用户填了一半的表单不会回到顶层。这里把
  // `pageNonce` 的递增当成「重置该页」信号：换 `key` 重挂载当前页，页面内部
  // 状态（表单、附件、滚动位置）整体归零。
  const [resetNonce, setResetNonce] = useState(0)
  const lastNonceRef = useRef(pageNonce ?? 0)

  useEffect(() => {
    const next = pageNonce ?? 0
    if (next === lastNonceRef.current) return
    lastNonceRef.current = next
    // 只有「点击的正是当前页」才重置；切页由下面的 page effect 负责。
    if (isLegalPage(page) && page === active) setResetNonce(next)
  }, [pageNonce, page, active])

  // 下行：侧栏点击 → 切页。侧栏对每个菜单（含单菜单域）都渲染成一行，
  // 点击时 `requestDomainPage(domain, page)` 会把意图转成 `page` 传进来。
  useEffect(() => {
    if (!isLegalPage(page)) return
    setActive((prev) => (prev === page ? prev : page))
    // 切回「案件看板」时按坐标判定视图：有坐标（从会话/其他页回来，§1.4）→ 恢复
    // 工作区；无坐标 → 看板列表。坐标本身不在此清，清坐标是看板/退出按钮的职责。
    if (page === 'case') setCaseView(caseRouteFromUrl())
  }, [page])

  // 上行：回报当前页，驱动侧栏高亮
  useEffect(() => {
    reportDomainPage(DOMAIN_KEY, active)
  }, [active])

  // 深链：地址栏跟着页走，刷新与分享都不丢当前页。
  // 卸载时**必须擦掉**：用户在起草页点侧栏「新任务」，域被卸载，参数若留着，
  // 一刷新就被 `ChatPage` 的深链逻辑拽回起草页（那里的 reload 分支只清
  // ?domain/?page——它是兜底，不该由它承担日常清理）。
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
      const search = current.toString()
      window.history.replaceState(
        {},
        '',
        search ? `${window.location.pathname}?${search}` : window.location.pathname,
      )
    }
  }, [active])

  return active === 'knowledge' ? (
    <KnowledgePage key={`knowledge:${resetNonce}`} />
  ) : active === 'tools' ? (
    <ToolsPage key={`tools:${resetNonce}`} />
  ) : active === 'contract_review' ? (
    <ContractReviewPage key={`contract_review:${resetNonce}`} />
  ) : active === 'case' ? (
    caseView === 'workspace' ? (
      <CaseWorkspace key={`case:${resetNonce}`} onExit={() => setCaseView('board')} />
    ) : (
      // onOpen：看板打开案件 → 写坐标后切工作区视图（与 onExit 反向的一对回调）
      <CaseBoardPage key={`case:${resetNonce}`} onOpen={() => setCaseView('workspace')} />
    )
  ) : (
    <DraftPage key={`draft:${resetNonce}`} />
  )
}
