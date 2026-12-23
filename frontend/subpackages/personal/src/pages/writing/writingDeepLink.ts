/**
 * 文章深链坐标 —— board/workspace 判定与坐标读取的唯一来源。
 *
 * 契约：
 *   - `articleId` 是域内参数；域卸载时 PersonalWorkbenchApp 清 `domain`/`page`/`articleId`；
 *   - URL 合法 `articleId` > sessionStorage `prismclaw.personal.writing.last`（裸 id）> null（看板）；
 *   - 非法 id（不匹配 `^article-[0-9a-f]{8}$`）一律不恢复。
 *   - 格式合法但工作区不存在：调用方必须先用 `listWorkspaces()` 校验，
 *     不存在或校验失败经 `closeWorkspace()`（内部先 `clearWritingCoord()`）回看板
 *     （`/files/text` 解析即 mkdir，不能直接读探测）。
 *
 * PersonalWorkbenchApp（协调写）与 articleStore（删除时清坐标）共用本模块，
 * 禁止在组件内再写一份参数解析。
 */

/** 域命名空间键（`prismclaw.personal.*`，与前端域边界检查的 storage 键规则一致）。 */
const STORAGE_KEY = 'prismclaw.personal.writing.last'
/** 非法 articleId（不匹配 `^article-[0-9a-f]{8}$`）一律不恢复。 */
const ARTICLE_ID_RE = /^article-[0-9a-f]{8}$/

export function isArticleId(value: string | null | undefined): value is string {
  return !!value && ARTICLE_ID_RE.test(value)
}

/** 读坐标：URL 优先，sessionStorage 兜底；都没有或非法 → null（看板语义）。 */
export function readWritingCoord(): string | null {
  if (typeof window === 'undefined') return null
  const params = new URLSearchParams(window.location.search)
  const urlId = params.get('articleId')
  if (isArticleId(urlId)) return urlId
  try {
    const saved = window.sessionStorage.getItem(STORAGE_KEY)
    if (isArticleId(saved)) return saved
  } catch {
    // 隐私模式等读取失败按缺失处理，不阻断进入
  }
  return null
}

/** 写快照：进工作区时调用，供 URL 被清后的兜底恢复。 */
export function saveWritingCoord(id: string): void {
  if (!isArticleId(id)) return
  try {
    window.sessionStorage.setItem(STORAGE_KEY, id)
  } catch {
    // 隐私模式等写入失败只影响兜底，URL 深链仍在
  }
}

/** 离开文章（回看板）：URL 坐标与快照一起清，避免下次进入又被兜底弹回旧文章。 */
export function clearWritingCoord(): void {
  if (typeof window === 'undefined') return
  const params = new URLSearchParams(window.location.search)
  params.delete('articleId')
  const search = params.toString()
  window.history.replaceState(
    {},
    '',
    search ? `${window.location.pathname}?${search}` : window.location.pathname,
  )
  try {
    window.sessionStorage.removeItem(STORAGE_KEY)
  } catch {
    // 快照清不掉只影响兜底，URL 已无坐标
  }
}

/** 把坐标写回 URL（刷新可恢复）；`domain`/`page` 由 PersonalWorkbenchApp 的效果负责。 */
export function writeWritingCoordToUrl(id: string): void {
  if (typeof window === 'undefined') return
  const params = new URLSearchParams(window.location.search)
  params.set('articleId', id)
  window.history.replaceState({}, '', `${window.location.pathname}?${params.toString()}`)
}
