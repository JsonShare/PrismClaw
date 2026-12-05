import type { ComposerMode } from '../types'

interface ModeTabsProps {
  mode: ComposerMode
  onChange: (mode: ComposerMode) => void
}

const TABS: { key: ComposerMode; label: string }[] = [
  { key: 'traditional', label: '传统文书' },
  { key: 'element', label: '要素式文书' },
]

/** 起草模式切换。切换会清空当前填写内容（两种模式的字段不通用），由上层处理。
 *  样式走三页共用的 `.legal-seg`（定义在 legal.css），本页只加宽度 modifier。 */
export function ModeTabs({ mode, onChange }: ModeTabsProps) {
  return (
    <div className="legal-seg legal-seg--draft" role="tablist" aria-label="起草模式">
      {TABS.map((tab) => (
        <button
          key={tab.key}
          type="button"
          role="tab"
          aria-selected={mode === tab.key}
          className={`legal-seg__item${mode === tab.key ? ' is-active' : ''}`}
          onClick={() => {
            if (mode !== tab.key) onChange(tab.key)
          }}
        >
          {tab.label}
        </button>
      ))}
    </div>
  )
}
