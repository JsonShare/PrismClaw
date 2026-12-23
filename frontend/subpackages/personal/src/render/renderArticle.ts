/**
 * Markdown → 全内联样式 HTML —— 预览与复制富文本的唯一 HTML 来源。
 *
 * 受控范围：块级结构见 `renderBlocks`，行内结构见 `renderInline`；
 * 图片经 `resolveImage` 输出真实 `<img>`（缺失/返回空回退 `imgPh`），
 * 代码块输出纯文本 `<pre><code>`（不接 Shiki）。
 */

import type { Density, WritingTemplate } from '../types/writing'
import { renderBlocks } from './blocks'
import { renderInline, type InlineStyles, type ImageResolver } from './inline'

const MONO = "'SF Mono', Menlo, Consolas, monospace"

export interface RenderStyles extends InlineStyles {
  h1: string
  h2: string
  h3: string
  p: string
  ul: string
  ol: string
  li: string
  pre: string
  preCode: string
  table: string
  th: string
  td: string
  hr: string
}

export function densityScale(density: Density): number {
  if (density === 'compact') return 0.92
  if (density === 'relaxed') return 1.08
  return 1
}

/** 渲染整篇文章；形参 `tpl` 由调用方经 `tplOf(templateId)` 解析，未知模板回落已在调用方完成。 */
export function renderArticle(
  md: string,
  tpl: WritingTemplate,
  density: Density,
  resolveImage?: ImageResolver,
): string {
  const k = densityScale(density)
  const fs = (n: number) => (n * k).toFixed(1) + 'px'
  const gap = (n: number) => Math.round(n * k) + 'px'
  const T = tpl.tokens
  const SZ = tpl.sizes
  const ST = tpl.structure
  const accentOf = (num: number) => (ST.palette ? ST.palette[(num - 1) % ST.palette.length] : T.accent)

  const st: RenderStyles = {
    h1: `margin:0 0 ${gap(18)};font-family:${tpl.font.head};font-size:${fs(SZ.h1)};line-height:1.4;font-weight:700;color:${T.title};letter-spacing:-.01em;`,
    h2: `margin:0;font-family:${tpl.font.head};font-size:${fs(SZ.h2)};line-height:1.45;font-weight:700;color:${T.title};`,
    h3: `margin:${gap(22)} 0 ${gap(10)};font-family:${tpl.font.head};font-size:${fs(SZ.h3)};line-height:1.5;font-weight:650;color:${T.title};`,
    p: `margin:0 0 ${gap(SZ.gap)};font-size:${fs(SZ.body)};line-height:${SZ.lh};color:${T.body};letter-spacing:.01em;`,
    strong: `font-weight:700;color:${T.strong};`,
    em: 'font-style:italic;',
    del: `text-decoration:line-through;color:${T.muted};`,
    mark: `padding:2px 6px;border-radius:3px;background:${T.tagBg};color:${T.title};font-weight:700;`,
    a: `color:${T.accent};text-decoration:none;border-bottom:1px solid ${T.accent};`,
    ul: `margin:0 0 ${gap(SZ.gap)};padding-left:22px;font-size:${fs(SZ.body)};line-height:${SZ.lh};color:${T.body};`,
    ol: `margin:0 0 ${gap(SZ.gap)};padding-left:22px;font-size:${fs(SZ.body)};line-height:${SZ.lh};color:${T.body};`,
    li: `margin:0 0 ${gap(6)};`,
    codeInline: `padding:2px 6px;border-radius:4px;background:${T.codeBg};color:${T.codeFg};font-family:${MONO};font-size:${fs(SZ.body - 1.5)};`,
    pre: `margin:0 0 ${gap(SZ.gap)};padding:14px 16px;border-radius:6px;background:${T.preBg};overflow-x:auto;`,
    preCode: `display:block;font-family:${MONO};font-size:${fs(SZ.body - 2)};line-height:1.7;color:${T.preFg};white-space:pre;`,
    table: `width:100%;margin:0 0 ${gap(SZ.gap)};border-collapse:collapse;font-size:${fs(SZ.body - 1)};line-height:1.65;color:${T.body};`,
    th: `padding:8px 10px;text-align:left;font-weight:650;color:${T.tableHeadFg || T.title};background:${T.tableHeadBg};border:1px solid ${T.line};`,
    td: `padding:8px 10px;border:1px solid ${T.line};`,
    hr: `margin:${gap(26)} 0;border:0;border-top:1px solid ${T.line};`,
    img: `display:block;max-width:100%;margin:0 0 ${gap(SZ.gap)};border-radius:6px;`,
    imgPh: `display:flex;align-items:center;justify-content:center;width:100%;height:168px;margin:0 0 ${gap(SZ.gap)};border-radius:6px;background:${T.soft};color:${T.muted};font-size:12px;letter-spacing:.04em;`,
  }

  const inline = (text: string) => renderInline(text, st, resolveImage)

  /* ── 结构件：h2 编号 ── */
  const pad2 = (n: number) => String(n).padStart(2, '0')
  const h2Block = (title: string, num: number) => {
    const ac = accentOf(num)
    const h2 = `<h2 style="${st.h2}">${inline(title)}</h2>`
    if (ST.numStyle === 'none') {
      const decor = ST.h2Decor
      if (decor === 'bar') {
        return `<section style="margin:${gap(28)} 0 ${gap(12)};padding-left:10px;border-left:3px solid ${ac};">${h2}</section>`
      }
      if (decor === 'underline') {
        return `<section style="margin:${gap(28)} 0 ${gap(14)};padding-bottom:8px;border-bottom:2px solid ${ac};">${h2}</section>`
      }
      if (decor === 'rule') {
        return `<section style="margin:${gap(34)} 0 ${gap(14)};padding-top:12px;border-top:2px solid ${T.title};">${h2}</section>`
      }
      return `<section style="margin:${gap(28)} 0 ${gap(12)};">${h2}</section>`
    }
    if (ST.numStyle === 'watermark') {
      return (
        `<section style="margin:${gap(40)} 0 ${gap(16)};padding-bottom:12px;border-bottom:1px solid ${T.line};">` +
        `<p style="margin:0 0 6px;font-size:${fs(40)};font-weight:900;line-height:1;letter-spacing:-2px;color:${T.line};">${pad2(num)}</p>${h2}</section>`
      )
    }
    if (ST.numStyle === 'badge') {
      return (
        `<section style="margin:${gap(36)} 0 ${gap(16)};text-align:center;">` +
        `<p style="margin:0 0 10px;"><span style="display:inline-block;width:40px;height:40px;border-radius:50%;background:${ac};color:#FFFFFF;font-size:15px;font-weight:800;line-height:40px;text-align:center;">${pad2(num)}</span></p>` +
        `<h2 style="${st.h2}">${inline(title)}</h2></section>`
      )
    }
    if (ST.numStyle === 'chip') {
      return (
        `<section style="margin:${gap(32)} 0 ${gap(14)};background:${T.soft};border-radius:10px;padding:11px 15px;display:flex;align-items:center;">` +
        `<p style="margin:0 12px 0 0;font-size:${fs(20)};font-weight:900;color:${ac};line-height:1;letter-spacing:-.5px;">${pad2(num)}</p>${h2}</section>`
      )
    }
    // plain：大编号上置 + 短横线
    return (
      `<section style="margin:${gap(36)} 0 ${gap(16)};">` +
      `<p style="margin:0 0 6px;font-size:${fs(24)};font-weight:900;color:${ac};line-height:1;letter-spacing:-.5px;">${pad2(num)}</p>${h2}` +
      `<section style="width:40px;height:3px;background:${ac};margin-top:10px;"></section></section>`
    )
  }

  /* ── 结构件：引用块 ── */
  const quoteBlock = (text: string) => {
    const inner = inline(text)
    if (ST.quoteStyle === 'card') {
      return (
        `<section style="margin:0 0 ${gap(SZ.gap)};padding:14px 18px;background:${T.soft};border-radius:10px;">` +
        `<p style="margin:0;font-size:${fs(SZ.body)};line-height:${SZ.lh};font-weight:600;color:${T.title};">${inner}</p></section>`
      )
    }
    if (ST.quoteStyle === 'warm') {
      return (
        `<section style="margin:0 0 ${gap(SZ.gap)};padding:14px 18px;background:${T.soft};border-left:3px solid ${T.accent};border-radius:0 8px 8px 0;">` +
        `<p style="margin:0;font-size:${fs(SZ.body)};line-height:${SZ.lh};color:${T.body};">${inner}</p></section>`
      )
    }
    if (ST.quoteStyle === 'big') {
      return (
        `<section style="margin:${gap(24)} 0;padding:4px 0 4px 20px;border-left:3px solid ${T.accent};">` +
        `<p style="margin:0;font-family:${tpl.font.head};font-size:${fs(SZ.body + 2)};line-height:1.8;font-style:italic;color:${T.accent};">${inner}</p></section>`
      )
    }
    return (
      `<section style="margin:0 0 ${gap(SZ.gap)};padding:12px 16px;background:${T.soft};border-left:3px solid ${T.accent};border-radius:0 6px 6px 0;">` +
      `<p style="margin:0;font-size:${fs(SZ.body - 0.5)};line-height:${SZ.lh};color:${T.muted};">${inner}</p></section>`
    )
  }

  /* ── 结构件：文末分隔 ── */
  const endBlock = () => {
    if (ST.endStyle === 'line') return `<hr style="${st.hr}">`
    if (ST.endStyle === 'square') {
      return `<section style="margin:${gap(28)} 0;text-align:center;"><span style="display:inline-block;width:8px;height:8px;background:${T.accent};"></span></section>`
    }
    if (ST.endStyle === 'dot') {
      return (
        `<section style="margin:${gap(28)} 0;text-align:center;line-height:0;">` +
        `<span style="display:inline-block;width:5px;height:5px;border-radius:50%;background:${T.accent};margin:0 5px;"></span>` +
        `<span style="display:inline-block;width:5px;height:5px;border-radius:50%;background:${T.accent};margin:0 5px;opacity:.55;"></span>` +
        `<span style="display:inline-block;width:5px;height:5px;border-radius:50%;background:${T.accent};margin:0 5px;opacity:.3;"></span></section>`
      )
    }
    return (
      `<section style="margin:${gap(28)} 0;display:flex;align-items:center;justify-content:center;">` +
      `<span style="display:inline-block;height:1px;width:44px;background:${T.line};margin-right:14px;"></span>` +
      `<span style="font-size:10px;color:${T.muted};letter-spacing:4px;font-weight:500;">END</span>` +
      `<span style="display:inline-block;height:1px;width:44px;background:${T.line};margin-left:14px;"></span></section>`
    )
  }

  return renderBlocks(md, { styles: st, inline, h2Block, quoteBlock, endBlock })
}
