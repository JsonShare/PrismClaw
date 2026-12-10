import { useCallback, useEffect, useRef, useState } from 'react'
import { ChevronLeft, ChevronRight } from 'lucide-react'
import { TRADITIONAL_CATEGORIES, TRADITIONAL_DOC_TYPES, type TraditionalCategory } from '../data/traditional'

interface DocGridProps {
  category: TraditionalCategory
  selected: string | null
  onCategoryChange: (category: TraditionalCategory) => void
  onSelect: (docType: string) => void
}

interface CategoryScrollState {
  overflow: boolean
  canScrollLeft: boolean
  canScrollRight: boolean
}

/** 传统文书的「分类 tab + 文书卡片」。 */
export function DocGrid({ category, selected, onCategoryChange, onSelect }: DocGridProps) {
  const tabsRef = useRef<HTMLDivElement | null>(null)
  const [scrollState, setScrollState] = useState<CategoryScrollState>({
    overflow: false,
    canScrollLeft: false,
    canScrollRight: false,
  })
  const rows = TRADITIONAL_DOC_TYPES.filter(
    (item) => category === 'all' || item.category === category,
  )

  const updateScrollState = useCallback(() => {
    const tabs = tabsRef.current
    if (!tabs) return
    const maxScrollLeft = Math.max(0, tabs.scrollWidth - tabs.clientWidth)
    const next = {
      overflow: maxScrollLeft > 1,
      canScrollLeft: tabs.scrollLeft > 1,
      canScrollRight: tabs.scrollLeft < maxScrollLeft - 1,
    }
    setScrollState((prev) =>
      prev.overflow === next.overflow &&
      prev.canScrollLeft === next.canScrollLeft &&
      prev.canScrollRight === next.canScrollRight
        ? prev
        : next,
    )
  }, [])

  useEffect(() => {
    const tabs = tabsRef.current
    if (!tabs) return

    updateScrollState()
    tabs.addEventListener('scroll', updateScrollState, { passive: true })
    const observer = new ResizeObserver(updateScrollState)
    observer.observe(tabs)
    tabs.querySelectorAll<HTMLButtonElement>('[role="tab"]').forEach((tab) => observer.observe(tab))
    void document.fonts?.ready.then(updateScrollState)

    return () => {
      tabs.removeEventListener('scroll', updateScrollState)
      observer.disconnect()
    }
  }, [updateScrollState])

  const scrollCategories = useCallback((direction: -1 | 1) => {
    const tabs = tabsRef.current
    if (!tabs) return
    const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches
    tabs.scrollBy({
      left: direction * Math.max(160, Math.round(tabs.clientWidth * 0.7)),
      behavior: reduceMotion ? 'auto' : 'smooth',
    })
  }, [])

  return (
    <section className="legal-catalog" aria-label="选择文书类型">
      <div className="legal-catalog__nav">
        <button
          type="button"
          className={`legal-catalog__scroll-btn${scrollState.overflow ? '' : ' is-hidden'}`}
          aria-label="向左滚动文书分类"
          aria-controls="traditional-doc-categories"
          aria-hidden={!scrollState.overflow}
          tabIndex={scrollState.overflow ? 0 : -1}
          disabled={!scrollState.canScrollLeft}
          onClick={() => scrollCategories(-1)}
        >
          <ChevronLeft size={18} aria-hidden="true" />
        </button>
        <div
          id="traditional-doc-categories"
          ref={tabsRef}
          className={`legal-catalog__tabs legal-catalog__tabs--traditional${scrollState.overflow ? ' is-overflowing' : ''}`}
          role="tablist"
          aria-label="文书分类"
        >
          {TRADITIONAL_CATEGORIES.map((tab) => (
            <button
              key={tab.key}
              type="button"
              role="tab"
              aria-selected={category === tab.key}
              className={`legal-catalog__tab${category === tab.key ? ' is-active' : ''}`}
              onClick={() => onCategoryChange(tab.key)}
            >
              {tab.label}
            </button>
          ))}
        </div>
        <button
          type="button"
          className={`legal-catalog__scroll-btn${scrollState.overflow ? '' : ' is-hidden'}`}
          aria-label="向右滚动文书分类"
          aria-controls="traditional-doc-categories"
          aria-hidden={!scrollState.overflow}
          tabIndex={scrollState.overflow ? 0 : -1}
          disabled={!scrollState.canScrollRight}
          onClick={() => scrollCategories(1)}
        >
          <ChevronRight size={18} aria-hidden="true" />
        </button>
      </div>

      {rows.length === 0 ? (
        <p className="legal-catalog__empty">该分类暂无文书</p>
      ) : (
        <div className="legal-grid">
          {rows.map(({ name, desc, icon: Icon, category: tone }) => (
            <button
              key={name}
              type="button"
              className={`legal-card${selected === name ? ' is-selected' : ''}`}
              aria-pressed={selected === name}
              onClick={() => onSelect(name)}
            >
              <span className={`legal-card__badge tone--${tone}`}>
                <Icon size={18} strokeWidth={1.75} aria-hidden="true" />
              </span>
              <span className="legal-card__title">{name}</span>
              <span className="legal-card__desc">{desc}</span>
            </button>
          ))}
        </div>
      )}
    </section>
  )
}
