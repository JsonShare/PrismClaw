/**
 * 法律域 · 工作台入口（骨架）
 *
 * 契约：本文件路径与导出名是**全域统一的约定**，由编译器按标准推导
 * （`<分包>/WorkbenchPage.tsx` → 导出 `WorkbenchPage`），无需在 domains.yaml 声明。
 * 必须保持在分包根目录，不可移入 src/；缺失时编译期直接报错。
 *
 * 文件与导出名统一为 `WorkbenchPage`（不带域名前缀）：分包目录本身已表达域，
 * 重复域前缀只会让不同域的入口叫法各不相同。
 *
 * 二级菜单（合同审查 / 合规检查）已平铺到系统左侧栏，
 * 本骨架接受宿主下发的 page 并回显，同时同步到 URL（?domain=legal&page=），
 * 使子页可深链、刷新不丢当前页。切换域时写入本域 domain，并清掉医疗域的详情参数。
 */

import { useEffect, useRef, useState } from 'react'
import { reportDomainPage } from '@/domains/nav-bus'
import type { WorkbenchPageProps } from '@/domains/registry'

const MENU_LABELS: Record<string, string> = {
  contract: '合同审查',
  compliance: '合规检查',
}

const PARAM_DOMAIN = 'domain'
const PARAM_PAGE = 'page'
const DEFAULT_PAGE = 'contract'

function isPageKey(value: string | null): value is string {
  return !!value && Object.prototype.hasOwnProperty.call(MENU_LABELS, value)
}

function parsePage(): string | null {
  if (typeof window === 'undefined') return null
  const params = new URLSearchParams(window.location.search)
  if (params.get(PARAM_DOMAIN) !== 'legal') return null
  const value = params.get(PARAM_PAGE)
  return isPageKey(value) ? value : null
}

/** 写入 URL：标记本域并记录当前页，同时清掉医疗域的详情参数 */
function syncUrl(page: string): void {
  const url = new URL(window.location.href)
  url.searchParams.set(PARAM_DOMAIN, 'legal')
  url.searchParams.set(PARAM_PAGE, page)
  // 医疗的详情态参数要清：否则下次进入医疗域时会被 parseRoute 当成有效详情 id 读出来。
  url.searchParams.delete('mw_patient')
  window.history.replaceState(null, '', url.toString())
}

/**
 * props 统一用核心的 `WorkbenchPageProps`，域内不另起 `XxxWorkbenchPageProps`
 * —— 宿主只按这一份契约下发 page / pageNonce，复制一份只会两边漂移。
 */
export function WorkbenchPage({ page }: WorkbenchPageProps) {
  const [current, setCurrent] = useState<string>(() =>
    isPageKey(page ?? null) ? (page as string) : parsePage() ?? DEFAULT_PAGE,
  )

  // 侧栏下发新意图（含重复点击同一项：值不变时无需动作，页面本身无深层状态）
  useEffect(() => {
    if (!isPageKey(page ?? null) || page === current) return
    setCurrent(page as string)
  }, [page, current])

  // 同步 URL + 回报当前页供侧栏高亮
  const reportedRef = useRef<string | null>(null)
  useEffect(() => {
    syncUrl(current)
    if (reportedRef.current !== current) {
      reportedRef.current = current
      reportDomainPage('legal', current)
    }
  }, [current])

  return (
    <div className="flex-1 min-h-0 flex flex-col items-center justify-center gap-3 px-6 text-center">
      <h1 className="text-[length:var(--fs-xl,20px)] font-semibold text-[var(--c-text)]">
        {MENU_LABELS[current]}
      </h1>
      <p className="text-[length:var(--fs-sm,13px)] text-[var(--c-text-secondary)]">
        智能法律工作台 · 合同审查 · 合规检查
      </p>
      <p className="mt-2 text-[length:var(--fs-xs,12px)] text-[var(--c-text-secondary)]">
        模块骨架已接入，功能建设中
      </p>
    </div>
  )
}

export default WorkbenchPage
