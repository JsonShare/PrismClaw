import { useEffect, useRef } from 'react'
import { AlertTriangle } from 'lucide-react'

interface Props {
  open: boolean
  title: string
  message: string
  confirmLabel?: string
  cancelLabel?: string
  destructive?: boolean
  /** 非空时在内容区下方显示错误文案（如删除失败），弹层保持打开 */
  error?: string | null
  /** 为 true 时确认按钮禁用（如删除进行中防重复提交） */
  confirmDisabled?: boolean
  /** 为 true 时取消按钮禁用（如删除在途，请求无法中止，取消不可点） */
  cancelDisabled?: boolean
  onConfirm: () => void
  onCancel: () => void
}

export default function ConfirmModal({
  open,
  title,
  message,
  confirmLabel = '确认',
  cancelLabel = '取消',
  destructive = false,
  error = null,
  confirmDisabled = false,
  cancelDisabled = false,
  onConfirm,
  onCancel,
}: Props) {
  const dialogRef = useRef<HTMLDivElement>(null)
  const cancelRef = useRef<HTMLButtonElement>(null)
  const confirmRef = useRef<HTMLButtonElement>(null)

  // 仅劫持 Escape 关闭；Enter 不再劫持——交给原生按钮语义（Enter 激活当前聚焦按钮），
  // 避免 Tab 到「取消」按 Enter 反而触发确认的误触（对不可逆删除尤其危险）。
  // Tab/Shift+Tab 简易焦点陷阱：在弹层内可聚焦元素间循环，不落到弹层外的
  // 底层菜单按钮上（否则 Tab 跑出去按 Enter 会触发底层动作）。
  useEffect(() => {
    if (!open) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault()
        onCancel()
        return
      }
      if (e.key !== 'Tab') return
      const container = dialogRef.current
      if (!container) return
      const focusables = Array.from(
        container.querySelectorAll<HTMLElement>(
          'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
        ),
      )
      if (focusables.length === 0) {
        // 无可聚焦元素（如删除在途两按钮均禁用）：焦点钉在弹层容器上
        e.preventDefault()
        container.focus()
        return
      }
      const first = focusables[0]
      const last = focusables[focusables.length - 1]
      const active = document.activeElement
      if (e.shiftKey) {
        if (active === first || !container.contains(active)) {
          e.preventDefault()
          last.focus()
        }
      } else if (active === last || !container.contains(active)) {
        e.preventDefault()
        first.focus()
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [open, onCancel])

  // 初始焦点：destructive 时给「取消」（Enter=取消，安全优先），否则给确认按钮（Enter=确认）。
  // 弹层是条件渲染，需在 open 变 true 后的 effect 里聚焦，ref 才已挂载。
  useEffect(() => {
    if (!open) return
    if (destructive) cancelRef.current?.focus()
    else confirmRef.current?.focus()
  }, [open, destructive])

  if (!open) return null

  const confirmClass = destructive ? 'btn-danger' : 'btn-primary'

  return (
    <div
      ref={dialogRef}
      tabIndex={-1}
      className="overlay-scrim fixed inset-0 z-50 flex items-center justify-center px-4 animate-in"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) onCancel()
      }}
    >
      <div className="overlay-panel w-full max-w-sm rounded-[var(--radius-card)] overflow-hidden">
        <div className="px-4 py-3 flex items-start gap-3">
          {destructive && (
            <AlertTriangle size={18} className="text-[var(--c-error)] shrink-0 mt-0.5" />
          )}
          <div className="flex-1 min-w-0">
            <div className="text-[length:var(--fs-md)] font-display font-semibold text-[var(--c-text)] mb-1">
              {title}
            </div>
            <p className="text-[length:var(--fs-md)] text-[var(--c-text-secondary)] break-words">{message}</p>
            {error && (
              <p className="mt-2 text-[length:var(--fs-sm)] text-[var(--c-error)] break-words">{error}</p>
            )}
          </div>
        </div>
        <div className="flex items-center justify-end gap-2 px-3 pb-3">
          <button
            ref={cancelRef}
            type="button"
            onClick={onCancel}
            disabled={cancelDisabled}
            className="btn btn-md btn-ghost"
          >
            {cancelLabel}
          </button>
          <button
            ref={confirmRef}
            type="button"
            onClick={onConfirm}
            disabled={confirmDisabled}
            className={`btn btn-md ${confirmClass}`}
          >
            {confirmLabel}
          </button>
        </div>
      </div>
    </div>
  )
}
