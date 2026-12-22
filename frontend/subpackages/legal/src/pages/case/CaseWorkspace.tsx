import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Archive, Pencil, RotateCcw, Sparkles, Trash2 } from 'lucide-react'
import * as api from '../../api/client'
import type { CaseDetail, CasePatch } from '../../types/case'
import { CASE_AREAS, clearCaseCoord, readCaseCoord, saveCaseCoord, writeCaseCoordToUrl, type CaseArea, type CaseCoord } from './caseDeepLink'
import { CaseUiContext, withWriteLock, type CaseUi } from './caseContext'
import { ArchiveModal, DeleteModal, RenameModal } from './caseModals'
import { AREA_LABELS } from './tasks'
import { TaskModal } from './TaskModal'
import { OverviewArea } from './areas/OverviewArea'
import { MaterialsArea } from './areas/MaterialsArea'
import { TimelineArea } from './areas/TimelineArea'
import { ResultsArea } from './areas/ResultsArea'
import { btn, btnGhost, btnPrimary, CaseStatusTag, useToast } from './ui'

/**
 * 案件工作区外壳：案件切换 + 四区路由（深链 area）+ 案件头「案件 AI 助手」按钮 + 归档横幅。
 *
 * 坐标读写只走 `caseDeepLink`（唯一来源）；「看板」= 显式离开案件（清坐标）；
 * board↔workspace 切换由 LegalWorkbenchApp 协调（onExit / onOpen 回调）。
 * v9.3：5 区收敛为 概述/材料/时间线/成果。
 * v3.10：案件头「案件 AI 助手」按钮直接打开 TaskModal（快捷任务 chips + 可编辑输入 + 发送），
 * 不再有下拉任务菜单；提交走 runCaseHandoff（D1 时序）。
 */
export function CaseWorkspace({ onExit }: { onExit: () => void }) {
  const [coord, setCoord] = useState<CaseCoord | null>(readCaseCoord)
  const [detail, setDetail] = useState<CaseDetail | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [modal, setModal] = useState<'rename' | 'delete' | 'archive' | null>(null)
  const [assistantOpen, setAssistantOpen] = useState(false)
  const [toastNode, toast] = useToast()

  const caseId = coord?.caseId ?? null

  // 当前坐标 / 详情的 ref 镜像：写队列与在途回填在回调里取「此刻」的值，
  // 避免闭包过期（切案后旧回调仍拿着旧 caseId / 旧 detail）。
  const caseIdRef = useRef<string | null>(caseId)
  caseIdRef.current = caseId
  const detailRef = useRef<CaseDetail | null>(null)

  /** 详情唯一写入口：ref 与 state 同步推进，队列内后继写拿到的永远是最新回填。 */
  const updateDetail = useCallback((next: CaseDetail | null) => {
    detailRef.current = next
    setDetail(next)
  }, [])

  // 吸顶头部：滚动后在顶部时出轻阴影（静止态无框无线，符合减线规则）
  const headRef = useRef<HTMLDivElement>(null)
  const [stuck, setStuck] = useState(false)
  useEffect(() => {
    const scroller = headRef.current?.closest('.legal-page')
    if (!scroller) return
    const onScroll = () => setStuck(scroller.scrollTop > 8)
    scroller.addEventListener('scroll', onScroll, { passive: true })
    onScroll()
    return () => scroller.removeEventListener('scroll', onScroll)
  }, [caseId])

  // 案件切换 → 重新拉详情（清空旧案详情，避免串案展示）
  useEffect(() => {
    if (!caseId) return
    let alive = true
    updateDetail(null)
    setLoadError(null)
    api
      .fetchCase(caseId)
      .then((next) => {
        if (!alive) return
        updateDetail(next)
        setLoadError(null)
      })
      .catch((error) => {
        if (alive) setLoadError(error instanceof Error ? error.message : String(error))
      })
    return () => {
      alive = false
    }
  }, [caseId, updateDetail])

  // 进工作区：写回 URL + 快照（§1.4 往返恢复的两个来源）
  useEffect(() => {
    if (!coord) return
    writeCaseCoordToUrl(coord)
    saveCaseCoord(coord)
  }, [coord])

  // 跨案校验：complete / pull 等在途回填若属于其他案件（切案竞态），直接丢弃，
  // 否则 A 案的 detail 会灌进 B 案。当前 caseId 从 ref 取，避免闭包过期。
  const applyDetail = useCallback(
    (next: CaseDetail) => {
      if (next.id !== caseIdRef.current) return
      updateDetail(next)
    },
    [updateDetail],
  )

  const patch = useCallback(
    async (patchBody: CasePatch | ((latest: CaseDetail) => CasePatch)) => {
      const targetId = caseIdRef.current
      if (!targetId) throw new Error('未选择案件')
      return withWriteLock(async () => {
        const latest = detailRef.current
        // 排队期间切案：请求体按旧案构建会灌进新案，放弃本次写
        if (caseIdRef.current !== targetId || latest?.id !== targetId) {
          throw new Error('案件已切换，本次操作未执行')
        }
        const body = typeof patchBody === 'function' ? patchBody(latest) : patchBody
        const next = await api.patchCase(targetId, body)
        if (caseIdRef.current === targetId) updateDetail(next)
        return next
      })
    },
    [updateDetail],
  )

  const goArea = useCallback(
    (area: CaseArea) => {
      if (!caseId) return
      setCoord({ caseId, area })
    },
    [caseId],
  )

  const handleExit = () => {
    clearCaseCoord()
    onExit()
  }

  const ui = useMemo<CaseUi | null>(() => {
    if (!caseId || !detail) return null
    return {
      caseId,
      detail,
      archived: detail.status === 'archived',
      applyDetail,
      patch,
      toast,
      goArea,
    }
  }, [caseId, detail, applyDetail, patch, toast, goArea])

  if (!coord) {
    // 判定层已按无坐标路由到看板，这里是竞态兜底（快照被并发清除等）
    return (
      <div className="legal-page case-page">
        <div className="case-stage flex min-h-[60vh] flex-col items-center justify-center gap-3 text-center">
          <p className="text-[length:var(--fs-sm)] text-[var(--legal-text-3)]">未选择案件</p>
          <button type="button" className={btn} onClick={onExit}>
            返回看板
          </button>
        </div>
      </div>
    )
  }

  const archived = detail?.status === 'archived'

  return (
    <div className="legal-page case-page">
      <div className="case-stage flex flex-col gap-4">
        {toastNode}

        {/* 标题行 + 页签整体吸顶（长页滚动仍可切区/返回）：负外边距抵消内边距，
            静止态几何与原先一致（h1 上沿仍在 67.5px 刻度）；滚动到顶才出轻阴影。
            标题行与文书起草/合同审查同刻度：items-start 让标题上沿与 56px 舞台内缘齐平
            （items-center 会被右侧 36px 按钮顶低 1~3px），标题字号用共用 .legal-head__title。
            动作分级：案件 AI 助手 = 主动作（主色）；改名/归档/恢复 = 低权重（ghost）；
            删除 = 单独图标按钮（aria-label 保留可访问名），避免四个同权重块并列与误触。 */}
        <div
          ref={headRef}
          className={`sticky top-0 z-20 -mx-2 -mb-3 -mt-3 flex flex-col gap-4 bg-[var(--legal-bg)] px-2 pb-3 pt-3 transition-shadow ${
            stuck ? 'shadow-[0_14px_22px_-18px_rgba(15,23,42,0.45)]' : ''
          }`}
        >
          <div className="flex flex-wrap items-start gap-3">
            <button type="button" className={btn} onClick={handleExit}>
              ← 看板
            </button>
            <h1 className="legal-head__title min-w-0 truncate">
              {detail?.name ?? coord.caseId}
            </h1>
            {detail && (
              <span className="self-center">
                <CaseStatusTag status={detail.status} />
              </span>
            )}

            {detail && (
              <div className="ml-auto flex flex-wrap items-center gap-1">
                {/* 案件 AI 助手唯一入口（v3.10）：按钮 → 直接打开弹层 */}
                <button
                  type="button"
                  className={btnPrimary}
                  disabled={archived}
                  onClick={() => setAssistantOpen(true)}
                >
                  <span className="flex items-center gap-1.5">
                    <Sparkles size={14} aria-hidden="true" /> 案件 AI 助手
                  </span>
                </button>
                {archived ? (
                  <button
                    type="button"
                    className={btnGhost}
                    onClick={() => {
                      withWriteLock(() => api.setCaseArchive(coord.caseId, 'restore'))
                        .then((next) => {
                          applyDetail(next)
                          toast('已恢复办理')
                        })
                        .catch((error) => toast(error instanceof Error ? error.message : String(error), 'err'))
                    }}
                  >
                    <span className="flex items-center gap-1.5">
                      <RotateCcw size={14} aria-hidden="true" /> 恢复办理
                    </span>
                  </button>
                ) : (
                  <>
                    <button type="button" className={btnGhost} onClick={() => setModal('rename')}>
                      <span className="flex items-center gap-1.5">
                        <Pencil size={14} aria-hidden="true" /> 改名
                      </span>
                    </button>
                    <button type="button" className={btnGhost} onClick={() => setModal('archive')}>
                      <span className="flex items-center gap-1.5">
                        <Archive size={14} aria-hidden="true" /> 归档
                      </span>
                    </button>
                  </>
                )}
                <button
                  type="button"
                  aria-label="删除案件"
                  title="删除案件"
                  onClick={() => setModal('delete')}
                  className="inline-flex h-[36px] w-[36px] items-center justify-center rounded-[var(--radius-control)] text-[var(--legal-text-3)] transition-colors hover:bg-[var(--legal-danger-bg)] hover:text-[var(--legal-danger)]"
                >
                  <Trash2 size={16} aria-hidden="true" />
                </button>
              </div>
            )}
          </div>

          <nav className="flex gap-1 overflow-x-auto" aria-label="案件区域">
            {CASE_AREAS.map((area) => (
              <button
                key={area}
                type="button"
                onClick={() => goArea(area)}
                aria-current={area === coord.area ? 'page' : undefined}
                className={
                  area === coord.area
                    ? 'shrink-0 rounded-[var(--radius-control)] bg-[var(--legal-accent-soft)] px-3.5 py-1.5 text-[length:var(--fs-md)] font-medium text-[var(--legal-accent,#0057ff)]'
                    : 'shrink-0 rounded-[var(--radius-control)] px-3.5 py-1.5 text-[length:var(--fs-md)] text-[var(--legal-text-2)] transition-colors hover:bg-[var(--legal-btn-hover)] hover:text-[var(--legal-text)]'
                }
              >
                {AREA_LABELS[area]}
              </button>
            ))}
          </nav>
        </div>

        {archived && (
          <div className="rounded-[var(--radius-md)] bg-[var(--legal-surface-2)] px-3.5 py-2.5 text-[length:var(--fs-sm)] text-[var(--legal-text-2)]">
            案件已归档：只读展示，业务写入已禁用（核心文件接口与会话不受影响）。
          </div>
        )}

        {loadError && (
          <div className="rounded-[var(--radius-control)] bg-[var(--legal-danger-bg)] px-3 py-2 text-[length:var(--fs-sm)] text-[var(--legal-danger)]">
            {loadError}
          </div>
        )}

        {!detail && !loadError && (
          <div className="flex flex-col gap-3" aria-hidden="true">
            <div className="h-3 w-1/3 animate-pulse rounded bg-[var(--legal-surface-2)]" />
            <div className="h-24 w-full animate-pulse rounded-[var(--radius-card)] bg-[var(--legal-surface-2)]" />
          </div>
        )}

        {detail && ui && (
          <CaseUiContext.Provider value={ui}>
            {coord.area === 'overview' ? (
              <OverviewArea />
            ) : coord.area === 'materials' ? (
              <MaterialsArea />
            ) : coord.area === 'timeline' ? (
              <TimelineArea />
            ) : (
              <ResultsArea />
            )}
            {assistantOpen && <TaskModal onClose={() => setAssistantOpen(false)} />}
          </CaseUiContext.Provider>
        )}

        {detail && modal === 'rename' && (
          <RenameModal detail={detail} onClose={() => setModal(null)} applyDetail={applyDetail} toast={toast} />
        )}
        {detail && modal === 'delete' && (
          <DeleteModal detail={detail} onClose={() => setModal(null)} onDeleted={handleExit} toast={toast} />
        )}
        {detail && modal === 'archive' && (
          <ArchiveModal detail={detail} onClose={() => setModal(null)} applyDetail={applyDetail} toast={toast} />
        )}
      </div>
    </div>
  )
}
