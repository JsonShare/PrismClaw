import { useState } from 'react'
import { Check, Pencil, Plus } from 'lucide-react'
import type { Deadline, TimelineEntry, WorkLog } from '../../../types/case'
import { useCaseUi } from '../caseContext'
import { DateField } from '../DateField'
import { TimelineAxis } from '../TimelineAxis'
import { btn, btnGhost, btnPrimary, CaseModal, chipSuccess, formatDateDisplay, input, muted, panel, panelTitle, rowShell } from '../ui'
import { cleanEntries, nextSequenceId } from './materialHelpers'

/**
 * 时间线区（v9.3 全案唯一维护处）：期限（完成/撤销/编辑/新增）+ 工作记录 +
 * 工作时间线（冲突日期并列、删除）。
 * 数据全部经 PATCH 整体替换（数组写锁内按最新 detail 构建，防并发丢写）。
 */
export function TimelineArea() {
  const { detail, archived, patch, applyDetail, toast } = useCaseUi()
  const data = detail.data
  const deadlines = cleanEntries(data.deadlines)
  const logs = cleanEntries(data.workLogs)
  const timeline = cleanEntries(data.timeline)

  const [addingDeadline, setAddingDeadline] = useState(false)
  const [addingLog, setAddingLog] = useState(false)
  const [addingEvent, setAddingEvent] = useState(false)
  const [editingDeadline, setEditingDeadline] = useState<Deadline | null>(null)

  const setDeadlineStatus = async (id: string, status: '待办' | '已完成') => {
    try {
      applyDetail(
        await patch((latest) => ({
          deadlines: cleanEntries(latest.data.deadlines).map((item) =>
            item.id === id ? { ...item, status } : item,
          ),
        })),
      )
      toast(status === '已完成' ? `${id} 已完成` : `${id} 已恢复为待办`)
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err')
    }
  }

  const removeEvent = async (index: number, target: TimelineEntry) => {
    try {
      applyDetail(
        await patch((latest) => ({
          timeline: cleanEntries(latest.data.timeline).filter(
            (item, i) => !(i === index && item.date === target.date && item.event === target.event),
          ),
        })),
      )
      toast('已删除事件')
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err')
    }
  }

  return (
    <div className="flex flex-col gap-7">
      <div className="grid grid-cols-1 gap-x-8 gap-y-7 md:grid-cols-2">
        {/* 期限 */}
        <section className={panel}>
          <div className={panelTitle}>
            <span>期限</span>
            <button
              type="button"
              className={`${btnGhost} ml-auto`}
              disabled={archived}
              onClick={() => setAddingDeadline(true)}
            >
              <span className="flex items-center gap-1.5">
                <Plus size={14} aria-hidden="true" /> 新增期限
              </span>
            </button>
          </div>
          {deadlines.length === 0 ? (
            <p className={muted}>暂无期限</p>
          ) : (
            <ul className="flex flex-col gap-2">
              {deadlines.map((item) => (
                <li
                  key={item.id}
                  className={`${rowShell} group flex flex-wrap items-center gap-2 py-1.5 text-[length:var(--fs-sm)]`}
                >
                  <span className={`${muted} mono shrink-0`}>{item.id}</span>
                  <span className="min-w-0 grow text-[var(--legal-text)]">{item.title}</span>
                  <span className={`${muted} mono shrink-0`}>{formatDateDisplay(item.due) || '—'}</span>
                  {item.status === '待办' ? (
                    <button
                      type="button"
                      className={`${btnGhost} shrink-0`}
                      disabled={archived}
                      onClick={() => void setDeadlineStatus(item.id, '已完成')}
                    >
                      <span className="flex items-center gap-1.5">
                        <Check size={14} aria-hidden="true" /> 完成
                      </span>
                    </button>
                  ) : (
                    <button
                      type="button"
                      className={`${btnGhost} shrink-0`}
                      disabled={archived}
                      title="撤销完成，恢复为待办"
                      onClick={() => void setDeadlineStatus(item.id, '待办')}
                    >
                      <span className="flex items-center gap-1.5">
                        <span className={chipSuccess}>
                          已完成
                        </span>
                      </span>
                    </button>
                  )}
                  <button
                    type="button"
                    className={`${btnGhost} shrink-0`}
                    disabled={archived}
                    onClick={() => setEditingDeadline(item)}
                  >
                    <span className="flex items-center gap-1.5">
                      <Pencil size={14} aria-hidden="true" /> 编辑
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </section>

        {/* 工作记录 */}
        <section className={panel}>
          <div className={panelTitle}>
            <span>工作记录</span>
            <button
              type="button"
              className={`${btnGhost} ml-auto`}
              disabled={archived}
              onClick={() => setAddingLog(true)}
            >
              <span className="flex items-center gap-1.5">
                <Plus size={14} aria-hidden="true" /> 新增记录
              </span>
            </button>
          </div>
          {logs.length === 0 ? (
            <p className={muted}>暂无工作记录</p>
          ) : (
            <ul className="flex flex-col gap-2">
              {logs.map((item, index) => (
                <li
                  key={`${item.date}-${index}`}
                  className={`${rowShell} flex gap-2 py-1.5 text-[length:var(--fs-sm)]`}
                >
                  <time className={`${muted} mono shrink-0`}>{formatDateDisplay(item.date) || '—'}</time>
                  <span className="text-[var(--legal-text)]">{item.text}</span>
                </li>
              ))}
            </ul>
          )}
        </section>
      </div>

      {/* 工作时间线（全案唯一维护处） */}
      <section className={panel}>
        <div className={panelTitle}>
          <span>工作时间线</span>
          <span className="ml-auto flex gap-2">
            <button
              type="button"
              className={btnGhost}
              disabled={archived}
              onClick={() => setAddingEvent(true)}
            >
              <span className="flex items-center gap-1.5">
                <Plus size={14} aria-hidden="true" /> 新增事件
              </span>
            </button>
          </span>
        </div>
        {timeline.length === 0 ? (
          <p className={muted}>暂无时间线</p>
        ) : (
          <TimelineAxis
            items={timeline}
            onRemove={archived ? undefined : (item, index) => void removeEvent(index, item)}
          />
        )}
      </section>

      {addingDeadline && <NewDeadlineModal onClose={() => setAddingDeadline(false)} />}
      {editingDeadline && (
        <EditDeadlineModal deadline={editingDeadline} onClose={() => setEditingDeadline(null)} />
      )}
      {addingLog && <NewWorkLogModal onClose={() => setAddingLog(false)} />}
      {addingEvent && <NewTimelineModal onClose={() => setAddingEvent(false)} />}
    </div>
  )
}

/* ── 新增期限（D 编号 max+1，deadlines 整体替换） ────────── */

function NewDeadlineModal({ onClose }: { onClose: () => void }) {
  const { detail, patch, applyDetail, toast } = useCaseUi()
  const [title, setTitle] = useState('')
  const [due, setDue] = useState('')
  const [busy, setBusy] = useState(false)
  const nextId = nextSequenceId(
    cleanEntries(detail.data.deadlines).map((item) => item.id),
    'D',
  )

  const submit = async () => {
    if (!title.trim() || busy) return
    setBusy(true)
    try {
      let createdId = ''
      applyDetail(
        await patch((latest) => {
          const existing = cleanEntries(latest.data.deadlines)
          const deadline: Deadline = {
            id: nextSequenceId(existing.map((item) => item.id), 'D'),
            due: due.trim(),
            title: title.trim(),
            status: '待办',
          }
          createdId = deadline.id
          return { deadlines: [...existing, deadline] }
        }),
      )
      toast(`已新增期限（${createdId}）`)
      onClose()
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err')
    } finally {
      setBusy(false)
    }
  }

  return (
    <CaseModal title="新增期限" sub={`新期限编号 ${nextId}`} onClose={onClose}>
      <div className="flex flex-col gap-3">
        <label className="flex flex-col gap-1">
          <span className="text-[length:var(--fs-sm)] text-[var(--legal-text-2)]">事项</span>
          <input
            value={title}
            onChange={(event) => setTitle(event.target.value)}
            placeholder="例如：举证截止"
            className={input}
            autoFocus
          />
        </label>
        <label className="flex flex-col gap-1">
          <span className="text-[length:var(--fs-sm)] text-[var(--legal-text-2)]">时间（可空）</span>
          <DateField
            value={due}
            onChange={setDue}
            placeholder="例如：2026-12-25 14:00"
            withTime
          />
        </label>
        <div className="flex justify-end gap-2">
          <button type="button" className={btn} onClick={onClose} disabled={busy}>
            取消
          </button>
          <button
            type="button"
            className={btnPrimary}
            onClick={() => void submit()}
            disabled={busy || !title.trim()}
          >
            {busy ? '保存中…' : '创建'}
          </button>
        </div>
      </div>
    </CaseModal>
  )
}

/* ── 编辑期限（标题/时间，id 与状态不动） ─────────────────── */

function EditDeadlineModal({ deadline, onClose }: { deadline: Deadline; onClose: () => void }) {
  const { patch, applyDetail, toast } = useCaseUi()
  const [title, setTitle] = useState(deadline.title)
  const [due, setDue] = useState(deadline.due)
  const [busy, setBusy] = useState(false)

  const submit = async () => {
    if (!title.trim() || busy) return
    setBusy(true)
    try {
      applyDetail(
        await patch((latest) => ({
          deadlines: cleanEntries(latest.data.deadlines).map((item) =>
            item.id === deadline.id ? { ...item, title: title.trim(), due: due.trim() } : item,
          ),
        })),
      )
      toast(`${deadline.id} 已更新`)
      onClose()
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err')
    } finally {
      setBusy(false)
    }
  }

  return (
    <CaseModal title="编辑期限" sub={deadline.id} onClose={onClose}>
      <div className="flex flex-col gap-3">
        <label className="flex flex-col gap-1">
          <span className="text-[length:var(--fs-sm)] text-[var(--legal-text-2)]">事项</span>
          <input
            value={title}
            onChange={(event) => setTitle(event.target.value)}
            className={input}
            autoFocus
          />
        </label>
        <label className="flex flex-col gap-1">
          <span className="text-[length:var(--fs-sm)] text-[var(--legal-text-2)]">时间（可空）</span>
          <DateField
            value={due}
            onChange={setDue}
            placeholder="例如：2026-12-25 14:00"
            withTime
          />
        </label>
        <div className="flex justify-end gap-2">
          <button type="button" className={btn} onClick={onClose} disabled={busy}>
            取消
          </button>
          <button
            type="button"
            className={btnPrimary}
            onClick={() => void submit()}
            disabled={busy || !title.trim()}
          >
            {busy ? '保存中…' : '保存'}
          </button>
        </div>
      </div>
    </CaseModal>
  )
}

/* ── 新增工作记录（workLogs 整体替换追加） ───────────────── */

function NewWorkLogModal({ onClose }: { onClose: () => void }) {
  const { patch, applyDetail, toast } = useCaseUi()
  const [date, setDate] = useState('')
  const [text, setText] = useState('')
  const [busy, setBusy] = useState(false)

  const submit = async () => {
    if (!text.trim() || busy) return
    setBusy(true)
    try {
      applyDetail(
        await patch((latest) => {
          const existing = cleanEntries(latest.data.workLogs)
          const log: WorkLog = { date: date.trim(), text: text.trim() }
          return { workLogs: [...existing, log] }
        }),
      )
      toast('已新增工作记录')
      onClose()
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err')
    } finally {
      setBusy(false)
    }
  }

  return (
    <CaseModal title="新增工作记录" onClose={onClose}>
      <div className="flex flex-col gap-3">
        <label className="flex flex-col gap-1">
          <span className="text-[length:var(--fs-sm)] text-[var(--legal-text-2)]">日期（可空）</span>
          <DateField value={date} onChange={setDate} placeholder="例如：2026-12-20" />
        </label>
        <label className="flex flex-col gap-1">
          <span className="text-[length:var(--fs-sm)] text-[var(--legal-text-2)]">内容</span>
          <textarea
            value={text}
            onChange={(event) => setText(event.target.value)}
            rows={3}
            className={`${input} resize-y`}
            autoFocus
          />
        </label>
        <div className="flex justify-end gap-2">
          <button type="button" className={btn} onClick={onClose} disabled={busy}>
            取消
          </button>
          <button
            type="button"
            className={btnPrimary}
            onClick={() => void submit()}
            disabled={busy || !text.trim()}
          >
            {busy ? '保存中…' : '创建'}
          </button>
        </div>
      </div>
    </CaseModal>
  )
}

/* ── 新增时间线事件（timeline 整体替换追加，§6.1 白名单字段） ── */

function NewTimelineModal({ onClose }: { onClose: () => void }) {
  const { patch, applyDetail, toast } = useCaseUi()
  const [date, setDate] = useState('')
  const [event, setEvent] = useState('')
  const [ref, setRef] = useState('')
  const [tone, setTone] = useState<TimelineEntry['tone']>('normal')
  const [busy, setBusy] = useState(false)

  const submit = async () => {
    if (!event.trim() || busy) return
    setBusy(true)
    try {
      applyDetail(
        await patch((latest) => {
          const entry: TimelineEntry = {
            date: date.trim(),
            event: event.trim(),
            ref: ref.trim(),
            tone,
          }
          return { timeline: [...cleanEntries(latest.data.timeline), entry] }
        }),
      )
      toast('已新增事件')
      onClose()
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err')
    } finally {
      setBusy(false)
    }
  }

  return (
    <CaseModal title="新增时间线事件" onClose={onClose}>
      <div className="flex flex-col gap-3">
        <label className="flex flex-col gap-1">
          <span className="text-[length:var(--fs-sm)] text-[var(--legal-text-2)]">日期（可空）</span>
          <DateField value={date} onChange={setDate} placeholder="例如：2026-12-20" />
        </label>
        <label className="flex flex-col gap-1">
          <span className="text-[length:var(--fs-sm)] text-[var(--legal-text-2)]">事件</span>
          <input
            value={event}
            onChange={(event) => setEvent(event.target.value)}
            placeholder="例如：收到对方答辩状"
            className={input}
            autoFocus
          />
        </label>
        <label className="flex flex-col gap-1">
          <span className="text-[length:var(--fs-sm)] text-[var(--legal-text-2)]">引用标注（可空）</span>
          <input
            value={ref}
            onChange={(event) => setRef(event.target.value)}
            placeholder="例如：E001|对方主张 · 待核"
            className={input}
          />
        </label>
        <label className="flex flex-col gap-1">
          <span className="text-[length:var(--fs-sm)] text-[var(--legal-text-2)]">日期口径</span>
          <select
            value={tone}
            onChange={(event) => setTone(event.target.value as TimelineEntry['tone'])}
            aria-label="日期口径"
            className={input}
          >
            <option value="normal">正常</option>
            <option value="conflict">冲突日期</option>
          </select>
        </label>
        <div className="flex justify-end gap-2">
          <button type="button" className={btn} onClick={onClose} disabled={busy}>
            取消
          </button>
          <button
            type="button"
            className={btnPrimary}
            onClick={() => void submit()}
            disabled={busy || !event.trim()}
          >
            {busy ? '保存中…' : '创建'}
          </button>
        </div>
      </div>
    </CaseModal>
  )
}
