/**
 * 块级 Markdown 解析 —— 受控范围：围栏代码 / h1–h3 / 分隔线 / 引用 / 表格 / 列表 / 段落。
 *
 * 解析顺序：围栏代码 → h1–h3 → `---`（走 `endBlock`，不输出 hr）→ 引用（多行合并空格）
 * → 表格（不处理对齐）→ 无序列表 → 有序列表 → 段落。列表扁平化，不解析嵌套。
 */

import { escapeHtml } from './inline'
import type { RenderStyles } from './renderArticle'

interface BlockContext {
  styles: RenderStyles
  inline(text: string): string
  h2Block(title: string, num: number): string
  quoteBlock(text: string): string
  endBlock(): string
}

export function renderBlocks(md: string, ctx: BlockContext): string {
  const { styles: st, inline, h2Block, quoteBlock, endBlock } = ctx
  const lines = md.replace(/\r\n/g, '\n').split('\n')
  const html: string[] = []
  let i = 0
  let h2Count = 0

  while (i < lines.length) {
    const line = lines[i]
    if (!line.trim()) {
      i++
      continue
    }

    if (/^```/.test(line)) {
      const buf: string[] = []
      i++
      while (i < lines.length && !/^```/.test(lines[i])) {
        buf.push(lines[i])
        i++
      }
      i++
      html.push(`<pre style="${st.pre}"><code style="${st.preCode}">${escapeHtml(buf.join('\n'))}</code></pre>`)
      continue
    }

    const h = line.match(/^(#{1,3})\s+(.*)$/)
    if (h) {
      const lv = h[1].length
      if (lv === 2) {
        h2Count++
        html.push(h2Block(h[2], h2Count))
      } else {
        const tag = lv === 1 ? 'h1' : 'h3'
        html.push(`<${tag} style="${st[tag]}">${inline(h[2])}</${tag}>`)
      }
      i++
      continue
    }

    if (/^---+\s*$/.test(line)) {
      html.push(endBlock())
      i++
      continue
    }

    if (/^>\s?/.test(line)) {
      const buf: string[] = []
      while (i < lines.length && /^>\s?/.test(lines[i])) {
        buf.push(lines[i].replace(/^>\s?/, ''))
        i++
      }
      html.push(quoteBlock(buf.join(' ')))
      continue
    }

    if (/^\|.*\|\s*$/.test(line) && i + 1 < lines.length && /^\|[\s:|-]+\|\s*$/.test(lines[i + 1])) {
      const cells = (row: string) =>
        row
          .trim()
          .replace(/^\||\|$/g, '')
          .split('|')
          .map((cell) => cell.trim())
      const head = cells(line)
      i += 2
      const rows: string[][] = []
      while (i < lines.length && /^\|.*\|\s*$/.test(lines[i])) {
        rows.push(cells(lines[i]))
        i++
      }
      html.push(
        `<table style="${st.table}"><thead><tr>${head
          .map((c) => `<th style="${st.th}">${inline(c)}</th>`)
          .join('')}</tr></thead><tbody>${rows
          .map((r) => `<tr>${r.map((c) => `<td style="${st.td}">${inline(c)}</td>`).join('')}</tr>`)
          .join('')}</tbody></table>`,
      )
      continue
    }

    if (/^\s*[-*]\s+/.test(line)) {
      const buf: string[] = []
      while (i < lines.length && /^\s*[-*]\s+/.test(lines[i])) {
        buf.push(lines[i].replace(/^\s*[-*]\s+/, ''))
        i++
      }
      html.push(
        `<ul style="${st.ul}">${buf.map((t) => `<li style="${st.li}">${inline(t)}</li>`).join('')}</ul>`,
      )
      continue
    }

    if (/^\s*\d+\.\s+/.test(line)) {
      const buf: string[] = []
      while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) {
        buf.push(lines[i].replace(/^\s*\d+\.\s+/, ''))
        i++
      }
      html.push(
        `<ol style="${st.ol}">${buf.map((t) => `<li style="${st.li}">${inline(t)}</li>`).join('')}</ol>`,
      )
      continue
    }

    const buf: string[] = []
    while (
      i < lines.length &&
      lines[i].trim() &&
      !/^(#{1,3}\s|```|>|\s*[-*]\s|\s*\d+\.\s|\||---)/.test(lines[i])
    ) {
      buf.push(lines[i])
      i++
    }
    html.push(`<p style="${st.p}">${inline(buf.join(' '))}</p>`)
  }

  return html.join('')
}
