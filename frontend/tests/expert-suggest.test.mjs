import assert from 'node:assert/strict'
import test from 'node:test'
import { build } from 'esbuild'

const entry = new URL('../src/lib/chat/expertSuggest.ts', import.meta.url)
const result = await build({
  entryPoints: [entry.pathname],
  bundle: true,
  write: false,
  platform: 'node',
  format: 'esm',
  loader: { '.png': 'dataurl', '.svg': 'dataurl', '.jpg': 'dataurl' },
})
const mod = await import(
  `data:text/javascript;base64,${Buffer.from(result.outputFiles[0].text).toString('base64')}`
)
const {
  SUGGEST_DEBOUNCE_MS,
  SUGGEST_MAX_TEXT_CHARS,
  normalizeSuggestions,
  suggestTextOf,
} = mod

test('输入停顿阈值是 1 秒', () => {
  assert.equal(SUGGEST_DEBOUNCE_MS, 1000)
})

test('suggestTextOf 去掉 skill/file/doc 卡片标记、折叠空白并截断', () => {
  const input = '<|skill|contract-review%3Areview|>  帮我   审查这份合同\n\n<|file|a.pdf|>'
  assert.equal(suggestTextOf(input), '帮我 审查这份合同')
  assert.equal(suggestTextOf('   \n '), '')
  assert.equal(suggestTextOf('合'.repeat(SUGGEST_MAX_TEXT_CHARS + 50)).length, SUGGEST_MAX_TEXT_CHARS)
})

test('normalizeSuggestions 归一到共用展示模型：过滤非法项、去重并截断 3 条', () => {
  const raw = [
    { id: 'writer', displayName: { zh: '写作专家' }, profession: { zh: '写作' }, avatarUrl: '/a' },
    { id: 'writer', displayName: { zh: '重复' } },
    null,
    'not-object',
    { id: 42 },
    { id: 'reviewer' },
    { id: 'editor' },
    { id: 'fourth' },
  ]
  const rows = normalizeSuggestions(raw)
  assert.deepEqual(rows.map((row) => row.id), ['writer', 'reviewer', 'editor'])
  assert.deepEqual(rows[0], {
    id: 'writer',
    name: '写作专家',
    description: '写作',
    reason: '',
    avatarUrl: '/a',
  })
  assert.deepEqual(rows[1], {
    id: 'reviewer',
    name: 'reviewer',
    description: '',
    reason: '',
    avatarUrl: '',
  })
})

test('normalizeSuggestions 对非数组响应保持安全', () => {
  assert.deepEqual(normalizeSuggestions(null), [])
  assert.deepEqual(normalizeSuggestions({ experts: [] }), [])
  assert.deepEqual(
    normalizeSuggestions([{ id: 'writer' }]).map((row) => row.id),
    ['writer'],
  )
})
