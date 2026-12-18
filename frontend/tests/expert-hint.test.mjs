import assert from 'node:assert/strict'
import test from 'node:test'
import { build } from 'esbuild'

const entry = new URL('../src/lib/chat/expertHint.ts', import.meta.url)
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
  EXPERT_CARD_DWELL_MS,
  HINT_MAX_CANDIDATES,
  mergeHintCandidates,
  normalizeRecommendations,
  withHintAvatars,
} = mod

function candidate(id, extra = {}) {
  return {
    id,
    name: id,
    description: '',
    reason: '',
    avatarUrl: '',
    ...extra,
  }
}

test('推荐卡片停留 30s 后降级，弱推荐条候选上限 3 个', () => {
  assert.equal(EXPERT_CARD_DWELL_MS, 30000)
  assert.equal(HINT_MAX_CANDIDATES, 3)
})

test('normalizeRecommendations 归一 WS 候选（头像留空），丢弃重复/非法项并截断 3 条', () => {
  const candidates = [
    { package: 'writer', name: '写作专家', description: '写文档', reason: '需要长文写作' },
    { package: 'writer', name: '重复' },
    { package: '', name: '无 id' },
    { package: 'reviewer', description: '审合同' },
    { package: 'editor' },
    { package: 'fourth' },
  ]
  const rows = normalizeRecommendations(candidates)
  assert.deepEqual(rows.map((row) => row.id), ['writer', 'reviewer', 'editor'])
  assert.deepEqual(rows[0], {
    id: 'writer',
    name: '写作专家',
    description: '写文档',
    reason: '需要长文写作',
    avatarUrl: '',
  })
  assert.deepEqual(rows[1], {
    id: 'reviewer',
    name: 'reviewer',
    description: '审合同',
    reason: '',
    avatarUrl: '',
  })
})

test('withHintAvatars 只回填缺失头像，已带的自有头像不被目录覆盖', () => {
  const rows = [
    candidate('writer', { avatarUrl: '/api/experts/writer/avatar?v=9' }),
    candidate('reviewer'),
    candidate('editor'),
  ]
  const withAvatars = withHintAvatars(rows, {
    writer: '/api/experts/writer/avatar?v=1',
    reviewer: '/api/experts/reviewer/avatar?v=2',
  })
  assert.deepEqual(
    withAvatars.map((row) => row.avatarUrl),
    ['/api/experts/writer/avatar?v=9', '/api/experts/reviewer/avatar?v=2', ''],
  )
  // 不修改入参
  assert.equal(rows[1].avatarUrl, '')
})

test('mergeHintCandidates 按来源顺序去重并截断 3 条；已选专家时整条消失', () => {
  const suggest = [candidate('alpha', { description: '来自输入期' }), candidate('beta')]
  const downgraded = [
    candidate('beta', { description: '来自卡片降级' }),
    candidate('gamma'),
    candidate('delta'),
  ]
  const merged = mergeHintCandidates(null, suggest, downgraded)
  assert.deepEqual(merged.map((row) => row.id), ['alpha', 'beta', 'gamma'])
  assert.equal(merged[0].description, '来自输入期')
  assert.equal(merged[1].description, '')
  // 已选专家 → 推荐目的已达成，卡片/弱条候选一律为空（即使候选里还有别的专家）
  assert.deepEqual(mergeHintCandidates('selected', suggest, downgraded), [])
  assert.deepEqual(mergeHintCandidates(null), [])
  assert.deepEqual(mergeHintCandidates(null, [], []), [])
})
