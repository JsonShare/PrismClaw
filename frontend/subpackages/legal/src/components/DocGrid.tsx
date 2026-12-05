import { TRADITIONAL_CATEGORIES, TRADITIONAL_DOC_TYPES, type TraditionalCategory } from '../data/traditional'

interface DocGridProps {
  category: TraditionalCategory
  selected: string | null
  onCategoryChange: (category: TraditionalCategory) => void
  onSelect: (docType: string) => void
}

/** 传统文书的「分类 tab + 文书卡片」。 */
export function DocGrid({ category, selected, onCategoryChange, onSelect }: DocGridProps) {
  const rows = TRADITIONAL_DOC_TYPES.filter(
    (item) => category === 'all' || item.category === category,
  )

  return (
    <section className="legal-catalog" aria-label="选择文书类型">
      <div className="legal-catalog__tabs" role="tablist" aria-label="文书分类">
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
