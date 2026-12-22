/**
 * 案件深链坐标（设计 §1.4）—— board/workspace 判定与坐标读取的唯一来源。
 *
 * 契约：
 *   - `caseId` / `area` 是域内参数，域卸载时 LegalWorkbenchApp 只清 `domain`/`page`，
 *     二者保留 → 从会话页点侧栏「案件看板」回来时恢复原案件原区域；
 *   - URL 被手改/清空时用 sessionStorage `prismclaw.legal.case.last` 兜底；
 *   - 非法 caseId（不匹配 `^case-[0-9a-f]{8}$`）一律不恢复。
 *   - v3.9 起 AI 任务改为案件头菜单 + 弹层，不再有咨询页坐标（consultFrom/consultTpl 已移除）。
 *
 * LegalWorkbenchApp（视图判定）与 CaseWorkspace（坐标读取）共用本模块，
 * 禁止在组件内再写一份参数解析。
 */
export const CASE_AREAS = ['overview', 'materials', 'timeline', 'results'] as const
export type CaseArea = (typeof CASE_AREAS)[number]

export interface CaseCoord {
  caseId: string
  area: CaseArea
}

/** 域命名空间键（`prismclaw.legal.*`，与前端域边界检查的 storage 键规则一致）。 */
const STORAGE_KEY = 'prismclaw.legal.case.last'
/** 非法 caseId（不匹配 `^case-[0-9a-f]{8}$`）一律不恢复。 */
const CASE_ID_RE = /^case-[0-9a-f]{8}$/

function isCaseId(value: string | null | undefined): value is string {
  return !!value && CASE_ID_RE.test(value)
}

function normalizeArea(value: string | null | undefined): CaseArea {
  return (CASE_AREAS as readonly string[]).includes(value ?? '') ? (value as CaseArea) : 'overview'
}

/** 读坐标：URL 优先，sessionStorage 兜底；都没有或非法 → null（看板语义）。 */
export function readCaseCoord(): CaseCoord | null {
  if (typeof window === 'undefined') return null
  const params = new URLSearchParams(window.location.search)
  const urlId = params.get('caseId')
  if (isCaseId(urlId)) {
    return { caseId: urlId, area: normalizeArea(params.get('area')) }
  }
  try {
    const saved = JSON.parse(window.sessionStorage.getItem(STORAGE_KEY) ?? 'null') as CaseCoord | null
    if (saved && isCaseId(saved.caseId)) {
      return { caseId: saved.caseId, area: normalizeArea(saved.area) }
    }
  } catch {
    // 损坏的快照按缺失处理，不阻断进入
  }
  return null
}

/** 写快照：进工作区时调用，供 URL 被清后的兜底恢复。 */
export function saveCaseCoord(coord: CaseCoord): void {
  try {
    window.sessionStorage.setItem(STORAGE_KEY, JSON.stringify(coord))
  } catch {
    // 隐私模式等写入失败只影响兜底，URL 深链仍在
  }
}

/** 离开案件（回看板）：URL 坐标与快照一起清，避免下次进入又被兜底弹回旧案件。 */
export function clearCaseCoord(): void {
  const params = new URLSearchParams(window.location.search)
  params.delete('caseId')
  params.delete('area')
  window.history.replaceState({}, '', `${window.location.pathname}?${params.toString()}`)
  try {
    window.sessionStorage.removeItem(STORAGE_KEY)
  } catch {
    // 快照清不掉只影响兜底，URL 已无坐标
  }
}

/** 把坐标写回 URL（刷新可恢复）；`domain`/`page` 由 LegalWorkbenchApp 的效果负责。 */
export function writeCaseCoordToUrl(coord: CaseCoord): void {
  const params = new URLSearchParams(window.location.search)
  params.set('caseId', coord.caseId)
  params.set('area', coord.area)
  window.history.replaceState({}, '', `${window.location.pathname}?${params.toString()}`)
}
