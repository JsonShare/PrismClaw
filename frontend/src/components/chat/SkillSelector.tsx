import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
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

export interface SkillSelectorProps {
  open: boolean
  onClose: () => void
  selected: string[]
  onChange: (skillId: string) => void
  /** 已按当前专家作用域过滤好的可见技能。 */
  skills: SkillCatalogItem[]
  loading: boolean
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

export default function SkillSelector({
  open, onClose, selected, onChange, skills, loading, floating = false, floatingStyle,
}: SkillSelectorProps) {
  const [query, setQuery] = useState('')
  const panelRef = useRef<HTMLDivElement>(null)
  const inputRef = useRef<HTMLInputElement>(null)

  // 可见性由父级统一计算（visibleSkills）；这里只做关键词过滤与分组，
  // 不再重复一套「专家技能该不该显示」的判断。
  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase()
    if (!q) return skills
    return skills.filter((skill) =>
      skill.name.toLowerCase().includes(q)
      || (skill.nameZh ?? '').toLowerCase().includes(q)
      || skill.description.toLowerCase().includes(q)
      || skill.pluginName.toLowerCase().includes(q),
    )
  }, [skills, query])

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

  // 关闭时机由宿主统一负责（面板已 portal 到 body，宿主是唯一同时掌握主菜单与
  // 子面板开关状态的一方）。再挂一份「点面板外就关」的监听，点 ➕ 菜单里的另一项
  // 会先被本组件判成外部点击，与宿主的展开动作互相打断。
  useEffect(() => {
    if (!open) return
    setQuery('')
    requestAnimationFrame(() => inputRef.current?.focus())
  }, [open])

  const handleSelect = useCallback((skill: SkillCatalogItem) => {
    onChange(skill.id)
    // 单选即关闭：多选只能重新打开弹窗再选一次，避免误连点
    onClose()
  }, [onChange, onClose])

  if (!open) return null

  const panel = (
    <div
      ref={panelRef}
      data-floating-panel={floating ? '' : undefined}
      className={`overlay-panel flex w-[360px] flex-col overflow-hidden rounded-[var(--radius-card)] ${
        floating
          ? 'fixed z-[60]'
          : 'absolute left-[248px] bottom-full z-50 mb-2'
      }`}
      style={{ maxWidth: 'calc(100vw - 24px)', maxHeight: 'min(26rem, calc(100vh - 6rem))', ...(floating ? floatingStyle : undefined) }}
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
            value={query}
            onChange={(e) => setQuery(e.target.value)}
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
            {query ? '没有匹配的技能' : '暂无可用技能'}
          </div>
        )}
        {!loading && groups.map(({ pluginName, items }) => (
          <div key={pluginName}>
            <div className="px-2.5 pb-1 pt-2 text-[length:var(--fs-xs)] font-medium text-[var(--c-text-secondary)]">
              {isBasePackage(pluginName) ? '内置技能' : '专家技能'}
            </div>
            {items.map((skill) => {
              const isSelected = selected.includes(skill.id)
              const label = skill.nameZh || skill.name
              return (
                <button
                  key={skill.id}
                  type="button"
                  title={skill.description || label}
                  onClick={() => handleSelect(skill)}
                  className={`flex w-full cursor-pointer items-start gap-3 rounded-[var(--radius-md)]
                   px-2.5 py-2.5 text-left transition-colors focus:outline-none ${
                    isSelected ? 'bg-[var(--c-select-bg)]' : 'hover:bg-[var(--c-hover-bg)] focus:bg-[var(--c-hover-bg)]'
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
                      // 最多 3 行，超出省略；完整描述靠整行的 title 悬浮查看。
                      // 不要加 block：line-clamp 依赖 display:-webkit-box，两者抢同一属性。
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
}
