import type { ExpertRecommendCandidate } from '../../types'

/**
 * 弱推荐模型（推荐卡片降级后的弱推荐条 + 输入期推荐共用）。
 *
 * 两路来源在这里归一到同一种展示模型，供同一个 `ExpertHintBar` 渲染：
 * - 会话内 WS `expert.recommend`：推荐卡片停留 30s 未操作后降级 → normalizeRecommendations
 * - 输入期 `POST /api/experts/suggest`：输入停顿 1s 快判 → expertSuggest.ts 的 normalizeSuggestions
 *
 * 两者都写进同一个会话级弱推荐槽（store.expertHint），**后到的非空推荐覆盖旧值**；
 * 弱条不随发送/清空输入/轮次切换自动消失，只有用户 × 或点选成功才清空。
 */

/** 弱推荐条 / 推荐卡片共用的候选展示模型（两路来源归一后的唯一形状）。 */
export interface ExpertHintCandidate {
  /** 专家包 id（点选时交给 selectExpert 的唯一键）。 */
  id: string
  /** 展示名（已按界面语言本地化）。 */
  name: string
  /** 说明 / 专业定位：卡片正文；弱条用作 hover 提示。 */
  description: string
  /** 推荐理由（仅 WS 推荐链路会带）。 */
  reason: string
  /** 头像 URL（服务端单点生成、含 mtime）；缺省为空串，渲染走 monogram。 */
  avatarUrl: string
}

/** 推荐卡片停留多久未被点选/关闭后降级为输入框上方的弱推荐条。 */
export const EXPERT_CARD_DWELL_MS = 30_000
/** 弱推荐条最多展示的候选数（去重过滤后仍不超过该上限）。 */
export const HINT_MAX_CANDIDATES = 3

/**
 * WS `expert.recommend` 候选 → 共用展示模型。
 *
 * 头像不在 WS 载荷里（此函数不接触目录），由渲染层用 `withHintAvatars` 按
 * `/api/experts` 目录投影回填。非法条目与重复包丢弃，最多保留 HINT_MAX_CANDIDATES 条。
 */
export function normalizeRecommendations(
  candidates: ExpertRecommendCandidate[],
): ExpertHintCandidate[] {
  const rows: ExpertHintCandidate[] = []
  const seen = new Set<string>()
  for (const candidate of candidates ?? []) {
    if (!candidate || typeof candidate !== 'object') continue
    const id = typeof candidate.package === 'string' ? candidate.package : ''
    if (!id || seen.has(id)) continue
    seen.add(id)
    rows.push({
      id,
      name: candidate.name || id,
      description: candidate.description ?? '',
      reason: candidate.reason ?? '',
      avatarUrl: '',
    })
    if (rows.length >= HINT_MAX_CANDIDATES) break
  }
  return rows
}

/**
 * 渲染前用 `/api/experts` 目录投影（专家包 id → 头像 URL）补齐缺失头像：
 * 候选自带头像（输入期接口返回）则保留，缺失（WS 降级候选）才回填。
 */
export function withHintAvatars(
  candidates: ExpertHintCandidate[],
  avatarUrls: Record<string, string | undefined>,
): ExpertHintCandidate[] {
  return candidates.map((candidate) =>
    candidate.avatarUrl ? candidate : { ...candidate, avatarUrl: avatarUrls[candidate.id] ?? '' },
  )
}

/**
 * 合并推荐卡片/弱推荐条的展示候选。**会话已选专家（selectedExpertId 非空）时返回空**：
 * 推荐的目的就是让用户选一个专家，选完就不必再显示任何推荐。
 * 未选专家时来源按参数顺序优先去重，截断到 HINT_MAX_CANDIDATES。
 */
export function mergeHintCandidates(
  selectedExpertId: string | null,
  ...sources: ExpertHintCandidate[][]
): ExpertHintCandidate[] {
  if (selectedExpertId) return []
  const rows: ExpertHintCandidate[] = []
  const seen = new Set<string>()
  for (const source of sources) {
    for (const candidate of source) {
      if (seen.has(candidate.id)) continue
      seen.add(candidate.id)
      rows.push(candidate)
      if (rows.length >= HINT_MAX_CANDIDATES) return rows
    }
  }
  return rows
}
