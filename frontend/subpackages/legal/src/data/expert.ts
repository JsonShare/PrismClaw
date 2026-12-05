import type { ComposerMode } from '../types'

/**
 * 交接时带哪套专家 / 技能。
 *
 * 取值来自真实专家目录（`backend/.prismclaw/experts/litigation-law`），
 * 不是交接契约里的占位名（`legal-doc-drafting` 之类在目录里不存在，
 * 传给核心会变成「选了专家但目录里没有」）。
 *
 * 技能按文书归属挑：
 *   - `litigation-drafting`（诉讼文书起草）覆盖起诉状 / 答辩状 / 上诉状 / 代理词 /
 *     执行申请 / 保全申请；
 *   - `litigation-demand-workflow`（律师函工作流）只覆盖律师函与催告函；
 *   - 法律意见书与自由起草不预设技能，交给专家的默认路径——硬塞一个不覆盖的技能，
 *     模型会照着不相关的模板写。
 */
export const LEGAL_EXPERT_ID = 'litigation-law'

// 跨组件传递的技能 id 一律用 qualified id（owner:name）：`/api/skills` 返回的就是
// 这个形态，ChatPage 的过滤、ChatInputBox 的 selected_skill_ids、正文 <|skill|...|>
// marker、后端 resolve_designated_in_scope 都按它工作。裸名只存在于专家包内部
// frontmatter / allowlist，传出去会被前端清单过滤成 []。
const DEMAND_SKILL = 'litigation-law:litigation-demand-workflow'
const DRAFTING_SKILL = 'litigation-law:litigation-drafting'

const DEMAND_DOC_TYPES = new Set(['律师函'])
const NO_SKILL_DOC_TYPES = new Set(['自由起草', '法律意见书（民事）', '法律意见书（非诉）'])

export function skillIdsFor(mode: ComposerMode, docType: string | null): string[] {
  if (mode === 'element') return [DRAFTING_SKILL]
  if (!docType) return []
  if (NO_SKILL_DOC_TYPES.has(docType)) return []
  if (DEMAND_DOC_TYPES.has(docType)) return [DEMAND_SKILL]
  return [DRAFTING_SKILL]
}
