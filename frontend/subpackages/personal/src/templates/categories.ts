/**
 * 模板分类与过滤 —— 模板抽屉分类分段的数据源。
 */

import type { WritingTemplate } from '../types/writing'
import { TEMPLATES } from './templates'

/** 模板抽屉分类分段（含「全部」）。 */
export const TEMPLATE_CATEGORIES = ['全部', '简约', '商务', '文艺', '活力', '暗色'] as const

export type TemplateCategoryFilter = (typeof TEMPLATE_CATEGORIES)[number]

/** 按分类过滤模板；「全部」返回全量，未知分类返回空数组（不静默回落全量）。 */
export function templatesByCategory(filter: TemplateCategoryFilter): WritingTemplate[] {
  if (filter === '全部') return [...TEMPLATES]
  return TEMPLATES.filter((template) => template.category === filter)
}
