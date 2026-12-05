import { useCallback, useEffect, useRef, type KeyboardEvent } from 'react'
import type { SlotMeta } from '../data/templates'

interface SlotFieldProps {
  slot: SlotMeta
  value: string
  onChange: (value: string) => void
  /** 回车不换行也不发送：跳到下一个槽（最后一个槽时交给上层处理） */
  onEnter: () => void
  /** 缺项定位：>0 时闪一下高亮，每次自增都能重新触发动画 */
  flashSignal: number
}

/**
 * 一个填空位。
 *
 * 值与显示分离：
 *   - 值只存在父组件 state（受控），DOM 不持有任何业务状态；
 *   - 尺寸由同文本的「影子层」撑开（`visibility:hidden` 的 span），
 *     输入框绝对/网格叠在影子上，于是宽度随内容自增、删空回落到提示语宽度，
 *     与原型 contenteditable 的观感一致，但不需要一行测量代码。
 *
 * 提示语用原生 `placeholder`：它天生不参与 `value`，
 * 从根上杜绝「占位词被当正文发出去」（参照站那个缺陷）。
 */
export function SlotField({ slot, value, onChange, onEnter, flashSignal }: SlotFieldProps) {
  const controlRef = useRef<HTMLInputElement | HTMLTextAreaElement | null>(null)

  // 稳定的 ref 回调：内联箭头函数每次渲染都是新引用，React 会先解绑再重绑，
  // 于是 controlRef 在两次回调之间短暂为 null（闪一下窗口便宜，但没必要）。
  const setControlRef = useCallback((el: HTMLInputElement | HTMLTextAreaElement | null) => {
    controlRef.current = el
  }, [])

  useEffect(() => {
    if (flashSignal <= 0) return
    const el = controlRef.current
    if (!el) return
    el.classList.add('is-flash')
    const timer = window.setTimeout(() => el.classList.remove('is-flash'), 1200)
    return () => {
      window.clearTimeout(timer)
      el.classList.remove('is-flash')
    }
  }, [flashSignal])

  const shared = {
    'data-legal-slot': slot.id,
    value,
    placeholder: slot.label,
    maxLength: slot.maxLength,
    'aria-label': slot.label,
    onKeyDown: (event: KeyboardEvent<HTMLInputElement | HTMLTextAreaElement>) => {
      // 裸回车：不换行、不发送 —— 与参照站一致；跳下一个槽，让键盘可以一路填完
      if (event.key === 'Enter' && !event.shiftKey) {
        event.preventDefault()
        onEnter()
      }
    },
  }

  return (
    <span className={`legal-slot${slot.long ? ' legal-slot--long' : ''}`}>
      <span className="legal-slot__ghost" aria-hidden="true">
        {value || slot.label}
      </span>
      {slot.long ? (
        <textarea
          {...shared}
          ref={setControlRef}
          className="legal-slot__control legal-slot__control--long"
          rows={1}
          spellCheck={false}
          onChange={(event) => onChange(event.target.value)}
        />
      ) : (
        <input
          {...shared}
          ref={setControlRef}
          className="legal-slot__control"
          type="text"
          spellCheck={false}
          onChange={(event) => onChange(event.target.value)}
        />
      )}
    </span>
  )
}
