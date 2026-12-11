/**
 * 法律工具页日期输入。
 *
 * 为什么替换原生 `<input type="date">`：
 *   1. 原生控件只有右侧那枚小图标能弹日历，点文本区只会进入年/月/日分段编辑，
 *      用户以为「这个框不能点」——工具页 9 处日期输入都是这个体验；
 *   2. 日历面板与字段外观由浏览器决定，Chrome / Safari / 暗色主题各不相同，
 *      和法律域的 --legal-* 视觉语言对不上。
 *
 * 这里把整个字段做成一个按钮（视觉上仍是输入框），点任意位置都弹日历。
 * 值仍是 `YYYY-MM-DD` 字符串，与 `lib/tools/*` 的计算函数接口完全一致。
 * 面板支持「点标题选年 → 选月 → 选日」三级跳转，填十几年前的入职日期不用翻 200 次上月。
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { CalendarDays, ChevronLeft, ChevronRight } from 'lucide-react'

type View = 'days' | 'months' | 'years'

const WEEKDAYS = ['一', '二', '三', '四', '五', '六', '日'] as const

function pad(value: number): string {
  return value < 10 ? `0${value}` : String(value)
}

/** 用本地年月日拼串，不用 toISOString —— 那是 UTC，东八区早 8 点会差一天 */
function toValue(date: Date): string {
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`
}

function parseValue(value: string): Date | null {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value ?? '')
  if (!match) return null
  const year = Number(match[1])
  const month = Number(match[2]) - 1
  const day = Number(match[3])
  const date = new Date(year, month, day)
  // Date 会把「2 月 30 日」归一化成 3 月 2 日，这种脏值不能当有效日期
  if (date.getFullYear() !== year || date.getMonth() !== month || date.getDate() !== day) return null
  return date
}

/** 周一起点的 6×7 日期格：固定 42 格，切月时面板高度不跳 */
function monthCells(year: number, month: number): Date[] {
  const lead = (new Date(year, month, 1).getDay() + 6) % 7
  const first = new Date(year, month, 1 - lead)
  return Array.from({ length: 42 }, (_, index) =>
    new Date(first.getFullYear(), first.getMonth(), first.getDate() + index),
  )
}

interface DateInputProps {
  id?: string
  value: string
  onChange: (value: string) => void
  placeholder?: string
  ariaLabel?: string
}

interface Cursor {
  year: number
  month: number
  /** 年视图当前页的第一年 */
  yearPage: number
}

export function DateInput({ id, value, onChange, placeholder = '选择日期', ariaLabel }: DateInputProps) {
  const [open, setOpen] = useState(false)
  const [view, setView] = useState<View>('days')
  const [cursor, setCursor] = useState<Cursor>(() => {
    const parsed = parseValue(value)
    const base = parsed ?? new Date()
    return { year: base.getFullYear(), month: base.getMonth(), yearPage: base.getFullYear() - 5 }
  })
  const [flipUp, setFlipUp] = useState(false)

  const rootRef = useRef<HTMLDivElement | null>(null)
  const fieldRef = useRef<HTMLButtonElement | null>(null)

  const selected = useMemo(() => parseValue(value), [value])
  const today = useMemo(() => new Date(), [])
  const cells = useMemo(() => monthCells(cursor.year, cursor.month), [cursor.year, cursor.month])
  const years = useMemo(() => Array.from({ length: 12 }, (_, i) => cursor.yearPage + i), [cursor.yearPage])

  const openPanel = useCallback(() => {
    const parsed = parseValue(value)
    const base = parsed ?? new Date()
    setCursor({ year: base.getFullYear(), month: base.getMonth(), yearPage: base.getFullYear() - 5 })
    setView('days')
    const rect = fieldRef.current?.getBoundingClientRect()
    if (rect) {
      // 下方空间不够就向上弹；两边都不够时优先向下（页面本身可滚动）
      setFlipUp(window.innerHeight - rect.bottom < 352 && rect.top > 352)
    }
    setOpen(true)
  }, [value])

  useEffect(() => {
    if (!open) return
    const onPointerDown = (event: PointerEvent) => {
      if (!rootRef.current?.contains(event.target as Node)) setOpen(false)
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        setOpen(false)
        fieldRef.current?.focus()
      }
    }
    document.addEventListener('pointerdown', onPointerDown)
    document.addEventListener('keydown', onKeyDown)
    return () => {
      document.removeEventListener('pointerdown', onPointerDown)
      document.removeEventListener('keydown', onKeyDown)
    }
  }, [open])

  const commit = useCallback(
    (date: Date) => {
      onChange(toValue(date))
      setOpen(false)
      fieldRef.current?.focus()
    },
    [onChange],
  )

  const shiftMonth = useCallback((delta: number) => {
    setCursor((prev) => {
      const next = new Date(prev.year, prev.month + delta, 1)
      return { ...prev, year: next.getFullYear(), month: next.getMonth() }
    })
  }, [])

  const fieldLabel = selected
    ? `${selected.getFullYear()}年${selected.getMonth() + 1}月${selected.getDate()}日`
    : placeholder

  return (
    <div className="tl-date" ref={rootRef}>
      <button
        id={id}
        ref={fieldRef}
        type="button"
        className={`tl-date__field${open ? ' is-open' : ''}${selected ? '' : ' is-empty'}`}
        aria-label={ariaLabel}
        aria-haspopup="dialog"
        aria-expanded={open}
        onClick={openPanel}
      >
        <span className="tl-date__value">{fieldLabel}</span>
        <CalendarDays size={16} className="tl-date__icon" aria-hidden="true" />
      </button>

      {open && (
        <div className={`tl-date__pop${flipUp ? ' is-up' : ''}`} role="dialog" aria-label="选择日期">
          <div className="tl-date__head">
            <button
              type="button"
              className="tl-date__nav"
              aria-label={view === 'years' ? '前 12 年' : view === 'months' ? '上一年' : '上一月'}
              onClick={() => {
                if (view === 'years') setCursor((prev) => ({ ...prev, yearPage: prev.yearPage - 12 }))
                else if (view === 'months') setCursor((prev) => ({ ...prev, year: prev.year - 1 }))
                else shiftMonth(-1)
              }}
            >
              <ChevronLeft size={15} />
            </button>
            <button
              type="button"
              className="tl-date__title"
              title={view === 'days' ? '点击选择年份' : '返回日期'}
              onClick={() => {
                if (view === 'days') setCursor((prev) => ({ ...prev, yearPage: prev.year - 5 }))
                setView(view === 'days' ? 'years' : 'days')
              }}
            >
              {view === 'days' && `${cursor.year} 年 ${cursor.month + 1} 月`}
              {view === 'months' && `${cursor.year} 年 · 选择月份`}
              {view === 'years' && `${cursor.yearPage} – ${cursor.yearPage + 11}`}
            </button>
            <button
              type="button"
              className="tl-date__nav"
              aria-label={view === 'years' ? '后 12 年' : view === 'months' ? '下一年' : '下一月'}
              onClick={() => {
                if (view === 'years') setCursor((prev) => ({ ...prev, yearPage: prev.yearPage + 12 }))
                else if (view === 'months') setCursor((prev) => ({ ...prev, year: prev.year + 1 }))
                else shiftMonth(1)
              }}
            >
              <ChevronRight size={15} />
            </button>
          </div>

          {view === 'days' && (
            <>
              <div className="tl-date__week">
                {WEEKDAYS.map((weekday) => (
                  <span key={weekday}>{weekday}</span>
                ))}
              </div>
              <div className="tl-date__grid">
                {cells.map((date) => {
                  const iso = toValue(date)
                  const isOut = date.getMonth() !== cursor.month
                  const isToday = iso === toValue(today)
                  const isSelected = selected !== null && iso === toValue(selected)
                  return (
                    <button
                      key={iso}
                      type="button"
                      className={`tl-date__day${isOut ? ' is-out' : ''}${isToday ? ' is-today' : ''}${isSelected ? ' is-selected' : ''}`}
                      aria-label={`${date.getFullYear()}年${date.getMonth() + 1}月${date.getDate()}日`}
                      onClick={() => commit(date)}
                    >
                      {date.getDate()}
                    </button>
                  )
                })}
              </div>
            </>
          )}

          {view === 'months' && (
            <div className="tl-date__grid tl-date__grid--month">
              {Array.from({ length: 12 }, (_, month) => (
                <button
                  key={month}
                  type="button"
                  className="tl-date__day"
                  onClick={() => {
                    setCursor((prev) => ({ ...prev, month }))
                    setView('days')
                  }}
                >
                  {month + 1} 月
                </button>
              ))}
            </div>
          )}

          {view === 'years' && (
            <div className="tl-date__grid tl-date__grid--year">
              {years.map((year) => (
                <button
                  key={year}
                  type="button"
                  className={`tl-date__day${year === cursor.year ? ' is-selected' : ''}`}
                  onClick={() => {
                    setCursor((prev) => ({ ...prev, year, yearPage: year - 5 }))
                    setView('months')
                  }}
                >
                  {year}
                </button>
              ))}
            </div>
          )}

          <div className="tl-date__foot">
            <button type="button" className="tl-date__action" onClick={() => commit(new Date())}>
              今天
            </button>
            <button
              type="button"
              className="tl-date__action"
              onClick={() => {
                onChange('')
                setOpen(false)
                fieldRef.current?.focus()
              }}
            >
              清空
            </button>
          </div>
        </div>
      )}
    </div>
  )
}
