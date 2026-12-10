import type { ReactNode } from 'react'

/**
 * 医疗域通用分段选择（`med-seg` 样式，翻译页与病历页共用）。
 * 选中态走 `is-active`，label 只读 `label`，`title` 可选悬停提示。
 */
export function SegGroup<T extends string>(props: {
  value: T
  options: readonly { value: T; label: string; title?: string }[]
  onChange: (value: T) => void
  ariaLabel: string
  /** 行尾附加说明（如「不选则按附件内容判断」） */
  trailing?: ReactNode
}) {
  return (
    <div className="med-seg" role="group" aria-label={props.ariaLabel}>
      {props.options.map((option) => (
        <button
          key={option.value}
          type="button"
          className={props.value === option.value ? 'is-active' : ''}
          aria-pressed={props.value === option.value}
          title={option.title}
          onClick={() => props.onChange(option.value)}
        >
          {option.label}
        </button>
      ))}
      {props.trailing}
    </div>
  )
}
