import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const frontendRoot = fileURLToPath(new URL('../', import.meta.url))
const cssPath = path.join(frontendRoot, 'src/components/file/docEditor/prismdoc-page.css')
const css = fs.readFileSync(cssPath, 'utf8')

// D-06: 这些是 PrismDoc 屏幕的局部显式映射，不修改 document-style.json，
// 也不改变全局 --fs-* 或 DOCX 打印主题。
test('屏幕表格和代码使用与 OOXML 普通单元格/CodeBlock 对齐的 10.5pt=14px', () => {
  assert.match(css, /\.prismdoc-editor\s*\{[^}]*--pdoc-table-font-size:\s*14px;/s)
  assert.match(css, /\.prismdoc-editor\s*\{[^}]*--pdoc-code-font-size:\s*14px;/s)
  assert.match(css, /\.prismdoc-editor table\s*\{[^}]*font-size:\s*var\(--pdoc-table-font-size\)/s)
  assert.match(css, /\.prismdoc-editor pre\s*\{[^}]*font-size:\s*var\(--pdoc-code-font-size\)/s)
  assert.match(css, /\.prismdoc-editor pre code\s*\{[^}]*font-size:\s*inherit/s)
  assert.match(css, /\.prismdoc-editor code\s*\{[^}]*font-size:\s*inherit/s, '行内 code run 跟随所在段落，OOXML 未给所有 code run 单独设置 10.5pt')
  assert.doesNotMatch(css, /\.prismdoc-editor pre\s*\{[^}]*font-size:\s*12px/s)
  assert.doesNotMatch(css, /\.prismdoc-editor code\s*\{[^}]*font-size:\s*\.92em/s)
})

test('h4-h6 明确继承 h2/h3 的标题角色，而不是落回正文', () => {
  const headingRule = css.match(/(\.prismdoc-editor\s*>\s*h2,[\s\S]*?)\{/)?.[1] || ''
  for (const level of [2, 3, 4, 5, 6]) {
    assert.match(headingRule, new RegExp(`\\.prismdoc-editor\\s*>\\s*h${level}`), `h${level} 应加入共同标题规则`)
  }
  const h3to6Sizes = css.match(/\.prismdoc-editor\s*>\s*h3,([\s\S]*?)\{[^}]*font-size:\s*var\(--pdoc-h3-size\)/)?.[0] || ''
  for (const level of [3, 4, 5, 6]) assert.match(h3to6Sizes, new RegExp(`h${level}`))
  assert.match(css, /\.prismdoc-editor\s*>\s*h2,[\s\S]*?\.prismdoc-editor\s*>\s*h6\s*\{[^}]*break-after:\s*avoid-page/s, 'keepNext 是 OOXML 概念；屏幕用 break-after: avoid-page 表达同页倾向')
})

test('暗色覆盖仅限 PrismDoc 语义 token，不修改生成源或全局正文 token', () => {
  assert.match(css, /\[data-theme=['"]dark['"]\]\s*\.prismdoc-editor\s*\{/)
  const dark = css.slice(css.indexOf("[data-theme='dark'] .prismdoc-editor {"))
  for (const token of [
    '--pdoc-ink', '--pdoc-heading-ink', '--pdoc-muted-ink', '--pdoc-link-ink',
    '--pdoc-code-ink', '--pdoc-code-fill', '--pdoc-quote-fill',
    '--pdoc-table-border-color', '--pdoc-table-header-fill',
    '--pdoc-table-row-fill', '--pdoc-table-alt-fill',
  ]) assert.ok(dark.includes(token), `缺少暗色 token ${token}`)
  assert.doesNotMatch(css, /\[data-theme=['"]dark['"]\]\s*\{[^}]*--c-text:/s)
})

test('所有层级有序列表都使用 data-cn-number，且正文列与标记列分离', () => {
  assert.match(css, /\.prismdoc-editor\s+ol\s*\{[^}]*list-style:\s*none/s)
  assert.match(css, /\.prismdoc-editor\s+ol\s*>\s*li::before\s*\{[^}]*content:\s*attr\(data-cn-number\)/s)
  assert.match(css, /\.prismdoc-editor\s+ol\s*>\s*li\s*\{[^}]*display:\s*grid/s)
  assert.match(css, /\.prismdoc-editor\s+ol\s*>\s*li\s*>\s*\*\s*\{[^}]*grid-column:\s*2/s)
  assert.match(css, /\.prismdoc-editor\s+ol\s+ol\s*\{[^}]*padding-left:\s*var\(--pdoc-list-level-gap\)/s)
  assert.doesNotMatch(css, /\.prismdoc-editor\s*>\s*ol\s*>\s*li::before/, '编号规则不得只覆盖顶层 ol')
  assert.doesNotMatch(css, /\.prismdoc-editor\s*>\s*ol\s*>\s*li\s*>\s*p\s*\{[^}]*display:\s*inline[^}]*\}/s)
})
