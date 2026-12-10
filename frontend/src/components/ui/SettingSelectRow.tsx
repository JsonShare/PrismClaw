import { useEffect, useRef, useState } from 'react'
import { Check, ChevronDown } from 'lucide-react'

/**
 * 设置页通用下拉行：左侧标题 + 说明，右侧单选下拉。
 *
 * 选中态用浅底 + 勾，浮层用主题令牌；点击外部或 Esc 关闭。
 * 不依赖编辑器专用的 tiptap dropdown，保持设置页零额外依赖。
 */
export type SelectOption<T extends string | number> = {
  value: T
  label: string
}

type SettingSelectRowProps<T extends string | number> = {
  label: string
  description?: string
  value: T
  options: ReadonlyArray<SelectOption<T>>
  onChange: (value: T) => void
}

export function SettingSelectRow<T extends string | number>({
  label,
  description,
  value,
  options,
  onChange,
}: SettingSelectRowProps<T>) {
  const [open, setOpen] = useState(false)
  const rootRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (!open) return
    const onPointerDown = (event: PointerEvent) => {
      if (rootRef.current && !rootRef.current.contains(event.target as Node)) {
        setOpen(false)
      }
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setOpen(false)
    }
    document.addEventListener('pointerdown', onPointerDown)
    document.addEventListener('keydown', onKeyDown)
    return () => {
      document.removeEventListener('pointerdown', onPointerDown)
      document.removeEventListener('keydown', onKeyDown)
    }
  }, [open])

  const current = options.find((option) => option.value === value)

  return (
    <div ref={rootRef} className="px-5 py-4 flex items-center justify-between gap-5">
      <div className="min-w-0">
        <div className="text-[length:var(--fs-md)] font-semibold text-[var(--c-text)]">{label}</div>
        {description && (
          <div className="mt-1 text-[length:var(--fs-sm)] text-[var(--c-text-secondary)]">
            {description}
          </div>
        )}
      </div>

      <div className="relative shrink-0 w-64">
        <button
          type="button"
          onClick={() => setOpen((prev) => !prev)}
          aria-haspopup="listbox"
          aria-expanded={open}
          aria-label={label}
          className="w-full h-10 rounded-[var(--radius-control)] border border-[var(--c-border)] bg-transparent px-3 flex items-center justify-between gap-2 text-[length:var(--fs-md)] text-[var(--c-text)] hover:border-[var(--c-border-strong)] transition-colors cursor-pointer"
        >
          <span className="truncate">{current?.label ?? String(value)}</span>
          <ChevronDown
            size={16}
            className={`shrink-0 text-[var(--c-text-secondary)] transition-transform ${open ? 'rotate-180' : ''}`}
          />
        </button>

        {open && (
          <div
            role="listbox"
            aria-label={label}
            className="absolute right-0 top-[calc(100%+6px)] z-30 w-full rounded-[var(--radius-md)] border border-[var(--c-border)] bg-[var(--c-surface)] p-1 shadow-[var(--shadow-md)]"
          >
            {options.map((option) => {
              const selected = option.value === value
              return (
                <button
                  key={String(option.value)}
                  type="button"
                  role="option"
                  aria-selected={selected}
                  onClick={() => {
                    onChange(option.value)
                    setOpen(false)
                  }}
                  className={`w-full h-9 rounded-[var(--radius-control)] px-3 flex items-center justify-between gap-2 text-[length:var(--fs-md)] text-left transition-colors cursor-pointer ${
                    selected
                      ? 'bg-[var(--c-hover-bg)] text-[var(--c-text)]'
                      : 'text-[var(--c-text)] hover:bg-[var(--c-hover-bg)]/60'
                  }`}
                >
                  <span>{option.label}</span>
                  {selected && <Check size={16} className="shrink-0 text-[var(--c-accent)]" />}
                </button>
              )
            })}
          </div>
        )}
      </div>
    </div>
  )
}
