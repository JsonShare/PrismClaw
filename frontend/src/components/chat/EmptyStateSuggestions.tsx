import { ArrowUpRight, ChevronLeft, ChevronRight, Sparkles } from 'lucide-react'
import { RefreshIcon } from '../icons/SystemIcons'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import defaultSuggestions from '../../data/defaultSuggestions.json'
import { DOMAIN_SUGGESTIONS_MAP } from '../../domains/_lazy_map.generated'
import type { DomainSuggestionGroup } from '../../domains/_lazy_map.generated'
import { useUiStore } from '../../stores/ui'

/**
 * 空会话示例区。
 *
 * 案例按当前工作台（业务域）加载；未选工作台、或该域没有案例时，回落默认池。
 * 分组默认选中「全部」（不筛选），此时各分组轮换展示一条案例。
 * 无论是否筛选分组，推荐区最多展示 3 条。
 *
 * 数据来源：
 * - 域案例：子包 `subpackages/<域>/recommended-queries.json`，由 domains-registry 编译期注入
 *   `DOMAIN_SUGGESTIONS_MAP`；被裁掉的域不进入产物，查不到即回落默认池。
 * - 默认池：`src/data/defaultSuggestions.json`。
 */

/** 推荐区固定最多展示的条数 */
const MAX_ROWS = 3

const DEFAULT_GROUPS = (defaultSuggestions as { groups: DomainSuggestionGroup[] }).groups

interface Props {
    /**
     * 点击推荐项。`expertId` 来自案例数据的可选字段：有值时调用方应把该专家
     * 写进草稿态，否则专家包技能在未选专家的会话里完全不可见（作用域为
     * `none` 时 `tool_owners` 为空，`skill_search` 检索不到任何专家技能）。
     */
    onPick: (prompt: string, expertId?: string) => void | Promise<void>
}

export default function EmptyStateSuggestions({onPick}: Props) {
    const activeDomain = useUiStore((s) => s.activeDomain)
    /** null = 不筛选分组 */
    const [groupTitle, setGroupTitle] = useState<string | null>(null)
    const [seed, setSeed] = useState(0)
    const railRef = useRef<HTMLDivElement>(null)
    const [canLeft, setCanLeft] = useState(false)
    const [canRight, setCanRight] = useState(false)

    // 有域案例用域案例；未选工作台 / 该域无案例 / 已被裁剪 → 默认池。
    // 注意用 ?.length 而非 ??：空数组也要回落到默认池，否则会渲染成空壳。
    const groups = useMemo(() => {
        const domainGroups = activeDomain ? DOMAIN_SUGGESTIONS_MAP[activeDomain] : undefined
        return (domainGroups?.length ? domainGroups : DEFAULT_GROUPS).filter((g) => g.items.length > 0)
    }, [activeDomain])

    const activeGroup = groupTitle
        ? groups.find((g) => g.title === groupTitle) ?? null
        : null

    useEffect(() => {
        setGroupTitle(null)
        setSeed(0)
    }, [activeDomain])

    /** 未筛选：按分组轮换各取一条；已筛选：轮换展示该组条目。两者统一最多 3 行 */
    const rows = useMemo(() => {
        if (!groups.length) return []
        if (activeGroup) {
            if (!activeGroup.items.length) return []
            const items = activeGroup.items
            const offset = seed % items.length
            return items
                .map((_, i) => ({
                    group: undefined as string | undefined,
                    item: items[(i + offset) % items.length],
                }))
                .slice(0, MAX_ROWS)
        }
        const total = groups.length
        const groupOffset = seed % total
        return groups
            .map((_, i) => {
                const g = groups[(i + groupOffset) % total]
                return {
                    group: g.title as string | undefined,
                    item: g.items[seed % g.items.length],
                }
            })
            .slice(0, MAX_ROWS)
    }, [groups, activeGroup, seed])

    const syncArrows = useCallback(() => {
        const el = railRef.current
        if (!el) return
        setCanLeft(el.scrollLeft > 2)
        setCanRight(el.scrollLeft + el.clientWidth < el.scrollWidth - 2)
    }, [])

    useEffect(() => {
        const el = railRef.current
        if (!el) return
        syncArrows()
        const ro = new ResizeObserver(syncArrows)
        ro.observe(el)
        return () => ro.disconnect()
    }, [syncArrows, groups])

    const scrollRail = (dir: -1 | 1) => {
        railRef.current?.scrollBy({left: dir * 220, behavior: 'smooth'})
    }

    // 没有案例时不渲染空壳（避免只剩「试一试」标题 + 空列表）
    if (!groups.length) return null

    return (
        <div className="mt-8 w-full">
            <div className="mb-3 flex items-center justify-center gap-4 text-[var(--c-text-secondary)]">
                <span
                    aria-hidden
                    className="h-px w-[120px] bg-gradient-to-r from-transparent to-[var(--c-border)]"
                />
                <div className="flex shrink-0 items-center gap-2">
                    <Sparkles size={16} className="text-[var(--c-accent)]"/>
                    <span className="text-[length:var(--fs-md)] font-medium">试一试</span>
                </div>
                <span
                    aria-hidden
                    className="h-px w-[120px] bg-gradient-to-l from-transparent to-[var(--c-border)]"
                />
            </div>

            <div className="relative mt-2">
                <div
                    ref={railRef}
                    onScroll={syncArrows}
                    className="flex items-center gap-[18px] overflow-x-auto pl-7
                     [scrollbar-width:none] [&::-webkit-scrollbar]:hidden"
                >
                    {/* 「全部」= 不筛选分组，各分组轮换展示一条案例，默认选中 */}
                    <button
                        type="button"
                        aria-pressed={activeGroup === null}
                        onClick={() => {
                            setGroupTitle(null)
                            setSeed(0)
                        }}
                        className={`relative inline-flex h-8 shrink-0 items-center justify-center whitespace-nowrap
                          text-[length:var(--fs-md)] transition-colors cursor-pointer
                          ${activeGroup === null
                            ? 'font-medium text-[var(--c-accent)]'
                            : 'text-[var(--c-text-secondary)] hover:text-[var(--c-text)]'
                          }`}
                    >
                        全部
                        {activeGroup === null && (
                            <span
                                aria-hidden
                                className="pointer-events-none absolute bottom-0 left-1 right-1 h-[2px] rounded-full bg-[var(--c-accent)]"
                            />
                        )}
                    </button>
                    {groups.map((g) => {
                        const active = activeGroup?.title === g.title
                        return (
                            <button
                                key={g.title}
                                type="button"
                                aria-pressed={active}
                                onClick={() => {
                                    setGroupTitle(active ? null : g.title)
                                    setSeed(0)
                                }}
                                className={`relative inline-flex h-8 shrink-0 items-center justify-center whitespace-nowrap
                                  text-[length:var(--fs-md)] transition-colors cursor-pointer
                                  ${active
                                    ? 'font-medium text-[var(--c-accent)]'
                                    : 'text-[var(--c-text-secondary)] hover:text-[var(--c-text)]'
                                  }`}
                            >
                                {g.title}
                                {active && (
                                    <span
                                        aria-hidden
                                        className="pointer-events-none absolute bottom-0 left-1 right-1 h-[2px] rounded-full bg-[var(--c-accent)]"
                                    />
                                )}
                            </button>
                        )
                    })}
                </div>

                {canLeft && (
                    <button
                        type="button"
                        onClick={() => scrollRail(-1)}
                        aria-label="向左查看更多分组"
                        className="absolute left-0 top-1/2 -translate-y-1/2 grid place-items-center w-6 h-6 rounded-full
                         bg-[var(--c-surface)] text-[var(--c-text-secondary)]
                         hover:text-[var(--c-text)] transition-colors cursor-pointer"
                    >
                        <ChevronLeft size={14}/>
                    </button>
                )}
                {canRight && (
                    <button
                        type="button"
                        onClick={() => scrollRail(1)}
                        aria-label="向右查看更多分组"
                        className="absolute right-0 top-1/2 -translate-y-1/2 grid place-items-center w-6 h-6 rounded-full
                         bg-[var(--c-surface)] text-[var(--c-text-secondary)]
                         hover:text-[var(--c-text)] transition-colors cursor-pointer"
                    >
                        <ChevronRight size={14}/>
                    </button>
                )}
            </div>

            {/* 分组行高 32px、案例行高 42px，两者的文字都是垂直居中：
                只留 4px 会让「分组下划线 → 首条案例」比「案例之间」窄 6px，
                这里补到 10px，让下划线到首条案例的留白与案例间距一致。 */}
            <div className="-mx-3 mt-2.5 flex flex-col pl-7">
                {rows.map((row) => (
                    <button
                        key={`${row.group ?? 'flat'}-${row.item.prompt}`}
                        type="button"
                        onClick={() => void onPick(row.item.prompt, row.item.expertId)}
                        title={row.item.title ? row.item.prompt : undefined}
                        className="group flex min-h-[42px] w-full items-center gap-3 rounded-[8px] px-3 py-2
                         text-left transition-colors hover:bg-[var(--c-hover-bg)] cursor-pointer"
                    >
                        {row.group && (
                            <>
                                <span className="shrink-0 whitespace-nowrap text-[length:var(--fs-md)]
                                 font-medium leading-[1.5] text-[var(--c-text)]">
                                    {row.group}
                                </span>
                                <span aria-hidden className="h-4 w-px shrink-0 bg-[var(--c-border)]"/>
                            </>
                        )}
                        {/* 箭头作为文字的内联尾巴，跟随文字行盒基线对齐；
                            做成独立 flex 子项时会被 items-center/self-start 带偏，
                            与文字垂直基准不一致（曾出现箭头明显偏高）。 */}
                        <span className={`min-w-0 text-[length:var(--fs-md)] leading-[1.55]
                          ${row.group ? 'text-[var(--c-text-secondary)]' : 'text-[var(--c-text)]'}`}>
                            {row.item.title || row.item.prompt}
                            <ArrowUpRight
                                size={15}
                                aria-hidden
                                className="ml-1 inline-block align-middle text-[var(--c-text-tertiary)] transition-colors
                                 group-hover:text-[var(--c-accent)]"
                            />
                        </span>
                    </button>
                ))}
            </div>

            <div className="mt-1 pl-7">
                <button
                    type="button"
                    onClick={() => setSeed((s) => s + 1)}
                    className="inline-flex h-9 items-center gap-[8px] text-[length:var(--fs-sm)]
                     text-[var(--c-text-tertiary)] transition-colors hover:text-[var(--c-text)] cursor-pointer"
                >
                    <RefreshIcon size={14} className="shrink-0"/>
                    <span className="leading-none">换一换</span>
                </button>
            </div>
        </div>
    )
}
