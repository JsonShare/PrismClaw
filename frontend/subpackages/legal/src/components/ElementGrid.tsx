import {
  ELEMENT_CASE_TYPES,
  ELEMENT_GROUP_TABS,
  elementIcon,
  elementTone,
  type ElementGroupKey,
} from '../data/element'
import type { ElementPick } from '../types'

interface ElementGridProps {
  group: ElementGroupKey
  pick: ElementPick | null
  onGroupChange: (group: ElementGroupKey) => void
  onPick: (pick: ElementPick) => void
}

/** 要素式文书的「分组 tab + 案由卡片（含文书类型子标签）」。 */
export function ElementGrid({ group, pick, onGroupChange, onPick }: ElementGridProps) {
  const rows = ELEMENT_CASE_TYPES.filter((item) => group === 'all' || item.group === group)

  return (
    <section className="legal-catalog" aria-label="选择案由">
      <div className="legal-catalog__tabs" role="tablist" aria-label="案由分类">
        {ELEMENT_GROUP_TABS.map((tab) => (
          <button
            key={tab.key}
            type="button"
            role="tab"
            aria-selected={group === tab.key}
            className={`legal-catalog__tab${group === tab.key ? ' is-active' : ''}`}
            onClick={() => onGroupChange(tab.key)}
          >
            {tab.label}
          </button>
        ))}
      </div>

      {rows.length === 0 ? (
        <p className="legal-catalog__empty">该分类暂无案由</p>
      ) : (
        <div className="legal-grid">
          {rows.map(({ caseType, subTypes, group: itemGroup }) => {
            const Icon = elementIcon(caseType, itemGroup)
            const tone = elementTone(itemGroup, caseType)
            const active = pick?.caseType === caseType
            return (
              <div
                key={caseType}
                className={`legal-card legal-card--element${active ? ' is-selected' : ''}`}
              >
                <button
                  type="button"
                  className="legal-card__hit"
                  aria-pressed={active}
                  onClick={() => onPick({ caseType, subType: subTypes[0] })}
                >
                  <span className={`legal-card__badge tone--${tone}`}>
                    <Icon size={18} strokeWidth={1.75} aria-hidden="true" />
                  </span>
                  <span className="legal-card__title">{caseType}</span>
                </button>
                <span className="legal-card__chips">
                  {subTypes.map((subType) => (
                    <button
                      key={subType}
                      type="button"
                      className={`legal-card__chip${
                        active && pick?.subType === subType ? ' is-picked' : ''
                      }`}
                      aria-pressed={active && pick?.subType === subType}
                      onClick={() => onPick({ caseType, subType })}
                    >
                      {subType}
                    </button>
                  ))}
                </span>
              </div>
            )
          })}
        </div>
      )}
    </section>
  )
}
