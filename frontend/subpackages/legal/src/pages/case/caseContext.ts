import { createContext, useContext } from 'react'
import type { CaseDetail, CasePatch } from '../../types/case'
import type { CaseArea } from './caseDeepLink'

/**
 * 域内写串行锁：同一时刻只放行一个写请求，后到者等前者完成再执行。
 *
 * 模块级 promise chain（跨组件挂载仍生效）——PATCH 数组按整体替换，
 * 并发写会互相抹掉/复活数据（如 pull 进行中点「标记已整理」）。
 * 注意：`fn` 内不得再调 `withWriteLock`（同一队列会自锁）。
 */
let writeChain: Promise<unknown> = Promise.resolve()

export function withWriteLock<T>(fn: () => Promise<T>): Promise<T> {
  const run = writeChain.then(fn, fn)
  writeChain = run.then(
    () => undefined,
    () => undefined,
  )
  return run
}

/** CaseWorkspace 向各区下发的只读/操作面（域内 context，不涉及核心 store）。 */
export interface CaseUi {
  caseId: string
  detail: CaseDetail
  archived: boolean
  /** 用写端点返回的详情直接回填（异案 detail 由外壳丢弃，跨案不污染）。 */
  applyDetail: (detail: CaseDetail) => void
  /**
   * PATCH 业务写并回填（archived 由后端 409 拦截）。写队列内串行执行；
   * 数组整体替换的请求体请用函数形式，在拿到写锁后按最新 detail 构建。
   */
  patch: (patch: CasePatch | ((latest: CaseDetail) => CasePatch)) => Promise<CaseDetail>
  toast: (message: string, kind?: 'ok' | 'err') => void
  goArea: (area: CaseArea) => void
}

export const CaseUiContext = createContext<CaseUi | null>(null)

export function useCaseUi(): CaseUi {
  const value = useContext(CaseUiContext)
  if (!value) throw new Error('useCaseUi 只能在案件工作区内使用')
  return value
}
