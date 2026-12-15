import { forwardRef, useCallback, useEffect, useImperativeHandle, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { Check, LoaderCircle, Search } from 'lucide-react'
import { monogram } from './monogram'

export interface SkillCatalogItem {
  id: string
  name: string
  nameZh: string | null
  description: string
  pluginName: string
}

export interface SkillSelectorHandle {
  handleKeyDown: (e: React.KeyboardEvent) => boolean
}

export interface SkillSelectorProps {
  open: boolean
  onClose: () => void
  selected: string[]
  onChange: (skillId: string) => void
  /** 已按当前专家作用域过滤好的可见技能。 */
  skills: SkillCatalogItem[]
  loading: boolean
  /** 传入查询串即为 `/` 快捷模式：作为搜索框初始值，并在焦点回到编辑器时同步。 */
  query?: string
  /**
   * 浮层定位：置于滚动容器内（如定时任务弹窗）时开 true，面板 portal 到 body
   * 并用 fixed 定位，避免被 overflow-y-auto 裁切。默认 false 保持咨询框的绝对定位。
   */
  floating?: boolean
  /** floating 时的定位覆盖（由宿主按锚点按钮位置计算） */
  floatingStyle?: React.CSSProperties
}

/** 分组的唯一来源是「是否内置」：专家技能在前，内置技能在后。 */
const isBasePackage = (pluginName: string) => pluginName === 'base'
const groupOrder = (pluginName: string) => (isBasePackage(pluginName) ? 1 : 0)

const SkillSelector = forwardRef<SkillSelectorHandle, SkillSelectorProps>(function SkillSelector({
  open, onClose, selected, onChange, skills, loading, query, floating = false, floatingStyle,
}, ref) {
  const triggerMode = query !== undefined
  const [search, setSearch] = useState(query ?? '')
  const [activeIndex, setActiveIndex] = useState(0)
  const panelRef = useRef<HTMLDivElement>(null)
  const inputRef = useRef<HTMLInputElement>(null)
  const itemRefs = useRef<Array<HTMLButtonElement | null>>([])
  const effectiveQuery = search

  const filtered = useMemo(() => {
    const q = effectiveQuery.trim().toLowerCase()
    if (!q) return skills
    return skills.filter((skill) =>
      skill.name.toLowerCase().includes(q)
      || (skill.nameZh ?? '').toLowerCase().includes(q)
      || skill.description.toLowerCase().includes(q)
      || skill.pluginName.toLowerCase().includes(q),
    )
  }, [skills, effectiveQuery])

  const groups = useMemo(() => {
    const byPlugin = new Map<string, SkillCatalogItem[]>()
    for (const skill of filtered) {
      const items = byPlugin.get(skill.pluginName) ?? []
      items.push(skill)
      byPlugin.set(skill.pluginName, items)
    }
    return Array.from(byPlugin, ([pluginName, items]) => ({ pluginName, items }))
      .sort((a, b) => groupOrder(a.pluginName) - groupOrder(b.pluginName))
  }, [filtered])

  const items = useMemo(() => groups.flatMap((group) => group.items), [groups])
  const safeIndex = items.length === 0 ? 0 : Math.min(activeIndex, items.length - 1)

  useEffect(() => {
    if (!open) return
    setActiveIndex(0)
    if (!triggerMode) {
      setSearch('')
      requestAnimationFrame(() => inputRef.current?.focus())
    }
  }, [open, triggerMode])

  useEffect(() => {
    if (open && triggerMode) setSearch(query ?? '')
  }, [open, query, triggerMode])

  useEffect(() => setActiveIndex(0), [effectiveQuery])

  useEffect(() => {
    itemRefs.current[safeIndex]?.scrollIntoView({ block: 'nearest' })
  }, [safeIndex])

  const handleSelect = useCallback((skill: SkillCatalogItem) => {
    onChange(skill.id)
    // 单选即关闭：多选只能重新打开弹窗再选一次，避免误连点
    onClose()
  }, [onChange, onClose])

  const handleKeyDown = useCallback((e: React.KeyboardEvent): boolean => {
    switch (e.key) {
      case 'Escape':
        onClose()
        return true
      case 'ArrowDown':
        if (items.length > 0) setActiveIndex((i) => (Math.min(i, items.length - 1) + 1) % items.length)
        return true
      case 'ArrowUp':
        if (items.length > 0) setActiveIndex((i) => (Math.min(i, items.length - 1) - 1 + items.length) % items.length)
        return true
      case 'Enter':
      case 'Tab':
        if (items.length > 0) handleSelect(items[safeIndex])
        return true
      default:
        return false
    }
  }, [items, safeIndex, handleSelect, onClose])

  useImperativeHandle(ref, () => ({ handleKeyDown }), [handleKeyDown])

  if (!open) return null

  let itemIndex = 0
  const panel = (
    <div
      ref={panelRef}
      data-floating-panel={floating ? '' : undefined}
      className={`overlay-panel flex w-[360px] flex-col overflow-hidden rounded-[var(--radius-card)] ${
        floating
          ? 'fixed z-[60]'
          : triggerMode
            ? 'absolute left-0 bottom-full z-50 mb-2'
            : 'absolute left-[248px] bottom-full z-50 mb-2'
      }`}
      style={{
        maxWidth: 'calc(100vw - 24px)',
        maxHeight: 'min(26rem, calc(100vh - 6rem))',
        ...(floating ? floatingStyle : undefined),
      }}
    >
      <div className="shrink-0 px-3 pb-2 pt-3">
        <div className="relative">
          <Search
            size={16}
            strokeWidth={2}
            className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-[var(--c-text-secondary)]"
          />
          <input
            ref={inputRef}
            type="text"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            onKeyDown={(e) => {
              if (handleKeyDown(e)) e.preventDefault()
            }}
            placeholder="搜索技能"
            className="h-10 w-full rounded-[var(--radius-md)] bg-[var(--c-surface-2)] pl-9 pr-3
             text-[length:var(--fs-sm)] text-[var(--c-text)] outline-none
             placeholder:text-[var(--c-text-tertiary)] focus:bg-[var(--c-surface-3)] transition-colors"
          />
        </div>
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto px-2 pb-2">
        {loading && (
          <div className="flex items-center justify-center py-6 text-[var(--c-text-secondary)]">
            <LoaderCircle size={16} className="mr-2 animate-spin" />加载中…
          </div>
        )}
        {!loading && filtered.length === 0 && (
          <div className="py-6 text-center text-[length:var(--fs-sm)] text-[var(--c-text-secondary)]">
            {effectiveQuery ? '没有匹配的技能' : '暂无可用技能'}
          </div>
        )}
        {!loading && groups.map(({ pluginName, items: groupItems }) => (
          <div key={pluginName}>
            <div className="px-2.5 pb-1 pt-2 text-[length:var(--fs-xs)] font-medium text-[var(--c-text-secondary)]">
              {isBasePackage(pluginName) ? '内置技能' : '专家技能'}
            </div>
            {groupItems.map((skill) => {
              const index = itemIndex++
              const isSelected = selected.includes(skill.id)
              const isActive = index === safeIndex
              const label = skill.nameZh || skill.name
              return (
                <button
                  key={skill.id}
                  ref={(el) => { itemRefs.current[index] = el }}
                  type="button"
                  title={skill.description || label}
                  onMouseDown={(e) => e.preventDefault()}
                  onMouseEnter={() => setActiveIndex(index)}
                  onClick={() => handleSelect(skill)}
                  className={`flex w-full cursor-pointer items-start gap-3 rounded-[var(--radius-md)]
                   px-2.5 py-2.5 text-left transition-colors focus:outline-none ${
                    isSelected
                      ? 'bg-[var(--c-select-bg)]'
                      : isActive
                        ? 'bg-[var(--c-hover-bg)]'
                        : 'hover:bg-[var(--c-hover-bg)]'
                  }`}
                >
                  <span className="mt-0.5 grid h-8 w-8 shrink-0 place-items-center rounded-[9px]
                   bg-[var(--c-accent-soft)] text-[length:var(--fs-sm)] font-semibold text-[var(--c-accent)]">
                    {monogram(label)}
                  </span>
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-[length:var(--fs-md)] font-medium text-[var(--c-text)]">
                      {label}
                    </span>
                    {skill.description && (
                      <span className="mt-0.5 line-clamp-3 text-[length:var(--fs-xs)] text-[var(--c-text-secondary)]">
                        {skill.description}
                      </span>
                    )}
                  </span>
                  {isSelected && <Check size={16} strokeWidth={2.5} className="mt-1 shrink-0 text-[#12A150]" />}
                </button>
              )
            })}
          </div>
        ))}
      </div>
    </div>
  )

  return floating ? createPortal(panel, document.body) : panel
})

export default SkillSelector
