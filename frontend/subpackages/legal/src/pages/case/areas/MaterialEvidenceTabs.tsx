import { useState } from 'react'
import type { CaseData, IssueRelation } from '../../../types/case'
import { useCaseUi } from '../caseContext'
import { btn, btnGhost, btnPrimary, CaseModal, chipBase, chipWarn, input, muted, panel, panelTitle, rowShell } from '../ui'
import { cleanEntries, cleanEvidence, deriveGapIssueIds, displayPath, findMaterial } from './materialHelpers'

const KIND_LABELS: Record<string, string> = {
  FACT: 'FACT 事实',
  CLAIM: 'CLAIM 主张',
  ANALYSIS: 'ANALYSIS 分析',
  ISSUE: 'ISSUE 争点',
  TODO_VERIFY: 'TODO_VERIFY 待核',
}

const RELATION_LABELS: Record<IssueRelation, string> = {
  proves: '证明',
  supports: '支持',
  refutes: '反驳削弱',
}

/* ── 证据要点 ─────────────────────────────────────────── */

export function EvidenceTab() {
  const { detail, archived, patch, applyDetail, toast } = useCaseUi()
  const data = detail.data
  const [attaching, setAttaching] = useState<string | null>(null)
  const [linking, setLinking] = useState<string | null>(null)
  const issues = data.issues.filter((item) => !item.corrupt)

  const attach = async (evidenceId: string, materialId: string) => {
    try {
      applyDetail(
        await patch((latest) => ({
          evidencePoints: cleanEvidence(latest.data).map((point) =>
            point.id === evidenceId ? { ...point, materialId } : point,
          ),
        })),
      )
      toast(`${evidenceId} 已挂材料`)
      setAttaching(null)
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err')
    }
  }

  return (
    <div className="flex flex-col gap-3" data-evidence-list>
      <div className="-mx-2 overflow-x-auto">
        <table className="w-full text-left text-[length:var(--fs-sm)]">
          <thead className="text-[length:var(--fs-xs)] text-[var(--legal-text-3)]">
            <tr>
              <th className="px-2 py-2 font-medium">编号</th>
              <th className="px-2 py-2 font-medium">要点</th>
              <th className="px-2 py-2 font-medium">来源</th>
              <th className="px-2 py-2 font-medium">类型</th>
              <th className="px-2 py-2 font-medium">证明目的 / 关联事实</th>
              <th className="px-2 py-2 font-medium">核验</th>
              <th className="px-2 py-2 font-medium">操作</th>
            </tr>
          </thead>
          <tbody>
            {data.evidencePoints.length === 0 && (
              <tr>
                <td colSpan={7} className="px-2 py-8 text-center text-[var(--legal-text-3)]">
                  暂无证据要点
                </td>
              </tr>
            )}
            {data.evidencePoints.map((point) => {
              if (point.corrupt) {
                return (
                  <tr key={`corrupt-${String(point.id)}`}>
                    <td colSpan={7} className="px-2 py-2 text-[var(--legal-danger)]">
                      数据损坏条目：{JSON.stringify(point).slice(0, 120)}
                    </td>
                  </tr>
                )
              }
              const source = findMaterial(data, point.materialId)
              return (
                <tr key={point.id} className="align-top transition-colors hover:bg-[var(--legal-surface-2)]">
                  <td className="mono px-2 py-2">{point.id}</td>
                  <td className="px-2 py-2">
                    <div className="font-medium text-[var(--legal-text)]">{point.title || '—'}</div>
                    <div className={muted}>{point.content}</div>
                  </td>
                  <td className="px-2 py-2 text-[length:var(--fs-xs)]">
                    {source && !source.corrupt ? (
                      <>
                        <span className="mono">{point.materialId}</span>{' '}
                        <span className="text-[var(--legal-text-2)]">{displayPath(source.path)}</span>
                        {point.sourcePage && <span className={muted}> p{point.sourcePage}</span>}
                      </>
                    ) : (
                      <span className="text-[var(--legal-warn-text)]">
                        未挂材料
                        {!archived && (
                          <button
                            type="button"
                            className="ml-1 underline underline-offset-2"
                            onClick={() => setAttaching(point.id)}
                          >
                            补挂
                          </button>
                        )}
                      </span>
                    )}
                  </td>
                  <td className="px-2 py-2">
                    <span
                      className={`${chipBase} ${
                        point.kind === 'TODO_VERIFY'
                          ? 'bg-[var(--legal-warn-bg)] text-[var(--legal-warn-text)]'
                          : 'bg-[var(--legal-surface-2)] text-[var(--legal-text-2)]'
                      }`}
                    >
                      {KIND_LABELS[point.kind] ?? point.kind}
                    </span>
                  </td>
                  <td className="px-2 py-2 text-[length:var(--fs-xs)] text-[var(--legal-text-2)]">
                    {point.provePurpose || '—'}
                    <br />
                    <span className={muted}>关联事实：{point.fact || '—'}</span>
                  </td>
                  <td className="px-2 py-2">
                    <span
                      className={`${chipBase} ${
                        point.verifyStatus === '已核'
                          ? 'bg-[var(--legal-success-soft)] text-[var(--legal-success)]'
                          : 'bg-[var(--legal-warn-bg)] text-[var(--legal-warn-text)]'
                      }`}
                    >
                      {point.verifyStatus}
                    </span>
                  </td>
                  <td className="px-2 py-2">
                    {!archived && (
                      <button
                        type="button"
                        className={btnGhost}
                        disabled={issues.length === 0}
                        title={issues.length === 0 ? '先新建争点' : undefined}
                        onClick={() => setLinking(point.id)}
                      >
                        关联到争点
                      </button>
                    )}
                  </td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>

      {attaching && <AttachModal evidenceId={attaching} onClose={() => setAttaching(null)} onAttach={attach} />}
      {linking && <LinkIssueModal evidenceId={linking} onClose={() => setLinking(null)} />}
    </div>
  )
}

function AttachModal({
  evidenceId,
  onClose,
  onAttach,
}: {
  evidenceId: string
  onClose: () => void
  onAttach: (evidenceId: string, materialId: string) => Promise<void>
}) {
  const { detail } = useCaseUi()
  const options = detail.data.materials.filter((item) => !item.corrupt && item.status !== 'duplicate')
  const [materialId, setMaterialId] = useState('')
  const [busy, setBusy] = useState(false)

  return (
    <CaseModal title="补挂材料" sub={`${evidenceId} → 选择来源资料`} onClose={onClose}>
      <div className="flex flex-col gap-3">
        <select
          value={materialId}
          onChange={(event) => setMaterialId(event.target.value)}
          aria-label="选择资料"
          className={input}
        >
          <option value="">选择资料…</option>
          {options.map((item) => (
            <option key={item.id} value={item.id}>
              {item.id} · {displayPath(item.path)}
            </option>
          ))}
        </select>
        <div className="flex justify-end gap-2">
          <button type="button" className={btn} onClick={onClose}>
            取消
          </button>
          <button
            type="button"
            className={btnPrimary}
            disabled={!materialId || busy}
            onClick={async () => {
              setBusy(true)
              try {
                await onAttach(evidenceId, materialId)
              } finally {
                setBusy(false)
              }
            }}
          >
            {busy ? '保存中…' : '确认挂载'}
          </button>
        </div>
      </div>
    </CaseModal>
  )
}

/* ── 关联争点（issueLinks 关系行；矩阵的唯一数据源） ──── */

function LinkIssueModal({ evidenceId, onClose }: { evidenceId: string; onClose: () => void }) {
  const { detail, patch, applyDetail, toast } = useCaseUi()
  const data = detail.data
  const issues = data.issues.filter((item) => !item.corrupt)
  const [issueId, setIssueId] = useState('')
  const [relation, setRelation] = useState<IssueRelation>('proves')
  const [busy, setBusy] = useState(false)

  const submit = async () => {
    if (!issueId || busy) return
    // 引用自查（后端 validate_patch 会对不存在的引用 400，先在前端拦下）
    const evidenceExists = data.evidencePoints.some((item) => !item.corrupt && item.id === evidenceId)
    const issueExists = issues.some((item) => item.id === issueId)
    if (!evidenceExists || !issueExists) {
      toast('争点或证据要点不存在，请刷新后重试', 'err')
      return
    }
    setBusy(true)
    try {
      // 同一（争点, 证据）只留一行关系：先去掉旧行再追加，避免矩阵取到旧关系
      applyDetail(
        await patch((latest) => {
          const next = cleanEntries(latest.data.issueLinks).filter(
            (link) => !(link.issueId === issueId && link.evidenceId === evidenceId),
          )
          next.push({ issueId, evidenceId, relation })
          return { issueLinks: next }
        }),
      )
      toast(`${evidenceId} 已关联 ${issueId}`)
      onClose()
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err')
    } finally {
      setBusy(false)
    }
  }

  return (
    <CaseModal title="关联争点" sub={`${evidenceId} → 选择争点与关系`} onClose={onClose}>
      <div className="flex flex-col gap-3">
        <label className="flex flex-col gap-1">
          <span className="text-[length:var(--fs-sm)] text-[var(--legal-text-2)]">争点</span>
          <select
            value={issueId}
            onChange={(event) => setIssueId(event.target.value)}
            aria-label="选择争点"
            className={input}
          >
            <option value="">选择争点…</option>
            {issues.map((item) => (
              <option key={item.id} value={item.id}>
                {item.id} · {item.title}
              </option>
            ))}
          </select>
        </label>
        <label className="flex flex-col gap-1">
          <span className="text-[length:var(--fs-sm)] text-[var(--legal-text-2)]">关系</span>
          <select
            value={relation}
            onChange={(event) => setRelation(event.target.value as IssueRelation)}
            aria-label="选择关系"
            className={input}
          >
            {(Object.keys(RELATION_LABELS) as IssueRelation[]).map((value) => (
              <option key={value} value={value}>
                {RELATION_LABELS[value]}
              </option>
            ))}
          </select>
        </label>
        <div className="flex justify-end gap-2">
          <button type="button" className={btn} onClick={onClose}>
            取消
          </button>
          <button
            type="button"
            className={btnPrimary}
            disabled={!issueId || busy}
            onClick={() => void submit()}
          >
            {busy ? '保存中…' : '关联'}
          </button>
        </div>
      </div>
    </CaseModal>
  )
}

/* ── 证据矩阵（issueLinks 唯一数据源） ────────────────── */

export function MatrixTab() {
  const { detail, archived, patch, applyDetail, toast } = useCaseUi()
  const data = detail.data

  const issues = data.issues.filter((item) => !item.corrupt)
  const evidence = data.evidencePoints.filter((item) => !item.corrupt)
  const links = data.issueLinks.filter((item) => !item.corrupt)
  // 缺口口径与缺口清单同源（deriveGapIssueIds，统一排除损坏证据）
  const gapIds = deriveGapIssueIds(data)

  const relationOf = (issueId: string, evidenceId: string): IssueRelation | null =>
    links.find((link) => link.issueId === issueId && link.evidenceId === evidenceId)?.relation ?? null

  /** 矩阵格内移除关联（issueLinks 整体替换，去掉该行）。 */
  const removeLink = async (issueId: string, evidenceId: string) => {
    try {
      applyDetail(
        await patch((latest) => ({
          issueLinks: cleanEntries(latest.data.issueLinks).filter(
            (link) => !(link.issueId === issueId && link.evidenceId === evidenceId),
          ),
        })),
      )
      toast(`已移除 ${evidenceId} 与 ${issueId} 的关联`)
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err')
    }
  }

  return (
    <div className={panel} data-matrix>
      <h3 className={panelTitle}>证据矩阵</h3>
      <div className="-mx-2 overflow-x-auto">
        <table className="w-full text-left text-[length:var(--fs-sm)]">
          <thead className="text-[length:var(--fs-xs)] text-[var(--legal-text-3)]">
            <tr>
              <th className="px-2 py-2 font-medium">争点</th>
              <th className="px-2 py-2 font-medium">我方观点</th>
              <th className="px-2 py-2 font-medium">对方观点</th>
              <th className="px-2 py-2 font-medium">证据（证明 / 支持 / 反驳削弱）</th>
            </tr>
          </thead>
          <tbody>
            {issues.length === 0 && (
              <tr>
                <td colSpan={4} className="px-2 py-8 text-center text-[var(--legal-text-3)]">
                  暂无争点
                </td>
              </tr>
            )}
            {issues.map((issue) => {
              const linked = evidence
                .map((point) => ({ point, relation: relationOf(issue.id, point.id) }))
                .filter((item): item is { point: (typeof evidence)[number]; relation: IssueRelation } =>
                  item.relation !== null,
                )
              const hasGap = gapIds.has(issue.id)
              return (
                <tr key={issue.id} className="align-top transition-colors hover:bg-[var(--legal-surface-2)]">
                  <td className="px-2 py-2">
                    <div className="font-medium text-[var(--legal-text)]">
                      <span className="mono">{issue.id}</span> {issue.title}
                    </div>
                    <span
                      className={`${chipBase} ${
                        issue.status === '缺口待补'
                          ? 'bg-[var(--legal-warn-bg)] text-[var(--legal-warn-text)]'
                          : 'bg-[var(--legal-success-soft)] text-[var(--legal-success)]'
                      }`}
                    >
                      {issue.status}
                    </span>
                  </td>
                  <td className="px-2 py-2 text-[length:var(--fs-xs)] text-[var(--legal-text-2)]">
                    {issue.claimantView || '—'}
                  </td>
                  <td className="px-2 py-2 text-[length:var(--fs-xs)] text-[var(--legal-text-2)]">
                    {issue.opponentView || '—'}
                  </td>
                  <td className="px-2 py-2">
                    <div className="flex flex-wrap gap-1.5">
                      {linked.map(({ point, relation }) => (
                        <span
                          key={point.id}
                          title={point.title}
                          className={`inline-flex items-center gap-1 rounded-[var(--radius-control)] px-2 py-0.5 text-[length:var(--fs-xs)] ${
                            relation === 'proves'
                              ? 'bg-[var(--legal-success-soft)] text-[var(--legal-success)]'
                              : relation === 'supports'
                                ? 'bg-[var(--legal-accent-soft)] text-[var(--legal-accent,#0057ff)]'
                                : 'bg-[var(--legal-danger-bg)] text-[var(--legal-danger)]'
                          }`}
                        >
                          {point.id} {point.title || point.content.slice(0, 12)} · {RELATION_LABELS[relation]}
                          {!archived && (
                            <button
                              type="button"
                              aria-label={`移除 ${point.id} 与 ${issue.id} 的关联`}
                              className="rounded p-0.5 hover:bg-black/10 dark:hover:bg-white/10"
                              onClick={() => void removeLink(issue.id, point.id)}
                            >
                              ×
                            </button>
                          )}
                        </span>
                      ))}
                    </div>
                    {hasGap && (
                      <p className="mt-1 text-[length:var(--fs-xs)] text-[var(--legal-warn-text)]">
                        缺口：本争点暂无「证明」级证据，建议补证
                      </p>
                    )}
                  </td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
    </div>
  )
}

/* ── 缺口（派生视图） ─────────────────────────────────── */

interface GapItem {
  type: string
  ref: string
  hint: string
}

function deriveGaps(data: CaseData): GapItem[] {
  const gaps: GapItem[] = []
  const issues = data.issues.filter((item) => !item.corrupt)
  const evidence = data.evidencePoints.filter((item) => !item.corrupt)
  const materials = data.materials.filter((item) => !item.corrupt)

  // 争点缺口与矩阵徽章同源（deriveGapIssueIds，统一排除损坏证据）
  const gapIds = deriveGapIssueIds(data)
  for (const issue of issues) {
    if (gapIds.has(issue.id)) {
      gaps.push({
        type: '争点无证明级证据',
        ref: `${issue.id} ${issue.title}`,
        hint: '补充可直接证明该争点的证据要点',
      })
    }
  }
  for (const point of evidence) {
    if (point.kind === 'TODO_VERIFY') {
      gaps.push({ type: '待核要点', ref: `${point.id} ${point.title}`, hint: point.content })
    }
  }
  for (const material of materials) {
    if (material.file && !material.file.exists) {
      gaps.push({
        type: '文件缺失',
        ref: `${material.id} ${material.path}`,
        hint: '原文件已被移动，需「重新指向」修复引用',
      })
    }
  }
  return gaps
}

export function GapTab() {
  const { detail } = useCaseUi()
  const gaps = deriveGaps(detail.data)

  return (
    <div className={panel}>
      <h3 className={panelTitle}>缺口清单（派生）</h3>
      {gaps.length === 0 ? (
        <p className={muted}>无缺口</p>
      ) : (
        <ul className="flex flex-col gap-2">
          {gaps.map((gap, index) => (
            <li key={`${gap.type}-${gap.ref}-${index}`} className={`${rowShell} flex flex-wrap items-center gap-2 py-1.5 text-[length:var(--fs-sm)]`}>
              <span className={chipWarn}>
                {gap.type}
              </span>
              <span className="text-[var(--legal-text)]">{gap.ref}</span>
              <span className={`${muted} min-w-0 truncate`}>{gap.hint}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}
