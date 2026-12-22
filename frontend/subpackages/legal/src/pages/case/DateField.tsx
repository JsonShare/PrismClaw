/**
 * 案件域日期输入（可键入 + 日历点选）。
 *
 * 为什么要它：
 *   · 案件看板/工作区里有多处「日期」「日期+时间」输入（待办截止、立案日期、预计结案日期、
 *     期限时间、工作记录日期、时间线事件日期），原先都是裸 text 框——用户不知道格式、
 *     也没法点选；
 *   · 原生 `<input type="date">` 只有右侧小图标能弹日历、点文本区只能分段改，且样式无法
 *     跟随 `--legal-*` 令牌（见 components/DateInput.tsx 的取舍）；
 *   · 这里把**输入框保留为真 input**（可照旧键入 `2026-12-25`、`12-31`、`2026-12-25 14:00`，
 *     不校验不格式化——校验仍由调用方负责），右侧日历图标点开日期选择面板，点日期把
 *     规范值写回。面板用 fixed 定位，避免被 CaseModal 的滚动容器裁剪或被吸顶头挡住。
 */

import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { CalendarDays, ChevronLeft, ChevronRight } from 'lucide-react'
import { input } from './ui'

type View = 'days' | 'months' | 'years'

const WEEKDAYS = ['一', '二', '三', '四', '五', '六', '日'] as const

function pad(value: number): string {
  return value < 10 ? `0${value}` : String(value)
}

/** 本地年月日拼串（不用 toISOString：那是 UTC，东八区早 8 点会差一天）。 */
function toValue(date: Date): string {
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`
}

interface ParsedDate {
  year: number
  /** 0-based */
  month: number
  day: number
  /** `HH:mm`，没有则空串 */
  time: string
  /** true = 含年份的完整日期（可安全拼时间写回）；false = `MM-DD` 快捷写法 */
  full: boolean
}

/** 宽容解析：`YYYY-M-D` / `YYYY/MM/DD` / 可选 ` HH:mm` / `MM-DD`（补当前年）。非法返回 null。 */
function parseValue(raw: string): ParsedDate | null {
  const value = raw.trim()
  if (!value) return null
  const full = /^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?:[ T](\d{1,2})[:：](\d{2}))?$/.exec(value)
  let year: number
  let month: number
  let day: number
  let time = ''
  let isFull = false
  if (full) {
    year = Number(full[1])
    month = Number(full[2]) - 1
    day = Number(full[3])
    if (full[4] !== undefined) time = `${pad(Number(full[4]))}:${full[5]}`
    isFull = true
  } else {
    const short = /^(\d{1,2})[-/.](\d{1,2})$/.exec(value)
    if (!short) return null
    year = new Date().getFullYear()
    month = Number(short[1]) - 1
    day = Number(short[2])
  }
  const date = new Date(year, month, day)
  if (date.getFullYear() !== year || date.getMonth() !== month || date.getDate() !== day) return null
  if (time && (Number(time.split(':')[0]) > 23 || Number(time.split(':')[1]) > 59)) time = ''
  return { year, month, day, time, full: isFull }
}

/** 周一起点的 6×7 日期格：固定 42 格，切月时面板高度不跳。 */
function monthCells(year: number, month: number): Date[] {
  const lead = (new Date(year, month, 1).getDay() + 6) % 7
  const first = new Date(year, month, 1 - lead)
  return Array.from({ length: 42 }, (_, index) =>
    new Date(first.getFullYear(), first.getMonth(), first.getDate() + index),
  )
}

interface DateFieldProps {
  id?: string
  value: string
  onChange: (value: string) => void
  placeholder?: string
  ariaLabel?: string
  title?: string
  /** 允许附带时间（期限「时间（可空）」）：面板多一行可键入的时间，写回 `YYYY-MM-DD HH:mm` */
  withTime?: boolean
  disabled?: boolean
  /** 外层宽度类（默认 w-full；行内小框传 w-[150px] 之类） */
  className?: string
}

interface Cursor {
  year: number
  month: number
  /** 年视图当前页的第一年 */
  yearPage: number
}

const dayCell = 'grid h-8 place-items-center rounded-[var(--radius-control)] text-[length:var(--fs-xs)] tabular-nums transition-colors'

export function DateField({
  id,
  value,
  onChange,
  placeholder = '选择日期',
  ariaLabel,
  title,
  withTime = false,
  disabled = false,
  className = 'w-full',
}: DateFieldProps) {
  const [open, setOpen] = useState(false)
  const [view, setView] = useState<View>('days')
  const [time, setTime] = useState('')
  const [cursor, setCursor] = useState<Cursor>(() => {
    const parsed = parseValue(value)
    const base = parsed ? new Date(parsed.year, parsed.month, parsed.day) : new Date()
    return { year: base.getFullYear(), month: base.getMonth(), yearPage: base.getFullYear() - 5 }
  })
  const [pos, setPos] = useState({ left: 0, top: 0 })

  const rootRef = useRef<HTMLDivElement | null>(null)
  const inputRef = useRef<HTMLInputElement | null>(null)
  const panelRef = useRef<HTMLDivElement | null>(null)

  const parsed = useMemo(() => parseValue(value), [value])
  const selectedIso = parsed ? toValue(new Date(parsed.year, parsed.month, parsed.day)) : ''
  const today = useMemo(() => new Date(), [])
  const cells = useMemo(() => monthCells(cursor.year, cursor.month), [cursor.year, cursor.month])
  const years = useMemo(() => Array.from({ length: 12 }, (_, i) => cursor.yearPage + i), [cursor.yearPage])

  const closeAndFocus = useCallback(() => {
    setOpen(false)
    inputRef.current?.focus()
  }, [])

  const togglePanel = useCallback(() => {
    setOpen((prev) => {
      if (prev) return false
      const current = parseValue(value)
      const base = current ? new Date(current.year, current.month, current.day) : new Date()
      setCursor({ year: base.getFullYear(), month: base.getMonth(), yearPage: base.getFullYear() - 5 })
      setTime(current?.time ?? '')
      setView('days')
      return true
    })
  }, [value])

  /* 面板 fixed 定位：锚在输入框下方，下方不够就翻到上方，并夹在视口内；滚动/缩放跟随。 */
  useLayoutEffect(() => {
    if (!open) return
    const update = () => {
      const anchor = rootRef.current?.getBoundingClientRect()
      const panel = panelRef.current
      if (!anchor || !panel) return
      const gap = 6
      const margin = 8
      const width = panel.offsetWidth
      const height = panel.offsetHeight
      let left = anchor.left
      if (left + width > window.innerWidth - margin) left = window.innerWidth - width - margin
      left = Math.max(margin, left)
      let top = anchor.bottom + gap
      if (top + height > window.innerHeight - margin) {
        const above = anchor.top - height - gap
        top = above >= margin ? above : Math.max(margin, window.innerHeight - height - margin)
      }
      setPos({ left, top })
    }
    update()
    window.addEventListener('resize', update)
    document.addEventListener('scroll', update, true)
    return () => {
      window.removeEventListener('resize', update)
      document.removeEventListener('scroll', update, true)
    }
  }, [open, view, withTime])

  useEffect(() => {
    if (!open) return
    const onPointerDown = (event: PointerEvent) => {
      if (!rootRef.current?.contains(event.target as Node)) setOpen(false)
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return
      // 面板在弹层（CaseModal）里：阻止冒泡到 window，免得按 Esc 把整个弹层一起关掉
      event.stopPropagation()
      closeAndFocus()
    }
    document.addEventListener('pointerdown', onPointerDown)
    document.addEventListener('keydown', onKeyDown)
    return () => {
      document.removeEventListener('pointerdown', onPointerDown)
      document.removeEventListener('keydown', onKeyDown)
    }
  }, [open, closeAndFocus])

  const shiftMonth = useCallback((delta: number) => {
    setCursor((prev) => {
      const next = new Date(prev.year, prev.month + delta, 1)
      return { ...prev, year: next.getFullYear(), month: next.getMonth() }
    })
  }, [])

  const commitDate = useCallback(
    (date: Date) => {
      const iso = toValue(date)
      onChange(withTime && time ? `${iso} ${time}` : iso)
      // 纯日期：选完即关；带时间：保持面板打开，好让用户接着调时间（点「确定」或点外部收起）
      if (!withTime) closeAndFocus()
    },
    [withTime, time, onChange, closeAndFocus],
  )

  const changeTime = useCallback(
    (next: string) => {
      setTime(next)
      const current = parseValue(value)
      if (current?.full) {
        const iso = toValue(new Date(current.year, current.month, current.day))
        onChange(next ? `${iso} ${next}` : iso)
      }
    },
    [value, onChange],
  )

  const navPrev = view === 'years' ? '前 12 年' : view === 'months' ? '上一年' : '上一月'
  const navNext = view === 'years' ? '后 12 年' : view === 'months' ? '下一年' : '下一月'

  return (
    <div ref={rootRef} className={`relative ${className}`}>
      <input
        id={id}
        ref={inputRef}
        type="text"
        value={value}
        onChange={(event) => onChange(event.target.value)}
        placeholder={placeholder}
        aria-label={ariaLabel}
        title={title}
        autoComplete="off"
        disabled={disabled}
        className={`${input} w-full pr-9`}
      />
      <button
        type="button"
        aria-label="选择日期"
        title="选择日期"
        aria-haspopup="dialog"
        aria-expanded={open}
        disabled={disabled}
        onClick={togglePanel}
        className="absolute right-1 top-1/2 grid h-7 w-7 -translate-y-1/2 place-items-center rounded-[var(--radius-control)] text-[var(--legal-text-3)] transition-colors hover:bg-[var(--legal-btn-hover)] hover:text-[var(--legal-text)] disabled:cursor-not-allowed disabled:opacity-40"
      >
        <CalendarDays size={15} aria-hidden="true" />
      </button>

      {open && (
        <div
          ref={panelRef}
          role="dialog"
          aria-label="选择日期"
          className="fixed z-[70] w-[280px] rounded-[var(--radius-card)] bg-[var(--legal-surface)] p-3 shadow-[0_16px_36px_-12px_rgba(15,23,42,0.32)]"
          style={{ left: pos.left, top: pos.top }}
        >
          <div className="mb-2.5 flex items-center justify-between gap-1">
            <button
              type="button"
              aria-label={navPrev}
              onClick={() => {
                if (view === 'years') setCursor((prev) => ({ ...prev, yearPage: prev.yearPage - 12 }))
                else if (view === 'months') setCursor((prev) => ({ ...prev, year: prev.year - 1 }))
                else shiftMonth(-1)
              }}
              className="grid h-7 w-7 place-items-center rounded-[var(--radius-control)] text-[var(--legal-text-2)] transition-colors hover:bg-[var(--legal-surface-2)] hover:text-[var(--legal-text)]"
            >
              <ChevronLeft size={15} aria-hidden="true" />
            </button>
            <button
              type="button"
              title={view === 'days' ? '点击选择年份' : '返回日期'}
              onClick={() => {
                if (view === 'days') setCursor((prev) => ({ ...prev, yearPage: prev.year - 5 }))
                setView(view === 'days' ? 'years' : 'days')
              }}
              className="h-7 flex-1 rounded-[var(--radius-control)] text-[length:var(--fs-sm)] font-semibold text-[var(--legal-text)] transition-colors hover:bg-[var(--legal-surface-2)]"
            >
              {view === 'days' && `${cursor.year} 年 ${cursor.month + 1} 月`}
              {view === 'months' && `${cursor.year} 年 · 选择月份`}
              {view === 'years' && `${cursor.yearPage} – ${cursor.yearPage + 11}`}
            </button>
            <button
              type="button"
              aria-label={navNext}
              onClick={() => {
                if (view === 'years') setCursor((prev) => ({ ...prev, yearPage: prev.yearPage + 12 }))
                else if (view === 'months') setCursor((prev) => ({ ...prev, year: prev.year + 1 }))
                else shiftMonth(1)
              }}
              className="grid h-7 w-7 place-items-center rounded-[var(--radius-control)] text-[var(--legal-text-2)] transition-colors hover:bg-[var(--legal-surface-2)] hover:text-[var(--legal-text)]"
            >
              <ChevronRight size={15} aria-hidden="true" />
            </button>
          </div>

          {view === 'days' && (
            <>
              <div className="mb-1.5 grid grid-cols-7 gap-0.5">
                {WEEKDAYS.map((weekday) => (
                  <span
                    key={weekday}
                    className="grid h-[22px] place-items-center text-[length:var(--fs-xs)] text-[var(--legal-text-3)]"
                  >
                    {weekday}
                  </span>
                ))}
              </div>
              <div className="grid grid-cols-7 gap-0.5">
                {cells.map((date) => {
                  const iso = toValue(date)
                  const isOut = date.getMonth() !== cursor.month
                  const isToday = iso === toValue(today)
                  const isSelected = iso === selectedIso
                  return (
                    <button
                      key={iso}
                      type="button"
                      aria-label={`${date.getFullYear()}年${date.getMonth() + 1}月${date.getDate()}日`}
                      onClick={() => commitDate(date)}
                      className={`${dayCell} ${
                        isSelected
                          ? 'bg-[var(--legal-accent)] text-white'
                          : isToday
                            ? 'font-semibold text-[var(--legal-accent-2)] hover:bg-[var(--legal-surface-2)]'
                            : isOut
                              ? 'text-[var(--legal-text-3)] hover:bg-[var(--legal-surface-2)]'
                              : 'text-[var(--legal-text)] hover:bg-[var(--legal-surface-2)]'
                      }`}
                    >
                      {date.getDate()}
                    </button>
                  )
                })}
              </div>
            </>
          )}

          {view === 'months' && (
            <div className="grid grid-cols-4 gap-1">
              {Array.from({ length: 12 }, (_, month) => (
                <button
                  key={month}
                  type="button"
                  onClick={() => {
                    setCursor((prev) => ({ ...prev, month }))
                    setView('days')
                  }}
                  className={`${dayCell} ${month === cursor.month ? 'font-semibold text-[var(--legal-accent-2)]' : 'text-[var(--legal-text)]'} hover:bg-[var(--legal-surface-2)]`}
                >
                  {month + 1} 月
                </button>
              ))}
            </div>
          )}

          {view === 'years' && (
            <div className="grid grid-cols-4 gap-1">
              {years.map((year) => (
                <button
                  key={year}
                  type="button"
                  onClick={() => {
                    setCursor((prev) => ({ ...prev, year, yearPage: year - 5 }))
                    setView('months')
                  }}
                  className={`${dayCell} ${
                    year === cursor.year
                      ? 'bg-[var(--legal-accent)] text-white'
                      : 'text-[var(--legal-text)] hover:bg-[var(--legal-surface-2)]'
                  }`}
                >
                  {year}
                </button>
              ))}
            </div>
          )}

          {withTime && (
            <div className="mt-2.5 flex items-center gap-2">
              <span className="text-[length:var(--fs-xs)] text-[var(--legal-text-2)]">时间（可选）</span>
              <input
                type="time"
                aria-label="时间"
                value={time}
                onChange={(event) => changeTime(event.target.value)}
                className={`${input} ml-auto w-[128px]`}
              />
            </div>
          )}

          <div className="mt-2 flex items-center gap-1">
            <button
              type="button"
              onClick={() => commitDate(new Date())}
              className="h-7 rounded-[var(--radius-control)] px-2 text-[length:var(--fs-xs)] text-[var(--legal-accent-2)] transition-colors hover:bg-[var(--legal-surface-2)]"
            >
              今天
            </button>
            <button
              type="button"
              onClick={() => {
                onChange('')
                setTime('')
                closeAndFocus()
              }}
              className="h-7 rounded-[var(--radius-control)] px-2 text-[length:var(--fs-xs)] text-[var(--legal-text-2)] transition-colors hover:bg-[var(--legal-surface-2)]"
            >
              清空
            </button>
            {withTime && (
              <button
                type="button"
                onClick={closeAndFocus}
                className="ml-auto h-7 rounded-[var(--radius-control)] bg-[var(--legal-surface-2)] px-2.5 text-[length:var(--fs-xs)] text-[var(--legal-text)] transition-colors hover:bg-[var(--legal-btn-hover)]"
              >
                确定
              </button>
            )}
          </div>
        </div>
      )}
    </div>
  )
}
