#!/usr/bin/env node
import { chromium } from '@playwright/test'
import fs from 'node:fs/promises'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const here = path.dirname(fileURLToPath(import.meta.url))
const root = path.resolve(here, '../..')
const out = path.join(root, '.trae/specs/document-layout-audit/evidence')
const fixturePath = '/tests/fixtures/tiptap_probe.tsx'
await fs.mkdir(out, { recursive: true })
let browser
try {
browser = await chromium.launch({ headless: true })
const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } })
const errors = []
page.on('pageerror', e => errors.push(e.message))
page.on('console', m => { if (m.type() === 'error') errors.push(m.text()) })
await page.goto('http://[::1]:5173/', { waitUntil: 'domcontentloaded' })
await page.evaluate(async fixture => {
  const mod = await import(fixture)
  mod.mountTiptapProbe()
}, fixturePath)
await page.waitForSelector('.ProseMirror.prismdoc-editor')
const result = await page.locator('.prismdoc-editor').evaluate(editor => {
  const style = el => {
    const s = getComputedStyle(el)
    return { display: s.display, listStyleType: s.listStyleType, textIndent: s.textIndent, paddingLeft: s.paddingLeft, margin: s.margin }
  }
  const top = editor.querySelector(':scope > ol > li')
  const nestedOrdered = top?.querySelector('ol')
  const nestedUl = top?.querySelector('ul')
  const paragraphs = top ? Array.from(top.children).filter(el => el.tagName === 'P') : []
  return {
    topAttrs: top?.getAttributeNames().reduce((a, n) => (a[n] = top.getAttribute(n), a), {}),
    topMarker: top ? getComputedStyle(top, '::before').content : null,
    topStyle: top ? style(top) : null,
    paragraphs: paragraphs.map(p => ({ text: p.textContent, ...style(p), rect: { top: p.getBoundingClientRect().top, left: p.getBoundingClientRect().left, height: p.getBoundingClientRect().height } })),
    nestedOrdered: nestedOrdered ? { attrs: nestedOrdered.firstElementChild?.getAttributeNames().reduce((a, n) => (a[n] = nestedOrdered.firstElementChild.getAttribute(n), a), {}), marker: getComputedStyle(nestedOrdered.firstElementChild, '::before').content, style: style(nestedOrdered), rect: { top: nestedOrdered.getBoundingClientRect().top, left: nestedOrdered.getBoundingClientRect().left } } : null,
    nestedUnordered: nestedUl ? { marker: getComputedStyle(nestedUl.firstElementChild, '::marker').content, listStyle: getComputedStyle(nestedUl).listStyleType, style: style(nestedUl) } : null,
    html: editor.innerHTML.slice(0, 6000),
  }
})
await page.screenshot({ path: path.join(out, 'prismdoc-tiptap-list.png'), fullPage: true })
await fs.writeFile(path.join(out, 'prismdoc-tiptap-probe.json'), JSON.stringify({ errors, ...result }, null, 2))
console.log(JSON.stringify({ errors, ...result, html: result.html.slice(0, 800) }, null, 2))
} finally {
  await browser?.close()
}
