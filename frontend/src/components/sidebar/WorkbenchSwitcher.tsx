import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  useSyncExternalStore,
  type CSSProperties,
  type KeyboardEvent as ReactKeyboardEvent,
} from 'react'
import { createPortal } from 'react-dom'
import { Check, ChevronDown } from 'lucide-react'
import {
  getDomainEntry,
  getDomainTone,
  getDomainNavItems,
  getDomainOrder,
  getRegistryVersion,
  subscribeRegistryVersion,
  type DomainNavItem,
} from '../../domains/registry'
import { useUiStore } from '../../stores/ui'
import iconWorkbench from '../../images/other_icon/workbench.png'
import iconClose from '../../images/other_icon/close.png'

/**
 * 侧栏顶部的工作台切换器。
 * 切换的只是「业务域」上下文，不增删侧栏菜单；选择结果只缓存到本机（localStorage）。
 * 头像用域标签首字 + 域注册表下发的域色，本组件不认识任何具体业务域。
 */

/** 下拉里的一条：域 key / 域名 / 菜单概览 */
interface WorkbenchOption {
  key: string
  label: string
  initial: string
  desc: string
}

/**
 * 头像材质（方案 4-5）：正圆 + 域色实面 + 白首字，未选中也始终「在场」。
 * 选中态不改底色，只加一圈与行底色分离的同色细环，避免头像被选中行底吞掉。
 */
function badgeStyle(tone: string, selected: boolean): CSSProperties {
  const ring = selected ? `, 0 0 0 2px var(--c-select-bg), 0 0 0 3px ${tone}` : ''
  return {
    background: tone,
    borderColor: tone,
    color: '#FFFFFF',
    boxShadow: `inset 0 1px 0 rgba(255, 255, 255, 0.20)${ring}`,
  }
}

/** 单色 png 用 mask 渲染，颜色跟随 currentColor（明暗主题通用） */
function maskStyle(url: string): CSSProperties {
  return {
    WebkitMaskImage: `url("${url}")`,
    maskImage: `url("${url}")`,
    WebkitMaskRepeat: 'no-repeat',
    maskRepeat: 'no-repeat',
    WebkitMaskPosition: 'center',
    maskPosition: 'center',
    WebkitMaskSize: 'contain',
    maskSize: 'contain',
  }
}

/**
 * 菜单概览：超过两项时收成「前两项 + 等 N 项」，避免菜单多的域被 truncate 成
 * 「常用工具 ·…」这种半截省略号。
 */
function describeDomain(items: DomainNavItem[]): string {
  const labels = items.map((i) => i.label)
  if (labels.length === 0) return ''
  if (labels.length <= 2) return labels.join(' · ')
  return `${labels.slice(0, 2).join(' · ')} 等 ${labels.length} 项`
}

export function WorkbenchSwitcher() {
  // 域是异步注册的（启动后拉 /api/domains/manifests），必须订阅版本号
  useSyncExternalStore(subscribeRegistryVersion, getRegistryVersion)
  const activeDomain = useUiStore((s) => s.activeDomain)
  const setActiveDomain = useUiStore((s) => s.setActiveDomain)

  const [open, setOpen] = useState(false)
  /** 弹层用 fixed 挂在 body 上（侧栏 overflow:hidden 会裁掉），位置由胶囊实时测量 */
  const [pos, setPos] = useState<{ left: number; top: number } | null>(null)
  const pillRef = useRef<HTMLDivElement>(null)
  const popupRef = useRef<HTMLDivElement>(null)

  const syncPosition = useCallback(() => {
    const el = pillRef.current
    if (!el) return
    const rect = el.getBoundingClientRect()
    // 侧栏收起时胶囊宽度归零，顺带收起弹层，避免浮在空白处
    if (rect.width < 1) {
      setOpen(false)
      return
    }
    const left = Math.round(rect.left)
    const top = Math.round(rect.bottom + 6)
    setPos((prev) => (prev && prev.left === left && prev.top === top ? prev : { left, top }))
  }, [])

  useLayoutEffect(() => {
    if (!open) return
    syncPosition()
    window.addEventListener('resize', syncPosition)
    window.addEventListener('scroll', syncPosition, true)
    const ro = new ResizeObserver(syncPosition)
    if (pillRef.current) ro.observe(pillRef.current)
    return () => {
      window.removeEventListener('resize', syncPosition)
      window.removeEventListener('scroll', syncPosition, true)
      ro.disconnect()
    }
  }, [open, syncPosition])

  useEffect(() => {
    if (!open) return
    function onDoc(event: MouseEvent) {
      const target = event.target
      if (!(target instanceof Node)) return
      // 弹层在 portal 里，不在胶囊的 DOM 子树内，两处都要判断
      if (pillRef.current?.contains(target)) return
      if (popupRef.current?.contains(target)) return
      setOpen(false)
    }
    function onKey(event: KeyboardEvent) {
      if (event.key === 'Escape') setOpen(false)
    }
    document.addEventListener('mousedown', onDoc)
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('mousedown', onDoc)
      document.removeEventListener('keydown', onKey)
    }
  }, [open])

  /** listbox 的 ↑↓ / Home / End 焦点漫游；按钮本身仍可用 Enter / Space 选中 */
  function onListKeyDown(event: ReactKeyboardEvent<HTMLDivElement>) {
    const key = event.key
    if (key !== 'ArrowDown' && key !== 'ArrowUp' && key !== 'Home' && key !== 'End') return
    const rows = Array.from(popupRef.current?.querySelectorAll<HTMLButtonElement>('[role="option"]') ?? [])
    if (rows.length === 0) return
    const idx = rows.indexOf(document.activeElement as HTMLButtonElement)
    // 焦点尚未进入列表时：↓ 落在第一项，↑ 落在最后一项
    const base = idx < 0 ? (key === 'ArrowDown' ? -1 : 0) : idx
    event.preventDefault()
    const next =
      key === 'Home' ? 0
      : key === 'End' ? rows.length - 1
      : key === 'ArrowDown' ? (base + 1) % rows.length
      : (base - 1 + rows.length) % rows.length
    rows[next]?.focus()
  }

  // 顺序与侧栏一致（取构建期生成表键序），只保留后端已启用且前端已编译的域
  const options: WorkbenchOption[] = []
  for (const key of getDomainOrder()) {
    const entry = getDomainEntry(key)
    if (!entry) continue
    const items = getDomainNavItems(key)
    options.push({
      key,
      label: entry.manifest.label,
      // Array.from 按码点取字符，域名以非 BMP 字符开头也不会截成半个代理对
      initial: Array.from(entry.manifest.label.trim())[0] ?? '',
      desc: describeDomain(items),
    })
  }

  // 缓存里的域被裁剪/禁用后不再有效，视为未选择（不清缓存，域恢复后仍可还原）
  const current = options.find((o) => o.key === activeDomain) ?? null

  if (options.length === 0) return null

  return (
    <>
      <div
        ref={pillRef}
        className={`inline-flex items-center h-8 rounded-full border transition-colors duration-150 ${
          open
            ? 'bg-[color-mix(in_srgb,var(--c-text)_9%,var(--c-surface-2))] border-[var(--c-border-strong)]'
            : 'bg-[color-mix(in_srgb,var(--c-text)_6%,var(--c-surface-2))] border-[var(--c-border)] hover:bg-[color-mix(in_srgb,var(--c-text)_9%,var(--c-surface-2))] hover:border-[var(--c-border-strong)]'
        }`}
      >
        <button
          type="button"
          onClick={() => setOpen((v) => !v)}
          aria-haspopup="listbox"
          aria-expanded={open}
          title="切换工作台"
          className="inline-flex items-center gap-1 h-full pl-[8px] pr-[6px] rounded-full cursor-pointer"
        >
          {/* 未选择时显示工作台图标；选中后只显示名称，不带图标 */}
          {!current && (
            <span className="w-[18px] h-[18px] rounded-full grid place-items-center shrink-0 bg-[var(--c-surface)] text-[var(--c-text-secondary)]">
              <span className="w-3.5 h-3.5 bg-current" style={maskStyle(iconWorkbench)} aria-hidden="true" />
            </span>
          )}
          <span
            className={`max-w-[5em] truncate text-[length:var(--fs-sm)] font-medium ${
              current ? 'text-[var(--c-text)]' : 'text-[var(--c-text-secondary)]'
            }`}
          >
            {current ? current.label : '工作台'}
          </span>
          {/* 选中后由圆点接管右侧，箭头让位 */}
          {!current && (
            <ChevronDown
              size={12}
              aria-hidden="true"
              className={`shrink-0 text-[var(--c-text-tertiary)] transition-transform duration-150 ${open ? 'rotate-180' : ''}`}
            />
          )}
        </button>

        {current && (
          <>
            <span aria-hidden="true" className="w-px h-3.5 mx-[2px] shrink-0 bg-[var(--c-border)]" />
            <button
              type="button"
              onClick={() => setActiveDomain(null)}
              title="取消选择"
              aria-label="取消选择"
              className="w-[18px] h-[18px] mr-[2px] shrink-0 rounded-full grid place-items-center text-[var(--c-text-secondary)] hover:text-[var(--c-text)] hover:bg-[color-mix(in_srgb,var(--c-text)_10%,transparent)] transition-colors cursor-pointer"
            >
              <span
                className="h-[14px] w-[14px] bg-current"
                style={maskStyle(iconClose)}
                aria-hidden="true"
              />
            </button>
          </>
        )}
      </div>

      {open &&
        pos &&
        createPortal(
          <div
            ref={popupRef}
            role="listbox"
            aria-label="切换工作台"
            onKeyDown={onListKeyDown}
            style={{ left: pos.left, top: pos.top }}
            className="overlay-panel animate-in fixed z-[60] w-[292px] rounded-[var(--radius-card)] p-1.5"
          >
            <div className="flex items-center justify-between px-2.5 pt-1.5 pb-2">
              <span className="text-[length:var(--fs-xs)] font-medium tracking-[0.06em] text-[var(--c-text-tertiary)]">
                切换工作台
              </span>
              <span className="text-[length:var(--fs-xs)] tabular-nums text-[var(--c-text-tertiary)] opacity-70">
                {options.length} 个
              </span>
            </div>
            <div aria-hidden="true" className="mx-1 mb-1 h-px bg-[var(--c-divider)]" />

            {options.map((option) => {
              const selected = option.key === activeDomain
              const tone = getDomainTone(option.key)
              return (
                <button
                  key={option.key}
                  type="button"
                  role="option"
                  aria-selected={selected}
                  onClick={() => {
                    setActiveDomain(option.key)
                    setOpen(false)
                  }}
                  className={`w-full flex items-center gap-3 rounded-[var(--radius-md)] px-2.5 py-2.5 text-left transition-colors duration-150 cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--c-ring)] ${
                    selected ? 'bg-[var(--c-select-bg)]' : 'hover:bg-[var(--c-hover-bg)]'
                  }`}
                >
                  <span
                    className="w-[34px] h-[34px] rounded-full border grid place-items-center shrink-0 text-[15px] font-semibold leading-none"
                    style={badgeStyle(tone, selected)}
                    aria-hidden="true"
                  >
                    {option.initial}
                  </span>

                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-[length:var(--fs-md)] font-semibold tracking-[-0.01em] leading-tight text-[var(--c-text)]">
                      {option.label}
                    </span>
                    {option.desc && (
                      <span className="block truncate mt-[3px] text-[length:var(--fs-xs)] leading-tight text-[var(--c-text-tertiary)]">
                        {option.desc}
                      </span>
                    )}
                  </span>

                  {selected ? (
                    <span
                      className="w-[18px] h-[18px] rounded-full grid place-items-center shrink-0 text-white"
                      style={{ background: tone }}
                      aria-hidden="true"
                    >
                      <Check size={11} strokeWidth={2.8} />
                    </span>
                  ) : (
                    <span className="w-[18px] h-[18px] shrink-0" aria-hidden="true" />
                  )}
                </button>
              )
            })}
          </div>,
          document.body,
        )}
    </>
  )
}
