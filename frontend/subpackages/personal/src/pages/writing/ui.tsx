/**
 * 写作页共享 UI：
 *   - 全局 toast（模块级 store + 单 ToastHost）
 *   - lucide 图标集中导出（当前 lucide 版本用 `LoaderCircle` 作加载图标）
 *   - PaperThumb 模板缩略纸片
 *   - Seg / SegIcons 分段控件
 *   - EmptyState 空状态
 */

import { useEffect, useState } from 'react'
import type { ReactNode } from 'react'
import {
  ArrowLeft,
  Bold,
  Check,
  Code,
  Columns2,
  Copy,
  Eye,
  FilePlus,
  FileText,
  Image as ImageIcon,
  Italic,
  LayoutTemplate,
  Link,
  List,
  ListOrdered,
  LoaderCircle,
  Minus,
  MoreHorizontal,
  Pencil,
  Plus,
  Quote,
  RefreshCw,
  Search,
  Send,
  Sparkles,
  Trash2,
  TriangleAlert,
  Upload,
  X,
} from 'lucide-react'
import type { Density, WritingTemplate } from '../../types/writing'

/* ── 图标 ─────────────────────────────────────────────── */

export {
  ArrowLeft,
  Bold,
  Check,
  Code,
  Columns2,
  Copy,
  Eye,
  FilePlus,
  FileText,
  ImageIcon,
  Italic,
  LayoutTemplate,
  Link,
  List,
  ListOrdered,
  LoaderCircle,
  Minus,
  MoreHorizontal,
  Pencil,
  Plus,
  Quote,
  RefreshCw,
  Search,
  Send,
  Sparkles,
  Trash2,
  TriangleAlert,
  Upload,
  X,
}

/* ── Toast ────────────────────────────────────────────── */

const TOAST_DURATION_MS = 2600

let toastMessage: string | null = null
let toastTimer: ReturnType<typeof setTimeout> | null = null
const toastListeners = new Set<(message: string | null) => void>()

function emitToast(message: string | null): void {
  toastMessage = message
  for (const listener of toastListeners) listener(message)
}

/** 显示一条全局 toast（2600ms 后自动消失，新消息覆盖旧消息并重置计时）。 */
export function showToast(message: string): void {
  if (toastTimer !== null) {
    clearTimeout(toastTimer)
    toastTimer = null
  }
  emitToast(message)
  toastTimer = setTimeout(() => {
    toastTimer = null
    emitToast(null)
  }, TOAST_DURATION_MS)
}

/** 全局唯一的 toast 宿主，挂在 `PersonalWorkbenchApp` 的 `.personal-page` 内。 */
export function ToastHost() {
  const [message, setMessage] = useState<string | null>(toastMessage)

  useEffect(() => {
    toastListeners.add(setMessage)
    setMessage(toastMessage)
    return () => {
      toastListeners.delete(setMessage)
    }
  }, [])

  if (!message) return null
  return (
    <div className="toast">
      <Check />
      <span>{message}</span>
    </div>
  )
}

/* ── 模板缩略纸片 ─────────────────────────────────────── */

interface PaperThumbProps {
  tpl: WritingTemplate
  title: string
  small?: boolean
}

/** 模板缩略纸片。 */
export function PaperThumb({ tpl, title, small }: PaperThumbProps) {
  const T = tpl.tokens
  return (
    <span className={small ? 'paper-thumb paper-thumb--sm' : 'paper-thumb'} style={{ background: T.bg }}>
      <span className="paper-thumb__title" style={{ color: T.title, fontFamily: tpl.font.head }}>
        {title}
      </span>
      <span className="paper-thumb__line" style={{ width: '92%', background: T.line }} />
      <span className="paper-thumb__line" style={{ width: '78%', background: T.line }} />
      <span className="paper-thumb__line" style={{ width: '86%', background: T.line }} />
      <span className="paper-thumb__accent" style={{ background: T.accent }} />
    </span>
  )
}

/* ── 分段控件 ─────────────────────────────────────────── */

interface SegOption<T extends string> {
  value: T
  label: string
}

/** 密度分段：紧凑 / 标准 / 宽松。 */
export const DENSITY_OPTIONS: ReadonlyArray<SegOption<Density>> = [
  { value: 'compact', label: '紧凑' },
  { value: 'standard', label: '标准' },
  { value: 'relaxed', label: '宽松' },
]

interface SegProps<T extends string> {
  options: ReadonlyArray<SegOption<T>>
  value: T
  onChange: (value: T) => void
  ariaLabel?: string
  /** 只读态：整组按钮禁用（如 future / 高版本信封的密度切换）。 */
  disabled?: boolean
}

/** 文字分段控件（密度、模板分类等）。 */
export function Seg<T extends string>({
  options,
  value,
  onChange,
  ariaLabel,
  disabled,
}: SegProps<T>) {
  return (
    <div className="seg" aria-label={ariaLabel}>
      {options.map((option) => (
        <button
          type="button"
          key={option.value}
          className={option.value === value ? 'active' : undefined}
          disabled={disabled}
          onClick={() => onChange(option.value)}
        >
          {option.label}
        </button>
      ))}
    </div>
  )
}

export interface SegIconOption<T extends string> {
  value: T
  icon: ReactNode
  label: string
}

interface SegIconsProps<T extends string> {
  options: ReadonlyArray<SegIconOption<T>>
  value: T
  onChange: (value: T) => void
}

/** 图标分段控件（视图切换）。 */
export function SegIcons<T extends string>({ options, value, onChange }: SegIconsProps<T>) {
  return (
    <div className="seg seg-icons" title="视图">
      {options.map((option) => (
        <button
          type="button"
          key={option.value}
          className={option.value === value ? 'active' : undefined}
          title={option.label}
          aria-label={option.label}
          onClick={() => onChange(option.value)}
        >
          {option.icon}
        </button>
      ))}
    </div>
  )
}

/* ── 空状态 ───────────────────────────────────────────── */

interface EmptyStateProps {
  title: string
  hint: string
}

/** 看板搜索无结果等空状态（`.board-empty`）。 */
export function EmptyState({ title, hint }: EmptyStateProps) {
  return (
    <div className="board-empty">
      <span className="board-empty__ico">
        <Search />
      </span>
      <b>{title}</b>
      <span>{hint}</span>
    </div>
  )
}
