import { splitMarkers } from './inputMarkers'
import { HINT_MAX_CANDIDATES } from './expertHint'
import type { ExpertHintCandidate } from './expertHint'

/**
 * 输入期专家推荐（独立推荐链路）的纯函数工具。
 *
 * 链路：输入停顿 → POST /api/experts/suggest → 弱推荐条（与卡片降级共用
 * `ExpertHintBar`）→ 点选复用既有 selectExpert 链路。与对话内 `recommend_experts`
 * 工具 + WS 卡片互不依赖：不读写会话状态、不进 agent 主循环。
 */

/** 输入停顿多久触发推荐（用户口径：停顿 1s）。 */
export const SUGGEST_DEBOUNCE_MS = 1000
/** 送入推荐的文本上限（与后端 MAX_TEXT_CHARS 对齐，避免长正文拖慢快判）。 */
export const SUGGEST_MAX_TEXT_CHARS = 800

/**
 * 输入框原文 → 送入推荐接口的纯文本。
 *
 * chip（`<|skill|...|>` 等）只保留卡片以外的正文：卡片标签（`@review` / `@a.pdf`）
 * 对「这段输入在做什么任务」没有帮助，反而会把专家目录匹配引偏；只有卡片没有
 * 正文时返回空串（不触发推荐）。
 */
export function suggestTextOf(input: string): string {
  const parts: string[] = []
  for (const seg of splitMarkers(input)) {
    if (seg.type === 'text') parts.push(seg.text)
  }
  return parts
    .join(' ')
    .replace(/\s+/g, ' ')
    .trim()
    .slice(0, SUGGEST_MAX_TEXT_CHARS)
}

/** 本地化文案（与 components/chat/PluginSelector 的 expertLocalizedText 同口径）。 */
function localized(value: { en?: string; zh?: string } | undefined): string {
  return value?.zh || value?.en || ''
}

/**
 * 校验服务端响应并归一成共用展示模型（`ExpertHintCandidate`）：
 * 非法条目、重复 id 丢弃，最多保留 HINT_MAX_CANDIDATES 条。
 * 已选专家过滤在渲染层由 `mergeHintCandidates` 统一做（两路来源同一口径）。
 */
export function normalizeSuggestions(raw: unknown): ExpertHintCandidate[] {
  if (!Array.isArray(raw)) return []
  const rows: ExpertHintCandidate[] = []
  const seen = new Set<string>()
  for (const item of raw) {
    if (!item || typeof item !== 'object') continue
    const row = item as {
      id?: unknown
      displayName?: { en?: string; zh?: string }
      profession?: { en?: string; zh?: string }
      avatarUrl?: unknown
    }
    if (typeof row.id !== 'string' || !row.id || seen.has(row.id)) continue
    seen.add(row.id)
    rows.push({
      id: row.id,
      name: localized(row.displayName) || row.id,
      description: localized(row.profession),
      reason: '',
      avatarUrl: typeof row.avatarUrl === 'string' ? row.avatarUrl : '',
    })
    if (rows.length >= HINT_MAX_CANDIDATES) break
  }
  return rows
}
