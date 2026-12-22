import { useEffect, useRef, useState } from 'react'
import type { WorkbenchPageProps } from '@/domains/registry'
import { reportDomainPage } from '@/domains/nav-bus'
import { RecordPage } from '../pages/RecordPage'
import { TranslatePage } from '../pages/TranslatePage'

const DOMAIN_KEY = 'medical'

/**
 * 域内页面清单。
 *
 * 与 `scripts/compile/domains.yaml` 的 menus 一一对应：
 *   translate  医学翻译（收集原文 + 方向，handoff 给 translation-med）
 *   record     智能病历（收集资料，handoff 给 record-med）
 *
 * 菜单平铺在系统侧栏（`SidebarNav` 按 `group` 分组），点击即切页。
 */
const PAGES = ['translate', 'record'] as const
type MedicalPage = (typeof PAGES)[number]
const DEFAULT_PAGE: MedicalPage = 'translate'

function isMedicalPage(value: string | null | undefined): value is MedicalPage {
  return !!value && (PAGES as readonly string[]).includes(value)
}

function pageFromUrl(): MedicalPage | null {
  if (typeof window === 'undefined') return null
  const params = new URLSearchParams(window.location.search)
  if (params.get('domain') !== DOMAIN_KEY) return null
  const page = params.get('page')
  return isMedicalPage(page) ? page : null
}

/**
 * 域工作台外壳：页切换 + URL 同步 + 侧栏回报。
 *
 * 三件事都只走 `@/domains` 的公开面，不碰核心 store：
 *   - 下行意图：props 的 `page` / `pageNonce`
 *   - 上行回报：`reportDomainPage`
 *   - 深链：自己读写 `?domain=medical&page=translate`
 *
 * 默认页选 `translate`：翻译是已上线功能，从侧栏进来先看到它；病历是新功能，
 * 从菜单点进去。
 */
export function MedicalWorkbenchApp({ page, pageNonce }: WorkbenchPageProps) {
  // URL 优先保深链；URL 的 domain/page 被域卸载清理后，用下行 page 意图初始化，
  // 避免重挂载首帧退回默认页闪一帧再被 page effect 纠正。
  const [active, setActive] = useState<MedicalPage>(() => pageFromUrl() ?? (isMedicalPage(page) ? page : DEFAULT_PAGE))

  // 重复点击侧栏同一项时核心只自增 `pageNonce`、`page` 不变。此前的实现只监听
  // `page`，这类点击被静默丢弃，用户填了一半的表单不会回到顶层。这里把
  // `pageNonce` 的递增当成「重置该页」信号：换 `key` 重挂载当前页，页面内部
  // 状态（正文、附件、滚动位置）整体归零。
  const [resetNonce, setResetNonce] = useState(0)
  const lastNonceRef = useRef(pageNonce ?? 0)

  useEffect(() => {
    const next = pageNonce ?? 0
    if (next === lastNonceRef.current) return
    lastNonceRef.current = next
    // 只有「点击的正是当前页」才重置；切页由下面的 page effect 负责。
    if (isMedicalPage(page) && page === active) setResetNonce(next)
  }, [pageNonce, page, active])

  // 下行：侧栏点击 → 切页。侧栏对每个菜单（含单菜单域）都渲染成一行，
  // 点击时 `requestDomainPage(domain, page)` 会把意图转成 `page` 传进来。
  useEffect(() => {
    if (!isMedicalPage(page)) return
    setActive((prev) => (prev === page ? prev : page))
  }, [page])

  // 上行：回报当前页，驱动侧栏高亮
  useEffect(() => {
    reportDomainPage(DOMAIN_KEY, active)
  }, [active])

  // 深链：地址栏跟着页走，刷新与分享都不丢当前页。
  // 卸载时**必须擦掉**：用户在翻译页点侧栏「新任务」，域被卸载，参数若留着，
  // 一刷新就被 `ChatPage` 的深链逻辑拽回翻译页（那里的 reload 分支只清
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

  return active === 'record' ? (
    <RecordPage key={`record:${resetNonce}`} />
  ) : (
    <TranslatePage key={`translate:${resetNonce}`} />
  )
}
