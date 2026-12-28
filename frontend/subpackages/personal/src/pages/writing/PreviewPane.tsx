/**
 * 预览栏 —— 模板 / 密度切换 + 公众号排版预览。
 *
 * HTML 统一来自 `renderArticle`（与复制富文本同一来源，C8）；图片经 `fileRawUrl`
 * 带鉴权加载，加载失败由 `onErrorCapture` 替换为 `img-ph` 占位（防循环触发）。
 */

import { useEffect, useMemo, useRef } from 'react'
import type { MouseEvent } from 'react'
import { fileRawUrl } from '../../api/client'
import { densityScale, renderArticle } from '../../render/renderArticle'
import type { Density, WritingTemplate } from '../../types/writing'
import { DENSITY_OPTIONS, Eye, LayoutTemplate, Seg } from './ui'

interface PreviewPaneProps {
  articleId: string
  markdown: string
  tpl: WritingTemplate
  density: Density
  /** 只读态：禁止切换模板 / 密度，预览正文与复制不受影响。 */
  readOnly?: boolean
  onDensityChange: (density: Density) => void
  onOpenTemplates: () => void
}

function placeholderStyle(tpl: WritingTemplate, density: Density): string {
  const T = tpl.tokens
  const SZ = tpl.sizes
  const k = densityScale(density)
  const gap = Math.round(SZ.gap * k)
  return (
    `display:flex;align-items:center;justify-content:center;width:100%;height:168px;` +
    `margin:0 0 ${gap}px;border-radius:6px;background:${T.soft};color:${T.muted};` +
    `font-size:12px;letter-spacing:.04em;`
  )
}

function missingImageName(src: string): string {
  return src.replace(/^images\//, '').split('?')[0]
}

export function PreviewPane({
  articleId,
  markdown,
  tpl,
  density,
  readOnly = false,
  onDensityChange,
  onOpenTemplates,
}: PreviewPaneProps) {
  const bodyRef = useRef<HTMLDivElement>(null)
  const T = tpl.tokens

  const html = useMemo(
    () =>
      renderArticle(markdown, tpl, density, (src) =>
        src.startsWith('images/') ? fileRawUrl(articleId, src) : src,
      ),
    [markdown, tpl, density, articleId],
  )

  // 渲染后兜底：极端情况下 onError 早于节点挂载时不一定会冒泡到，这里再扫一遍已失败图片。
  useEffect(() => {
    const root = bodyRef.current
    if (!root) return
    root.querySelectorAll<HTMLImageElement>('img').forEach((img) => {
      img.onerror = () => {
        const src = img.getAttribute('src') ?? ''
        const span = document.createElement('span')
        span.className = 'img-ph'
        span.setAttribute('style', placeholderStyle(tpl, density))
        span.textContent = `图片 · ${missingImageName(src)}`
        img.replaceWith(span)
      }
    })
  }, [html, tpl, density])

  const handleErrorCapture = (event: MouseEvent<HTMLDivElement>) => {
    const target = event.target
    if (!(target instanceof HTMLImageElement)) return
    const src = target.getAttribute('src') ?? ''
    const span = document.createElement('span')
    span.className = 'img-ph'
    span.setAttribute('style', placeholderStyle(tpl, density))
    span.textContent = `图片 · ${missingImageName(src)}`
    target.replaceWith(span)
  }

  return (
    <div className="pv-pane">
      <div className="pv-bar">
        <span className="pv-label">
          <Eye />
          公众号预览
        </span>
        <button
          type="button"
          className="tpl-trigger"
          onClick={onOpenTemplates}
          disabled={readOnly}
          aria-disabled={readOnly}
        >
          <span
            className="tpl-trigger__swatch"
            style={{ background: T.bg, boxShadow: `inset 0 0 0 1px ${T.line}` }}
          />
          <span className="tpl-trigger__name">{tpl.name}</span>
          <LayoutTemplate />
        </button>
        <span className="grow" />
        <Seg
          options={DENSITY_OPTIONS}
          value={density}
          onChange={onDensityChange}
          ariaLabel="密度"
          disabled={readOnly}
        />
      </div>
      <div className="pv-scroll">
        <div className="pv-sheet" style={{ background: T.bg }}>
          <div
            className="art-body"
            ref={bodyRef}
            onErrorCapture={handleErrorCapture}
            dangerouslySetInnerHTML={{ __html: html }}
          />
        </div>
      </div>
    </div>
  )
}
