import type { CaseData, Corruptible, EvidencePoint, Material } from '../../../types/case'

/**
 * 材料与证据区共用的小工具。
 *
 * PATCH 数组按整体替换且条目要过 schema 校验：损坏降级条目（`corrupt:true`）
 * 不是 Material 形状，提交前必须剔除（后端替换时同步清掉该字段的损坏桶）。
 */

export function cleanMaterials(data: CaseData): Material[] {
  return data.materials
    .filter((item) => !item.corrupt)
    .map(({ file: _file, corrupt: _corrupt, ...rest }) => rest)
}

export function cleanEvidence(data: CaseData): EvidencePoint[] {
  return data.evidencePoints
    .filter((item) => !item.corrupt)
    .map(({ corrupt: _corrupt, ...rest }) => rest)
}

/** 通用：剔除损坏降级条目并剥掉 `corrupt` 标记（PATCH 整体替换前的统一清洗）。 */
export function cleanEntries<T>(items: Array<Corruptible<T>>): T[] {
  return items
    .filter((item) => !item.corrupt)
    .map(({ corrupt: _corrupt, ...rest }) => rest as T)
}

/**
 * 下一个单调递增编号：**与 backend `domain/case.py next_sequence_id` 同口径**
 * （读现有最大值 + 1、删除不复用；E/M 定宽三位 `E%03d`，I/D/S/R 宽 0）。
 */
export function nextSequenceId(ids: string[], prefix: string, width = 0): string {
  let top = 0
  for (const value of ids) {
    const matched = new RegExp(`^${prefix}(\\d+)$`).exec(value)
    if (matched) top = Math.max(top, Number(matched[1]))
  }
  const next = top + 1
  return width ? `${prefix}${String(next).padStart(width, '0')}` : `${prefix}${next}`
}

/**
 * 缺口派生（单一口径）：没有任何「证明」级证据的争点 id 集合。
 * 矩阵徽章与缺口清单共用本函数——关系行指向损坏降级证据的不计入证明
 * （此前两处各写一份，矩阵排除 corrupt 而缺口不排，口径会漂移）。
 */
export function deriveGapIssueIds(data: CaseData): Set<string> {
  const evidenceIds = new Set(
    data.evidencePoints.filter((item) => !item.corrupt).map((item) => item.id),
  )
  const covered = new Set(
    data.issueLinks
      .filter((item) => !item.corrupt && item.relation === 'proves' && evidenceIds.has(item.evidenceId))
      .map((item) => item.issueId),
  )
  return new Set(
    data.issues.filter((item) => !item.corrupt && !covered.has(item.id)).map((item) => item.id),
  )
}

/** `materials/合同/x.pdf` → `合同/x.pdf`（展示口径）。 */
export function displayPath(path: string): string {
  return path.startsWith('materials/') ? path.slice('materials/'.length) : path
}

export function findMaterial(
  data: CaseData,
  id: string | null | undefined,
): Corruptible<Material> | undefined {
  if (!id) return undefined
  return data.materials.find((item) => item.id === id)
}

/** 材料/证据重要性与立场展示文案（与后端枚举一一对应）。 */
export function importanceLabel(value: string | null | undefined): string {
  if (value === 'key') return '关键'
  if (value === 'ignore') return '忽略'
  if (value === 'normal') return '一般'
  return value ?? '—'
}

export function stanceLabel(value: string | null | undefined): string {
  if (value === 'ours') return '我方证据'
  if (value === 'theirs') return '对方证据'
  return value ?? '—'
}
