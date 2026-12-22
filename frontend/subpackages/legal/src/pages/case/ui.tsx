import { useEffect, useState, type ReactNode } from 'react'
import { X } from 'lucide-react'

/**
 * 案件看板共用 UI：按钮样式、弹层壳、轻量 toast。
 * 颜色一律 `--legal-*` 令牌（legal.css 真源，亮/暗随 .legal-page 派生）。
 *
 * 视觉规则（v3.11 减线）：**能不画线就不画线**——
 *   · 面板 = 透明无框分区（靠留白 + 标题分隔），`panel` 不带 border / 卡片底色；
 *   · 按钮 = 浅灰块（surface-2）无描边；行内次要动作走 `btnGhost`（hover 才出底）；
 *   · 标签 = 语义软底 chip（success/warn/violet/danger-soft），不描边；
 *   · 输入框 = 浅灰填充无描边，聚焦才出现 accent 细线。
 * 骨架（btnBase / inputBase / panel）**不含 border-color / background /
 * text-color**，变体各自给全——同优先级的 Tailwind 任意值类靠 CSS 顺序分胜负
 * 不可靠（实测 bg-[var(--legal-surface)] 曾盖掉追加的 accent 蓝，白字白底不可见）。
 */

export const btnBase =
  'inline-flex min-h-[36px] items-center justify-center gap-1.5 rounded-[var(--radius-control)] px-3.5 py-[7px] text-[length:var(--fs-sm)] disabled:cursor-not-allowed disabled:opacity-50'

export const btn = `${btnBase} bg-[var(--legal-surface-2)] text-[var(--legal-text)] hover:bg-[var(--legal-btn-hover)]`

/** 行内 / 低权重动作：无底色，hover 才出浅底（列表行内不再堆灰色按钮块）。 */
export const btnGhost = `${btnBase} bg-transparent text-[var(--legal-text-2)] hover:bg-[var(--legal-btn-hover)] hover:text-[var(--legal-text)]`

export const btnPrimary = `${btnBase} bg-[var(--legal-accent)] text-white hover:opacity-90`

export const btnDanger = `${btnBase} bg-[var(--legal-danger-bg)] text-[var(--legal-danger)] hover:brightness-95`

/*
 * 左沿规范（v3.18，四个 tab 通用，唯一基准 = 区域标题文字左沿）：
 *   ① 内容文字左沿一律落在标题基线上（不推文字）；靠「衬底外扩」表现行/块边界。
 *   ② 行（可悬停 / 可勾选 / 可选中的列表项）：`rowShell` + 布局与纵向留白（py-1.5 / py-2）
 *      = 底色外扩 8px（-mx-2）+ 内边距 8px（px-2），文字仍贴在基线上。
 *   ③ 块（AI 建议横幅、提示条、待确认卡片、材料树容器、表格）同一 token：
 *      容器 `-mx-2 p-2` / `-mx-2 px-2 py-3`；表格包裹层 `-mx-2` + 单元格 `px-2`。
 *   ④ 嵌套层级（材料树）每层固定 `pl-7`（28px）+ 导引线 `left-3`，层内行仍 `-mx-2 px-2`。
 *   ⑤ 表单控件（input 自身 px-2.5）与弹层（CaseModal p-[22px]）是独立容器，不套用本规范。
 */
export const rowShell =
  '-mx-2 rounded-[var(--radius-control)] px-2 transition-colors hover:bg-[var(--legal-surface-2)]'

const inputSkin = 'text-[var(--legal-text)] placeholder:text-[var(--legal-text-ph)]'

export const inputBase =
  'rounded-[var(--radius-control)] border border-transparent px-2.5 py-1.5 text-[length:var(--fs-sm)] outline-none focus:border-[var(--legal-accent-2)]'

export const input = `${inputBase} bg-[var(--legal-surface-2)] ${inputSkin}`

/** 错误态输入框（与 input 同骨架，仅边框色换 danger——不靠同优先级类覆盖）。 */
export const inputDanger = `${inputBase} border-[var(--legal-danger)] bg-[var(--legal-surface-2)] ${inputSkin}`

/** 面板 = 无框分区：只保留纵向排布，不画边框/卡片底（分区靠外层 gap + 标题）。 */
export const panelBase = 'flex flex-col'

export const panel = panelBase

/** 区域小标题：字号抬到 --fs-lg(17px) 与正文 13px 拉开层级——无框分区靠标题体量 + 留白分隔，不靠画线。 */
export const panelTitle =
  'mb-3.5 flex items-center gap-2 text-[length:var(--fs-lg)] font-semibold leading-[1.35] text-[var(--legal-text)]'

export const muted = 'text-[length:var(--fs-xs)] text-[var(--legal-text-3)]'

/** 软底 chip：语义色靠「浅底 + 同色字」表达，不描边（image#5 的「已提交」同款）。 */
export const chipBase =
  'inline-flex items-center gap-1 rounded-[var(--radius-control)] px-2 py-0.5 text-[length:var(--fs-xs)]'

export const chip = `${chipBase} bg-[var(--legal-surface-2)] text-[var(--legal-text-2)]`
export const chipSuccess = `${chipBase} bg-[var(--legal-success-soft)] text-[var(--legal-success)]`
export const chipWarn = `${chipBase} bg-[var(--legal-warn-bg)] text-[var(--legal-warn-text)]`
export const chipViolet = `${chipBase} bg-[var(--legal-violet-soft)] text-[var(--legal-violet)]`
export const chipDanger = `${chipBase} bg-[var(--legal-danger-bg)] text-[var(--legal-danger)]`

/**
 * 案件名规则：与核心 `_WORKSPACE_NAME_ALLOWED_RE`、后端 `CASE_NAME_RE` **同一正则**
 * （设计 C1：两侧必须单源同规则，否则改名 PATCH 会 400）。返回 null = 合法。
 */
const CASE_NAME_RE = /^[\u4e00-\u9fa5a-zA-Z0-9 \u3000_-]+$/

export function validateCaseName(raw: string): string | null {
  const name = raw.trim()
  if (!name) return '案件名不能为空'
  if (name.length > 64) return '超过 64 字符'
  if (!CASE_NAME_RE.test(name)) return '含非法字符（只允许中文/字母/数字/空格/_/-）'
  return null
}

/** 案件状态标签（看板卡片与工作区头部共用）。v9.3 起不消费 stageStatus（§5.2）。 */
export function CaseStatusTag({ status }: { status: 'active' | 'archived' }) {
  if (status === 'archived') return <span className={chip}>已归档</span>
  return <span className={chipSuccess}>办理中</span>
}

/* ── 弹层壳 ───────────────────────────────────────────── */

export function CaseModal({
  title,
  sub,
  onClose,
  children,
  maxWidth = 520,
  dismissable = true,
}: {
  title: string
  sub?: string
  onClose: () => void
  children: ReactNode
  maxWidth?: number
  /** false = 不可逃避（设计 §5.1）：禁用 Esc / 遮罩点击 / 关闭按钮，只留弹层内动作。 */
  dismissable?: boolean
}) {
  useEffect(() => {
    if (!dismissable) return
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onClose()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose, dismissable])

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4"
      onMouseDown={(event) => {
        if (dismissable && event.target === event.currentTarget) onClose()
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label={title}
        className="max-h-[86vh] w-full overflow-y-auto rounded-[var(--radius-card)] bg-[var(--legal-surface)] p-[22px] shadow-2xl"
        style={{ maxWidth }}
      >
        <div className="mb-3 flex items-start justify-between gap-4">
          <div>
            <h2 className="text-[length:var(--fs-md)] font-semibold text-[var(--legal-text)]">{title}</h2>
            {sub && <p className="mt-0.5 text-[length:var(--fs-xs)] text-[var(--legal-text-3)]">{sub}</p>}
          </div>
          {dismissable && (
            <button
              type="button"
              aria-label="关闭"
              onClick={onClose}
              className="rounded p-1 text-[var(--legal-text-3)] hover:bg-[var(--legal-btn-hover)]"
            >
              <X size={16} />
            </button>
          )}
        </div>
        {children}
      </div>
    </div>
  )
}

/* ── toast ────────────────────────────────────────────── */

interface ToastItem {
  id: number
  message: string
  kind: 'ok' | 'err'
}

let toastSeq = 0

/** 轻量 toast：返回 [渲染节点, push]；组件卸载后 push 变 no-op。 */
export function useToast(): [ReactNode, (message: string, kind?: 'ok' | 'err') => void] {
  const [items, setItems] = useState<ToastItem[]>([])

  const push = (message: string, kind: 'ok' | 'err' = 'ok') => {
    toastSeq += 1
    const id = toastSeq
    setItems((prev) => [...prev, { id, message, kind }])
    window.setTimeout(() => setItems((prev) => prev.filter((item) => item.id !== id)), 4000)
  }

  const node = (
    <div className="pointer-events-none fixed inset-0 z-[60] flex flex-col items-center justify-center gap-2">
      {items.map((item) => (
        <div
          key={item.id}
          role="status"
          className={`max-w-[320px] rounded-[var(--radius-control)] px-3.5 py-2.5 text-center text-[length:var(--fs-sm)] shadow-lg ${
            item.kind === 'err'
              ? 'bg-[var(--legal-danger-bg)] text-[var(--legal-danger)]'
              : 'bg-[var(--legal-surface)] text-[var(--legal-text)]'
          }`}
        >
          {item.message}
        </div>
      ))}
    </div>
  )
  return [node, push]
}

/* ── 格式化 ───────────────────────────────────────────── */

export function formatSize(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined) return '—'
  if (bytes < 1024) return `${bytes}B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)}KB`
  return `${(bytes / 1024 / 1024).toFixed(1)}MB`
}

export function formatMtime(ms: number | null | undefined): string {
  if (!ms) return '—'
  const date = new Date(ms)
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`
}

/**
 * 案件域日期显示统一格式（唯一真源）：`YYYY-MM-DD`（纯日期）/ `YYYY-MM-DD HH:mm`（含时间）。
 * 秒、毫秒与 ISO 的 `T` 一律不进 UI；`YYYY/MM/DD` 规整为 `YYYY-MM-DD`；不省年份（跨年/同年同一格式）。
 * 空值返回空串；无法识别的原样返回（占位「—」由调用方决定）。
 */
export function formatDateDisplay(raw: string | null | undefined): string {
  const value = (raw ?? '').trim()
  if (!value) return ''
  const match = /^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?:[ T](\d{1,2}):(\d{2}))?/.exec(value)
  if (!match) return value
  const pad = (part: string | number) => String(part).padStart(2, '0')
  const day = `${match[1]}-${pad(match[2])}-${pad(match[3])}`
  if (match[4] === undefined) return day
  return `${day} ${pad(match[4])}:${match[5]}`
}
