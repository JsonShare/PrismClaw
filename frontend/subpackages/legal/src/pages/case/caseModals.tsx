import { useEffect, useState } from 'react'
import * as api from '../../api/client'
import { ApiError } from '../../api/client'
import type { CaseDetail } from '../../types/case'
import { withWriteLock } from './caseContext'
import { btn, btnDanger, btnPrimary, CaseModal, input, inputDanger, muted, validateCaseName } from './ui'

function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : String(error)
}

/* ── 改名（信封权威 + G1 best-effort 同步，§5.4） ─────── */

export function RenameModal({
  detail,
  onClose,
  applyDetail,
  toast,
}: {
  detail: CaseDetail
  onClose: () => void
  applyDetail: (detail: CaseDetail) => void
  toast: (message: string, kind?: 'ok' | 'err') => void
}) {
  const [name, setName] = useState(detail.name)
  const [busy, setBusy] = useState(false)
  const error = validateCaseName(name)

  const submit = async () => {
    if (error) return
    setBusy(true)
    try {
      // 写串行：改名（信封 PATCH + 工作区同步）整体占一个写槽
      await withWriteLock(async () => {
        const next = await api.patchCase(detail.id, { name: name.trim() })
        applyDetail(next)
        try {
          await api.renameWorkspace(detail.id, name.trim())
        } catch {
          toast('工作区显示名未同步', 'err') // best-effort：不阻塞改名
        }
      })
      toast('案件已改名')
      onClose()
    } catch (err) {
      toast(messageOf(err), 'err')
    } finally {
      setBusy(false)
    }
  }

  return (
    <CaseModal title="改名" sub="案件名" onClose={onClose}>
      <div className="flex flex-col gap-3">
        <label className="flex flex-col gap-1">
          <span className="text-[length:var(--fs-sm)] text-[var(--legal-text-2)]">案件名</span>
          <input
            value={name}
            onChange={(event) => setName(event.target.value)}
            className={error ? inputDanger : input}
            autoFocus
          />
          <span className={error ? 'text-[length:var(--fs-xs)] text-[var(--legal-danger)]' : muted}>
            {error ?? '中文 / 字母 / 数字 / 空格 / _ / -，≤64 字符'}
          </span>
        </label>
        <div className="flex justify-end gap-2">
          <button type="button" className={btn} onClick={onClose}>
            取消
          </button>
          <button type="button" className={btnPrimary} onClick={() => void submit()} disabled={busy || !!error}>
            {busy ? '保存中…' : '保存'}
          </button>
        </div>
      </div>
    </CaseModal>
  )
}

/* ── 删除（警示 → 逐字输入 → 一次 DELETE 消费四分支，§5.2） ── */

export function DeleteModal({
  detail,
  onClose,
  onDeleted,
  toast,
}: {
  detail: CaseDetail
  onClose: () => void
  onDeleted: () => void
  toast: (message: string, kind?: 'ok' | 'err') => void
}) {
  const [typed, setTyped] = useState('')
  const [sessionLabel, setSessionLabel] = useState('…')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  // 会话数提交前现查（limit≤200：has_more 一律显示 "200+"，不把首页当总数）
  useEffect(() => {
    let alive = true
    api
      .fetchSessions({ workspaceId: detail.id, limit: 200 })
      .then((res) => {
        if (alive) setSessionLabel(res.hasMore ? '200+' : String(res.items.length))
      })
      .catch(() => {
        if (alive) setSessionLabel('—')
      })
    return () => {
      alive = false
    }
  }, [detail.id])

  const confirmed = typed === detail.name

  const confirm = async () => {
    if (!confirmed || busy) return
    setBusy(true)
    setError('')
    try {
      const res = await withWriteLock(() => api.deleteWorkspace(detail.id))
      if (!res.ok) {
        setError('删除未完成，请重试') // ok:false：目录与元数据保留，弹层不关
        return
      }
      if (res.failed_sessions > 0) toast('工作区已删除，但部分会话清理失败；核心侧栏将在下次刷新时更新', 'err')
      else toast('案件已删除，核心侧栏将在下次刷新时更新')
      // 让提示可见一瞬再切回看板（toast 随工作区卸载一起消失）
      window.setTimeout(onDeleted, 800)
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        setError('请先停止进行中的任务') // 在途 run，未删除
        return
      }
      setError(messageOf(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <CaseModal title="删除案件" sub="物理删除，不可恢复" onClose={onClose}>
      <div className="flex flex-col gap-3">
        <div className="rounded-[var(--radius-control)] bg-[var(--legal-danger-bg)] px-3 py-2 text-[length:var(--fs-sm)] text-[var(--legal-danger)]">
          <p>将永久删除：</p>
          <ul className="mt-1 list-inside list-disc">
            <li>元数据 workbench-data.json（案件信息、证据、争点、运行记录）</li>
            <li>materials/ 全部资料文件（{detail.derived.counts.materials} 份）</li>
            <li>{sessionLabel} 个会话（运行中的任务会被阻止删除）</li>
          </ul>
        </div>

        <label className="flex flex-col gap-1">
          <span className="text-[length:var(--fs-sm)] text-[var(--legal-text-2)]">
            输入案件名以确认：<b>{detail.name}</b>
          </span>
          <input
            value={typed}
            onChange={(event) => setTyped(event.target.value)}
            placeholder="逐字输入案件名"
            autoComplete="off"
            className={typed && !confirmed ? inputDanger : input}
            autoFocus
          />
          {typed && !confirmed && (
            <span className="text-[length:var(--fs-xs)] text-[var(--legal-danger)]">与案件名不一致</span>
          )}
        </label>

        {error && (
          <p className="rounded-[var(--radius-control)] bg-[var(--legal-danger-bg)] px-3 py-2 text-[length:var(--fs-sm)] text-[var(--legal-danger)]">
            {error}
          </p>
        )}

        <div className="flex justify-end gap-2">
          <button type="button" className={btn} onClick={onClose} disabled={busy}>
            取消
          </button>
          <button
            type="button"
            className={btnDanger}
            onClick={() => void confirm()}
            disabled={!confirmed || busy}
          >
            {busy ? '删除中…' : '确认删除'}
          </button>
        </div>
      </div>
    </CaseModal>
  )
}

/* ── 归档确认（§5.5：归档后只读，可随时恢复） ─────────── */

export function ArchiveModal({
  detail,
  onClose,
  applyDetail,
  toast,
}: {
  detail: CaseDetail
  onClose: () => void
  applyDetail: (detail: CaseDetail) => void
  toast: (message: string, kind?: 'ok' | 'err') => void
}) {
  const [busy, setBusy] = useState(false)

  const confirm = async () => {
    if (busy) return
    setBusy(true)
    try {
      const next = await withWriteLock(() => api.setCaseArchive(detail.id, 'archive'))
      applyDetail(next)
      toast('已归档（只读，可恢复）')
      onClose()
    } catch (err) {
      toast(messageOf(err), 'err')
    } finally {
      setBusy(false)
    }
  }

  return (
    <CaseModal title="归档确认" sub="归档后只读，可随时恢复" onClose={onClose}>
      <div className="flex flex-col gap-3">
        <p className="text-[length:var(--fs-sm)] text-[var(--legal-text-2)]">
          归档后案件仅只读展示，可随时恢复办理。
        </p>
        <div className="flex justify-end gap-2">
          <button type="button" className={btn} onClick={onClose}>
            取消
          </button>
          <button
            type="button"
            className={btnPrimary}
            onClick={() => void confirm()}
            disabled={busy}
          >
            {busy ? '归档中…' : '确认归档'}
          </button>
        </div>
      </div>
    </CaseModal>
  )
}
