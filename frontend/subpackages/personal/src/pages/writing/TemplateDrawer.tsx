/**
 * 样式模板抽屉 —— 560px 宽，分类过滤 + 缩略卡即时应用。
 *
 * 缩略预览用固定示例正文 `SAMPLE_MARKDOWN` 以 `compact` 渲染，按模板 id 缓存；
 * 不传 `resolveImage`（示例里没有图片）。
 */

import { useMemo } from 'react'
import { TEMPLATE_CATEGORIES, templatesByCategory } from '../../templates/categories'
import type { TemplateCategoryFilter } from '../../templates/categories'
import { SAMPLE_MARKDOWN, TEMPLATES } from '../../templates/templates'
import { renderArticle } from '../../render/renderArticle'
import type { WritingTemplate } from '../../types/writing'
import { Check, LayoutTemplate, X } from './ui'

interface TemplateDrawerProps {
  open: boolean
  category: TemplateCategoryFilter
  activeTemplateId: string
  onCategoryChange: (category: TemplateCategoryFilter) => void
  onPick: (template: WritingTemplate) => void
  onClose: () => void
}

const thumbCache = new Map<string, string>()

function templateThumbHtml(tpl: WritingTemplate): string {
  const cached = thumbCache.get(tpl.id)
  if (cached !== undefined) return cached
  const html = renderArticle(SAMPLE_MARKDOWN, tpl, 'compact')
  thumbCache.set(tpl.id, html)
  return html
}

export function TemplateDrawer({
  open,
  category,
  activeTemplateId,
  onCategoryChange,
  onPick,
  onClose,
}: TemplateDrawerProps) {
  const list = useMemo(() => templatesByCategory(category), [category])

  return (
    <>
      <div
        className={open ? 'drawer-mask open' : 'drawer-mask'}
        data-tpl-mask
        onClick={(event) => {
          if (event.target === event.currentTarget) onClose()
        }}
      />
      <aside
        className={open ? 'drawer drawer--wide open' : 'drawer drawer--wide'}
        aria-label="样式模板"
        aria-hidden={!open}
      >
        <div className="drawer-head">
          <span className="ico">
            <LayoutTemplate />
          </span>
          <b>样式模板</b>
          <span className="grow" />
          <button type="button" className="icon-btn" aria-label="关闭" onClick={onClose}>
            <X />
          </button>
        </div>
        <div className="tpl-cats">
          <div className="seg">
            {TEMPLATE_CATEGORIES.map((item) => (
              <button
                type="button"
                key={item}
                className={item === category ? 'active' : undefined}
                onClick={() => onCategoryChange(item)}
              >
                {item}
              </button>
            ))}
          </div>
          <span className="muted">共 {TEMPLATES.length} 套 · 选中即应用</span>
        </div>
        <div className="drawer-body tpl-grid">
          {list.map((tpl) => {
            const active = tpl.id === activeTemplateId
            const T = tpl.tokens
            return (
              <button
                type="button"
                key={tpl.id}
                className={active ? 'tpl-card active' : 'tpl-card'}
                onClick={() => onPick(tpl)}
              >
                <span className="tpl-card__preview" style={{ background: T.bg }}>
                  <span
                    className="tpl-card__mini"
                    dangerouslySetInnerHTML={{ __html: templateThumbHtml(tpl) }}
                  />
                </span>
                <span className="tpl-card__meta">
                  <span className="tpl-card__name">
                    {tpl.name}
                    {active && (
                      <span className="tpl-card__using">
                        <Check />
                        使用中
                      </span>
                    )}
                  </span>
                  <span className="tpl-card__desc">{tpl.desc}</span>
                </span>
              </button>
            )
          })}
        </div>
      </aside>
    </>
  )
}
