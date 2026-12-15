#!/usr/bin/env node
/** Real Chromium computed-style probe for the PrismDoc audit fixture. */
import { chromium } from '@playwright/test'
import fs from 'node:fs/promises'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const here = path.dirname(fileURLToPath(import.meta.url))
const root = path.resolve(here, '../..')
const outDir = path.join(root, '.trae/specs/document-layout-audit/evidence')
await fs.mkdir(outDir, { recursive: true })
const browser = await chromium.launch({ headless: true })
const page = await browser.newPage({ viewport: { width: 1440, height: 1000 }, deviceScaleFactor: 1 })
const errors = []
page.on('console', msg => { if (msg.type() === 'error') errors.push(msg.text()) })
page.on('pageerror', error => errors.push(error.message))
const url = 'http://[::1]:5173/'
await page.goto(url, { waitUntil: 'domcontentloaded' })
await page.evaluate(async () => {
  await import('/src/components/file/docEditor/prismdoc-tokens.generated.css')
  await import('/src/components/file/docEditor/prismdoc-page.css')
  document.getElementById('root')?.remove()
  const host = document.createElement('div')
  host.className = 'prismdoc-editor-host'
  host.style.height = 'auto'
  host.innerHTML = `
    <article class="prismdoc-editor" data-testid="editor">
      <h1>一级标题：排版审计样本</h1>
      <h2>二级标题：付款条款</h2>
      <h3>三级标题：补充约定</h3>
      <h4>四级标题：历史文档节点 H4</h4>
      <h5>五级标题：历史文档节点 H5</h5>
      <h6>六级标题：历史文档节点 H6</h6>
      <p>${'这是用于检查中文换行、首行缩进和段落高度的合成合同条款。'.repeat(8)}</p>
      <ol start="4">
        <li data-cn-number="四"><p>第四项首段，应显示中文编号。</p><p>这是列表项续段，需要检查是否另起一行以及缩进是否一致。</p>
          <ol start="7"><li data-cn-number="七"><p>嵌套有序项，需检查标记是否可见。</p></li></ol>
          <ul><li><p>嵌套无序项 A</p></li><li><p>嵌套无序项 B</p></li></ul>
        </li>
        <li data-cn-number="五"><p>第五项。</p></li>
      </ol>
      <table>
        <thead><tr><th><p>项目</p></th><th><p>结果</p></th></tr></thead>
        <tbody>${Array.from({ length: 40 }, (_, i) => `<tr><td><p>第 ${i + 1} 行</p></td><td><p>用于检查长表跨页与表头。</p></td></tr>`).join('')}</tbody>
      </table>
      <pre><code>const answer = 42\nconst text = "代码字号"</code></pre>
      <blockquote><p>引用段落：检查边距、颜色和字号。</p></blockquote>
    </article>`
  document.body.append(host)
})
await page.waitForSelector('[data-testid="editor"] h6')

async function snapshot(theme) {
  if (theme === 'dark') await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'dark'))
  return page.locator('[data-testid="editor"]').evaluate(editor => {
    const cs = el => {
      const s = getComputedStyle(el)
      return {
        fontSize: s.fontSize, fontFamily: s.fontFamily, lineHeight: s.lineHeight,
        textIndent: s.textIndent, textAlign: s.textAlign, fontWeight: s.fontWeight,
        color: s.color, backgroundColor: s.backgroundColor, display: s.display,
        paddingLeft: s.paddingLeft, marginTop: s.marginTop, marginBottom: s.marginBottom,
      }
    }
    const pick = selector => {
      const el = editor.querySelector(selector)
      return el ? cs(el) : null
    }
    const firstLi = editor.querySelector(':scope > ol > li')
    const nestedOl = firstLi?.querySelector('ol')
    const continuation = firstLi?.querySelectorAll(':scope > p')[1]
    const table = editor.querySelector('table')
    const rect = el => {
      const r = el.getBoundingClientRect()
      return { x: r.x, y: r.y, width: r.width, height: r.height }
    }
    return {
      theme: document.documentElement.dataset.theme || 'light',
      editor: cs(editor),
      h1: pick('h1'), h2: pick('h2'), h3: pick('h3'),
      h4: pick('h4'), h5: pick('h5'), h6: pick('h6'),
      bodyP: pick(':scope > p'), table: cs(table), th: pick('th'), td: pick('td'),
      pre: pick('pre'), preCode: pick('pre code'), blockquote: pick('blockquote'),
      topLevelMarker: firstLi ? getComputedStyle(firstLi, '::before').content : null,
      nestedList: nestedOl ? { ...cs(nestedOl), rect: rect(nestedOl), marker: getComputedStyle(nestedOl.firstElementChild, '::before').content, listStyle: getComputedStyle(nestedOl).listStyleType } : null,
      continuation: continuation ? { ...cs(continuation), rect: rect(continuation) } : null,
      tableRect: rect(table),
      horizontalOverflow: editor.scrollWidth > editor.clientWidth + 1,
      pageWidth: editor.getBoundingClientRect().width,
      scrollWidth: editor.scrollWidth,
      clientWidth: editor.clientWidth,
    }
  })
}

const light = await snapshot('light')
await page.screenshot({ path: path.join(outDir, 'prismdoc-browser-light.png'), fullPage: true })
const dark = await snapshot('dark')
await page.screenshot({ path: path.join(outDir, 'prismdoc-browser-dark.png'), fullPage: true })
const report = {
  url,
  browser: browser.version(),
  viewport: { width: 1440, height: 1000 },
  errors,
  light,
  dark,
  limits: [
    'Screen media only; PrismDoc has no dedicated print entry or @page contract.',
    'Static audit fixture uses semantic HTML, not a mounted Tiptap editor or React host state.',
    'Long table screen height is not Word/PDF pagination evidence.',
    'Contrast ratios are calculated from computed sRGB colors; no WCAG conformance claim beyond measured pairs.',
  ],
}
await fs.writeFile(path.join(outDir, 'prismdoc-browser-probe.json'), JSON.stringify(report, null, 2))
console.log(JSON.stringify({ errors, h4: light.h4, table: light.table, th: light.th, nested: light.nestedList, continuation: light.continuation, darkEditor: dark.editor }, null, 2))
await browser.close()
