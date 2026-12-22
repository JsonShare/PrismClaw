import { useState, type ReactNode } from 'react'
import { Check, ChevronRight, Pencil, Plus, X } from 'lucide-react'
import type { Party, TodoItem } from '../../../types/case'
import { CASE_CATEGORIES } from '../../../data/expert'
import { useCaseUi } from '../caseContext'
import { DateField } from '../DateField'
import { TimelineAxis } from '../TimelineAxis'
import { btn, btnGhost, btnPrimary, CaseModal, CaseStatusTag, chipWarn, formatDateDisplay, input, muted, panel, panelTitle, rowShell } from '../ui'
import { cleanEntries, nextSequenceId } from './materialHelpers'

/**
 * 概述区（v9.3 三块，用户拍板的封闭清单）：
 *   ① 案件基本信息 —— 15 字段 label-over-value 网格 + 编辑弹层；
 *   ② 案件待办 —— 手动待办（增删勾选）+ 未完成期限；
 *   ③ 办案时间轴 —— 最近 5 条 + 「全部」跳时间线。
 * 原 5 区时代的 stageStatus 切换、案件会话、AI 助手面板、期限/时间线/工作记录
 * 分页全部移出（期限与记录归时间线区，会话入口在核心侧栏，AI 任务走案件头「AI 任务」菜单）。
 */

/** 15 展示项（顺序对齐原型参考图；`__status` 派生自信封，不走 data 载荷）。 */
const INFO_FIELDS: Array<{ key: string; label: string; mono?: boolean }> = [
  { key: 'caseNo', label: '审判案号', mono: true },
  { key: 'executionCaseNo', label: '执行案号', mono: true },
  { key: 'caseType', label: '案件类型' },
  { key: 'court', label: '受理法院/承办机关' },
  { key: 'stage', label: '当前程序阶段' },
  { key: '__status', label: '案件状态' },
  { key: 'cause', label: '案由' },
  { key: 'client', label: '委托人' },
  { key: 'parties', label: '对方当事人' },
  { key: 'filingDate', label: '立案日期', mono: true },
  { key: 'expectedCloseDate', label: '预计结案日期', mono: true },
  { key: 'remark', label: '备注' },
  { key: 'partyRole', label: '我方代理立场' },
  { key: 'claimAmount', label: '诉讼金额' },
  { key: 'judge', label: '承办法官' },
]

/** 快捷日期归一：`YYYY-M-D` / `M-D`（缺省补当前年）→ `YYYY-MM-DD`；非法返回 null。 */
function normalizeDue(raw: string): string | null | '' {
  const value = raw.trim()
  if (!value) return ''
  const full = /^(\d{4})-(\d{1,2})-(\d{1,2})$/.exec(value)
  if (full) {
    return `${full[1]}-${full[2].padStart(2, '0')}-${full[3].padStart(2, '0')}`
  }
  const short = /^(\d{1,2})-(\d{1,2})$/.exec(value)
  if (short) {
    const year = new Date().getFullYear()
    return `${year}-${short[1].padStart(2, '0')}-${short[2].padStart(2, '0')}`
  }
  return null
}

export function OverviewArea() {
  const { detail, patch, applyDetail, toast, goArea } = useCaseUi()
  const data = detail.data
  const todos = cleanEntries(data.todos)
  const deadlines = cleanEntries(data.deadlines)
  const openTodos = todos.filter((item) => !item.done)
  const openDeadlines = deadlines.filter((item) => item.status !== '已完成')
  const doneCount = (todos.length - openTodos.length) + (deadlines.length - openDeadlines.length)
  const openCount = openTodos.length + openDeadlines.length

  /* ── 15 字段展示 ── */
  /* 空值用弱化的破折号：让有值的字段在网格里自然「亮起来」（不删字段，信息结构不变） */
  const emptyDash = <span className="text-[var(--legal-text-3)]">—</span>
  const fieldValue = (key: string): ReactNode => {
    if (key === '__status') return detail.status === 'archived' ? <CaseStatusTag status={detail.status} /> : emptyDash
    if (key === 'parties') {
      const parties = cleanEntries(data.parties)
      return parties.length
        ? parties.map((party) => (party.role ? `${party.name}（${party.role}）` : party.name)).join('、')
        : emptyDash
    }
    const raw = (data as unknown as Record<string, unknown>)[key]
    if (typeof raw !== 'string' || !raw.trim()) return emptyDash
    // 日期字段走统一显示格式（YYYY-MM-DD），与期限/时间线/材料/成果一致
    return key === 'filingDate' || key === 'expectedCloseDate' ? formatDateDisplay(raw) : raw
  }

  /* ── 案件待办：手动待办表单 ── */
  const [todoText, setTodoText] = useState('')
  const [todoDue, setTodoDue] = useState('')

  const addTodo = async () => {
    const text = todoText.trim()
    if (!text) {
      toast('请输入待办内容', 'err')
      return
    }
    const due = normalizeDue(todoDue)
    if (due === null) {
      toast('日期格式应为 YYYY-MM-DD 或 MM-DD', 'err')
      return
    }
    try {
      applyDetail(
        await patch((latest) => {
          const existing = cleanEntries(latest.data.todos)
          const item: TodoItem = {
            id: nextSequenceId(existing.map((todo) => todo.id), 'T'),
            text,
            due: due || '',
            done: false,
          }
          return { todos: [item, ...existing] }
        }),
      )
      setTodoText('')
      setTodoDue('')
      toast('已添加待办')
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err')
    }
  }

  const toggleTodo = async (item: TodoItem) => {
    try {
      applyDetail(
        await patch((latest) => ({
          todos: cleanEntries(latest.data.todos).map((todo) =>
            todo.id === item.id ? { ...todo, done: !todo.done } : todo,
          ),
        })),
      )
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err')
    }
  }

  const removeTodo = async (item: TodoItem) => {
    try {
      applyDetail(
        await patch((latest) => ({
          todos: cleanEntries(latest.data.todos).filter((todo) => todo.id !== item.id),
        })),
      )
      toast('待办已删除')
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err')
    }
  }

  const finishDeadline = async (id: string) => {
    try {
      applyDetail(
        await patch((latest) => ({
          deadlines: cleanEntries(latest.data.deadlines).map((item) =>
            item.id === id ? { ...item, status: '已完成' } : item,
          ),
        })),
      )
      toast(`${id} 已完成`)
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err')
    }
  }

  /* ── 办案时间轴：最近 5 条（日期倒序） ── */
  const recent = [...cleanEntries(data.timeline)]
    .sort((a, b) => (a.date < b.date ? 1 : a.date > b.date ? -1 : 0))
    .slice(0, 5)

  const [editingInfo, setEditingInfo] = useState(false)

  return (
    <div className="flex flex-col gap-7">
      {/* ① 案件基本信息 */}
      <section className={panel}>
        <div className={panelTitle}>
          <span>案件基本信息</span>
          <button
            type="button"
            className={`${btnGhost} ml-auto`}
            disabled={detail.status === 'archived'}
            onClick={() => setEditingInfo(true)}
          >
            <span className="flex items-center gap-1.5">
              <Pencil size={14} aria-hidden="true" /> 编辑
            </span>
          </button>
        </div>
        <dl className="grid grid-cols-1 gap-x-6 gap-y-3.5 sm:grid-cols-2 xl:grid-cols-3">
          {INFO_FIELDS.map((field) => (
            <div key={field.key} className="min-w-0">
              <dt className="text-[length:var(--fs-xs)] text-[var(--legal-text-3)]">{field.label}</dt>
              <dd
                className={`mt-0.5 break-words text-[length:var(--fs-sm)] text-[var(--legal-text)] ${
                  field.mono ? 'mono' : ''
                }`}
              >
                {fieldValue(field.key)}
              </dd>
            </div>
          ))}
        </dl>
      </section>

      {/* ② 案件待办：手动待办 + 期限 */}
      <section className={panel}>
        <div className={panelTitle}>
          <span>案件待办</span>
          <span className="ml-auto flex items-center gap-2">
            <span className="panel-count text-[length:var(--fs-xs)] font-normal text-[var(--legal-text-3)]">
              未完成 <b className="text-[var(--legal-text)]">{openCount}</b> · 已完成 {doneCount}
            </span>
          </span>
        </div>

        <form
          className="mb-2 flex flex-wrap items-center gap-2"
          onSubmit={(event) => {
            event.preventDefault()
            void addTodo()
          }}
        >
          <input
            value={todoText}
            onChange={(event) => setTodoText(event.target.value)}
            placeholder="添加待办，回车快速创建，例如：准备开庭陈述提纲"
            aria-label="待办内容"
            maxLength={80}
            className={`${input} min-w-[240px] grow`}
          />
          <DateField
            value={todoDue}
            onChange={setTodoDue}
            placeholder="截止 MM-DD（可选）"
            ariaLabel="待办截止日期"
            title="截止日期，可填 12-31 或 2026-12-31，也可点右侧日历选择"
            className="w-[180px] shrink-0"
          />
          <button
            type="submit"
            className={btnPrimary}
            disabled={detail.status === 'archived'}
          >
            <span className="flex items-center gap-1.5">
              <Plus size={14} aria-hidden="true" /> 添加
            </span>
          </button>
        </form>

        {openCount === 0 && todos.length === 0 ? (
          <p className={muted}>暂无未完成事项，可在上方添加待办。</p>
        ) : (
          <ul className="flex flex-col gap-1">
            {openTodos.map((item) => (
              <li
                key={item.id}
                className={`${rowShell} group flex items-center gap-3 py-2 text-[length:var(--fs-sm)]`}
              >
                {/* 常显淡勾：一眼看出可勾选（不用 hover 才出现的隐形热区） */}
                <button
                  type="button"
                  aria-label={`完成待办 ${item.text}`}
                  disabled={detail.status === 'archived'}
                  onClick={() => void toggleTodo(item)}
                  className="grid h-[18px] w-[18px] shrink-0 place-items-center rounded-[5px] bg-[var(--legal-btn-hover)] text-[var(--legal-text-3)] transition-colors hover:bg-[var(--legal-success-soft)] hover:text-[var(--legal-success)] disabled:cursor-not-allowed disabled:opacity-40"
                >
                  <Check size={12} strokeWidth={3} aria-hidden="true" />
                </button>
                <span className="min-w-0 grow text-[var(--legal-text)]">{item.text}</span>
                <span className="mono shrink-0 text-[length:var(--fs-xs)] text-[var(--legal-text-3)]">
                  {item.due ? formatDateDisplay(item.due) : '无期限'}
                </span>
                <button
                  type="button"
                  aria-label={`删除待办 ${item.text}`}
                  disabled={detail.status === 'archived'}
                  onClick={() => void removeTodo(item)}
                  className="shrink-0 rounded p-1 text-[var(--legal-text-3)] opacity-0 transition-opacity hover:bg-[var(--legal-btn-hover)] hover:text-[var(--legal-danger)] focus-visible:opacity-100 group-hover:opacity-100 disabled:cursor-not-allowed disabled:opacity-40"
                >
                  <X size={14} aria-hidden="true" />
                </button>
              </li>
            ))}

            {openDeadlines.map((item) => (
              <li
                key={item.id}
                className={`${rowShell} group flex items-center gap-3 py-2 text-[length:var(--fs-sm)]`}
              >
                <span className={`${chipWarn} shrink-0`}>
                  期限
                </span>
                <span className="min-w-0 grow text-[var(--legal-text)]">{item.title}</span>
                <span className="mono shrink-0 text-[length:var(--fs-xs)] text-[var(--legal-text-3)]">
                  {formatDateDisplay(item.due) || '—'}
                </span>
                <button
                  type="button"
                  className={`${btnGhost} shrink-0`}
                  disabled={detail.status === 'archived'}
                  onClick={() => void finishDeadline(item.id)}
                >
                  完成
                </button>
                <button
                  type="button"
                  className={`${btnGhost} shrink-0`}
                  onClick={() => goArea('timeline')}
                >
                  时间轴
                </button>
              </li>
            ))}

            {todos
              .filter((item) => item.done)
              .map((item) => (
                <li
                  key={item.id}
                  className={`${rowShell} group flex items-center gap-3 py-2 text-[length:var(--fs-sm)] opacity-60`}
                >
                  <button
                    type="button"
                    aria-label={`恢复待办 ${item.text}`}
                    disabled={detail.status === 'archived'}
                    onClick={() => void toggleTodo(item)}
                    className="grid h-[18px] w-[18px] shrink-0 place-items-center rounded-[5px] bg-[var(--legal-success-soft)] text-[var(--legal-success)] disabled:cursor-not-allowed disabled:opacity-40"
                  >
                    <Check size={12} strokeWidth={3} aria-hidden="true" />
                  </button>
                  <span className="min-w-0 grow text-[var(--legal-text)] line-through">{item.text}</span>
                  <button
                    type="button"
                    aria-label={`删除待办 ${item.text}`}
                    disabled={detail.status === 'archived'}
                    onClick={() => void removeTodo(item)}
                    className="shrink-0 rounded p-1 text-[var(--legal-text-3)] opacity-0 transition-opacity hover:bg-[var(--legal-btn-hover)] hover:text-[var(--legal-danger)] focus-visible:opacity-100 group-hover:opacity-100 disabled:cursor-not-allowed disabled:opacity-40"
                  >
                    <X size={14} aria-hidden="true" />
                  </button>
                </li>
              ))}
          </ul>
        )}
      </section>

      {/* ③ 办案时间轴：最近 5 条 */}
      <section className={panel}>
        <div className={panelTitle}>
          <span>办案时间轴</span>
          <button
            type="button"
            className={`${btnGhost} ml-auto`}
            onClick={() => goArea('timeline')}
          >
            <span className="flex items-center gap-1">
              全部 {cleanEntries(data.timeline).length} 条
              <ChevronRight size={14} aria-hidden="true" />
            </span>
          </button>
        </div>
        {recent.length === 0 ? (
          <p className={muted}>暂无时间线事件。</p>
        ) : (
          <TimelineAxis items={recent} />
        )}
      </section>

      {editingInfo && <CaseInfoModal onClose={() => setEditingInfo(false)} />}
    </div>
  )
}

/* ── 案件信息编辑（14 个 data 字段整体 PATCH；案件名走改名弹层、状态走归档） ── */

/** 编辑弹层里的日期字段：走 DateField（可键入 + 日历点选），值仍是 YYYY-MM-DD 字符串。 */
const INFO_DATE_KEYS = new Set<string>(['filingDate', 'expectedCloseDate'])

function CaseInfoModal({ onClose }: { onClose: () => void }) {
  const { detail, patch, applyDetail, toast } = useCaseUi()
  const data = detail.data
  const [form, setForm] = useState({
    caseNo: data.caseNo,
    executionCaseNo: data.executionCaseNo,
    caseType: data.caseType,
    court: data.court,
    stage: data.stage,
    cause: data.cause,
    client: data.client,
    filingDate: data.filingDate,
    expectedCloseDate: data.expectedCloseDate,
    remark: data.remark,
    partyRole: data.partyRole,
    claimAmount: data.claimAmount,
    judge: data.judge,
  })
  const [parties, setParties] = useState<Party[]>(() =>
    cleanEntries(data.parties).map(({ name, role }) => ({ name, role })),
  )
  const [busy, setBusy] = useState(false)

  const setParty = (index: number, patchKey: keyof Party, value: string) =>
    setParties((prev) => prev.map((item, i) => (i === index ? { ...item, [patchKey]: value } : item)))

  const submit = async () => {
    if (busy) return
    if (parties.some((item) => !item.name.trim())) {
      toast('当事人名称不能为空', 'err')
      return
    }
    setBusy(true)
    try {
      applyDetail(
        await patch({
          ...form,
          parties: parties.map((item) => ({ name: item.name.trim(), role: item.role.trim() })),
        }),
      )
      toast('案件信息已更新')
      onClose()
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err')
    } finally {
      setBusy(false)
    }
  }

  const fields: Array<{ key: keyof typeof form; label: string; placeholder?: string; wide?: boolean }> = [
    { key: 'caseNo', label: '审判案号', placeholder: '可空（不伪造）' },
    { key: 'executionCaseNo', label: '执行案号', placeholder: '可空' },
    // caseType 渲染特判为类别 select（不消费 placeholder，见下方 fields.map）
    { key: 'caseType', label: '案件类型' },
    { key: 'court', label: '受理法院/承办机关', placeholder: '可空' },
    { key: 'stage', label: '当前程序阶段', placeholder: '例如：一审' },
    { key: 'cause', label: '案由', placeholder: '例如：服务合同纠纷' },
    { key: 'client', label: '委托人', placeholder: '可空' },
    { key: 'filingDate', label: '立案日期', placeholder: '例如：2026-01-20' },
    { key: 'expectedCloseDate', label: '预计结案日期', placeholder: '可空' },
    { key: 'partyRole', label: '我方代理立场', placeholder: '例如：原告' },
    { key: 'claimAmount', label: '诉讼金额', placeholder: '例如：120 万元' },
    { key: 'judge', label: '承办法官', placeholder: '可空' },
    { key: 'remark', label: '备注', placeholder: '可空', wide: true },
  ]

  return (
    <CaseModal
      title="编辑案件信息"
      sub="灰底字段可直接修改；案件状态由右上角「归档」管理（带归档前检查）"
      onClose={onClose}
      maxWidth={720}
    >
      <div className="flex flex-col gap-3">
        <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
          {fields.map((field) => {
            // §5.6：案件类型为类别 select（选项=映射表键；历史自由值保留可选，不静默改写）
            if (field.key === 'caseType') {
              const options = [
                ...(form.caseType ? [] : [{ value: '', label: '未选（按通用绑定专家）' }]),
                ...(form.caseType && !CASE_CATEGORIES.includes(form.caseType)
                  ? [{ value: form.caseType, label: `${form.caseType}（历史值）` }]
                  : []),
                ...CASE_CATEGORIES.map((category) => ({ value: category, label: category })),
              ]
              return (
                <label key={field.key} className="flex flex-col gap-1">
                  <span className="text-[length:var(--fs-sm)] text-[var(--legal-text-2)]">{field.label}</span>
                  <select
                    value={form.caseType}
                    onChange={(event) => setForm((prev) => ({ ...prev, caseType: event.target.value }))}
                    className={input}
                    aria-label="案件类型"
                  >
                    {options.map((option) => (
                      <option key={option.value} value={option.value}>
                        {option.label}
                      </option>
                    ))}
                  </select>
                </label>
              )
            }
            if (INFO_DATE_KEYS.has(field.key)) {
              return (
                <label key={field.key} className="flex flex-col gap-1">
                  <span className="text-[length:var(--fs-sm)] text-[var(--legal-text-2)]">{field.label}</span>
                  <DateField
                    value={form[field.key]}
                    onChange={(next) => setForm((prev) => ({ ...prev, [field.key]: next }))}
                    placeholder={field.placeholder}
                  />
                </label>
              )
            }
            return (
              <label
                key={field.key}
                className={`flex flex-col gap-1 ${field.wide ? 'md:col-span-2' : ''}`}
              >
                <span className="text-[length:var(--fs-sm)] text-[var(--legal-text-2)]">{field.label}</span>
                <input
                  value={form[field.key]}
                  placeholder={field.placeholder}
                  onChange={(event) => setForm((prev) => ({ ...prev, [field.key]: event.target.value }))}
                  className={input}
                />
              </label>
            )
          })}
        </div>

        <div className="flex flex-col gap-1.5">
          <span className="text-[length:var(--fs-sm)] text-[var(--legal-text-2)]">对方当事人</span>
          {parties.length === 0 && <span className={muted}>未填</span>}
          {parties.map((party, index) => (
            <div key={index} className="flex gap-2">
              <label className="flex min-w-0 grow flex-col gap-1">
                <span className="text-[length:var(--fs-xs)] text-[var(--legal-text-3)]">名称</span>
                <input
                  value={party.name}
                  placeholder="例如：某某科技有限公司"
                  onChange={(event) => setParty(index, 'name', event.target.value)}
                  className={input}
                />
              </label>
              <label className="w-32 shrink-0 flex-col gap-1">
                <span className="text-[length:var(--fs-xs)] text-[var(--legal-text-3)]">地位</span>
                <input
                  value={party.role}
                  placeholder="例如：被告"
                  onChange={(event) => setParty(index, 'role', event.target.value)}
                  className={input}
                />
              </label>
              <button
                type="button"
                className={`${btn} mt-auto`}
                aria-label={`删除当事人 ${party.name || index + 1}`}
                onClick={() => setParties((prev) => prev.filter((_, i) => i !== index))}
              >
                删除
              </button>
            </div>
          ))}
          <div>
            <button
              type="button"
              className={btn}
              onClick={() => setParties((prev) => [...prev, { name: '', role: '' }])}
            >
              添加当事人
            </button>
          </div>
        </div>

        <div className="flex justify-end gap-2">
          <button type="button" className={btn} onClick={onClose} disabled={busy}>
            取消
          </button>
          <button type="button" className={btnPrimary} onClick={() => void submit()} disabled={busy}>
            {busy ? '保存中…' : '保存'}
          </button>
        </div>
      </div>
    </CaseModal>
  )
}
