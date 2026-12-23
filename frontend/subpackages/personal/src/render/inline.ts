/**
 * 行内 Markdown → 内联样式 HTML。
 *
 * 顺序：esc → 行内 code → 图片 → 链接 → `==mark==` → `**strong**` → `*em*` → `~~del~~`。
 * `images/...` 经 `resolveImage` 输出真实 `<img>`，解析器缺失或返回空时回退 `imgPh` 占位。
 */

export interface InlineStyles {
  codeInline: string
  img: string
  imgPh: string
  a: string
  mark: string
  strong: string
  em: string
  del: string
}

export type ImageResolver = (src: string) => string

const ESCAPES: Record<string, string> = {
  '&': '&amp;',
  '<': '&lt;',
  '>': '&gt;',
  '"': '&quot;',
  "'": '&#039;',
}

export function escapeHtml(value: string): string {
  return value.replace(/[&<>"']/g, (ch) => ESCAPES[ch] ?? ch)
}

export function renderInline(text: string, styles: InlineStyles, resolveImage?: ImageResolver): string {
  let out = escapeHtml(text)
  out = out.replace(/`([^`]+)`/g, (_, code: string) => `<code style="${styles.codeInline}">${code}</code>`)
  out = out.replace(/!\[([^\]]*)\]\(([^)]+)\)/g, (_, alt: string, src: string) => {
    const resolved = src.startsWith('images/') ? (resolveImage?.(src) ?? '') : src
    if (!resolved) {
      return `<span style="${styles.imgPh}">图片 · ${escapeHtml(src.replace(/^images\//, ''))}</span>`
    }
    return `<img src="${escapeHtml(resolved)}" alt="${escapeHtml(alt)}" style="${styles.img}">`
  })
  out = out.replace(/\[([^\]]+)\]\(([^)]+)\)/g, (_, linkText: string, href: string) => {
    if (!/^(https?:|mailto:)/.test(href)) return linkText
    return `<a href="${escapeHtml(href)}" style="${styles.a}">${linkText}</a>`
  })
  out = out.replace(/==([^=]+)==/g, `<mark style="${styles.mark}">$1</mark>`)
  out = out.replace(/\*\*([^*]+)\*\*/g, `<strong style="${styles.strong}">$1</strong>`)
  out = out.replace(/\*([^*]+)\*/g, `<em style="${styles.em}">$1</em>`)
  out = out.replace(/~~([^~]+)~~/g, `<del style="${styles.del}">$1</del>`)
  return out
}
