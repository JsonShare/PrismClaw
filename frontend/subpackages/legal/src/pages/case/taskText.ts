/**
 * 案件 AI 任务文本组装（设计 §5.3 / §5.6，纯函数零运行时依赖）。
 *
 * 从 `handoff.ts` 拆出：只依赖类型，便于 node --test 直测任务文本契约
 * （project/ 路径方言、不含材料正文）。
 * 编排副作用（submitHandoff / complete / 跳转）留在 `handoff.ts`。
 */

import type { CaseDetail, Corruptible, Material } from '../../types/case'

/** 路径方言（§4.5 唯一转换点）：`materials/x` → `project/materials/x`。 */
function toModelPath(path: string): string {
  return path.startsWith('materials/') ? `project/${path}` : path
}

function summaryLines(detail: CaseDetail): string[] {
  const data = detail.data
  const lines: string[] = [`【案件】${detail.name}（${detail.id}）`]
  lines.push(
    `案由：${data.cause || '未填'}；案号：${data.caseNo || '未填'}；法院：${data.court || '未填'}；阶段：${data.stage || '未填'}（${data.stageStatus === 'pending_material' ? '待补材料' : '办理中'}）`,
  )
  const ownSide = [data.partyRole, data.client && `委托人 ${data.client}`].filter(Boolean).join(' · ')
  const opponents = data.parties.map((p) => (p.role ? `${p.name}（${p.role}）` : p.name)).join('、')
  lines.push(`我方：${ownSide || '未填'}；对方：${opponents || '未填'}；标的额：${data.claimAmount || '未填'}`)
  if (data.deadlines.length) {
    lines.push(`期限：${data.deadlines.map((d) => `${d.id} ${d.due} ${d.title}（${d.status}）`).join('；')}`)
  }
  if (data.issues.length) {
    lines.push(
      `争点：${data.issues
        .map((i) => `${i.id} ${i.title}｜我方：${i.claimantView || '—'}｜对方：${i.opponentView || '—'}（${i.status}）`)
        .join('；')}`,
    )
  }
  if (data.evidencePoints.length) {
    lines.push(
      `证据要点：${data.evidencePoints
        .map((e) => `${e.id} ${e.title || e.content.slice(0, 20)}（${e.materialId ?? '未挂材料'}，${e.verifyStatus}）`)
        .join('；')}`,
    )
  }
  return lines
}

function materialLines(materials: Array<Corruptible<Material>>): string[] {
  return materials
    .filter((m) => !m.corrupt && m.status !== 'duplicate')
    .map((m) => `- ${m.id} ${toModelPath(m.path)}${m.folder ? `（${m.folder}）` : ''}`)
}

/** 组装任务文本：摘要 + 资料清单（模型口径路径）+ 任务，不含材料正文。 */
export function buildTaskText(detail: CaseDetail, userText: string): string {
  const parts: string[] = ['', ...summaryLines(detail)]
  const materials = materialLines(detail.data.materials)
  if (materials.length) {
    parts.push('', '资料清单（模型按需 read，不随任务内嵌正文）：', ...materials)
  }
  parts.push('', `任务：${userText.trim()}`)
  return parts.join('\n')
}
