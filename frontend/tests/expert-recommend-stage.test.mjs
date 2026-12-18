import assert from 'node:assert/strict'
import { test } from 'node:test'
import { build } from 'esbuild'
import { pathToFileURL } from 'node:url'
import path from 'node:path'
import os from 'node:os'
import fs from 'node:fs/promises'

const root = path.resolve(import.meta.dirname, '..')
const outdir = await fs.mkdtemp(path.join(os.tmpdir(), 'pc-expert-stage-test-'))
const outfile = path.join(outdir, 'store.mjs')
await build({
  entryPoints: [path.join(root, 'src/stores/chat.ts')],
  bundle: true,
  format: 'esm',
  platform: 'node',
  outfile,
  logLevel: 'silent',
})
const { useChatStore } = await import(pathToFileURL(outfile).href)

const DRAFT_KEY = '__draft__'

function seedConv(convId) {
  useChatStore.getState().setMessages(
    convId,
    [{ id: 'u1', role: 'user', content: '帮我审这份合同', timestamp: 0 }],
    { settledSeq: 1 },
  )
}

function recommend(convId, toolCallId, packages = ['writer']) {
  useChatStore.getState().setExpertRecommend(convId, {
    toolCallId,
    candidates: packages.map((pkg) => ({ package: pkg, name: pkg })),
  })
}

function read(convId) {
  const conv = useChatStore.getState().convStates[convId]
  return {
    recommend: conv?.expertRecommend ?? null,
    hint: conv?.expertHint ?? null,
  }
}

function hint(id, extra = {}) {
  return { id, name: id, description: '', reason: '', avatarUrl: '', ...extra }
}

test('WS 推荐入 store 处于卡片态并起 30s 降级计时，旧弱条被覆盖清空', () => {
  seedConv('stage-card')
  useChatStore.getState().setExpertHint('stage-card', [hint('old')])
  const before = Date.now()
  recommend('stage-card', 'call-1')
  const after = Date.now()
  const { recommend: rec, hint: weak } = read('stage-card')
  assert.equal(rec.toolCallId, 'call-1')
  assert.ok(rec.downgradeAt >= before + 30000 && rec.downgradeAt <= after + 30000)
  assert.equal(weak, null)
})

test('30s 到点降级：卡片清空、归一后的候选写入弱条（头像留空待渲染层回填）', () => {
  seedConv('stage-hint')
  recommend('stage-hint', 'call-1', ['writer', 'writer', 'reviewer'])
  useChatStore.getState().downgradeExpertRecommend('stage-hint', 'call-1')
  const { recommend: rec, hint: weak } = read('stage-hint')
  assert.equal(rec, null)
  assert.deepEqual(weak, [
    { id: 'writer', name: 'writer', description: '', reason: '', avatarUrl: '' },
    { id: 'reviewer', name: 'reviewer', description: '', reason: '', avatarUrl: '' },
  ])
  // 已降级后再收到同 id 的重复计时信号保持幂等
  const snapshot = weak
  useChatStore.getState().downgradeExpertRecommend('stage-hint', 'call-1')
  assert.equal(read('stage-hint').recommend, null)
  assert.equal(read('stage-hint').hint, snapshot)
})

test('旧卡的降级信号不降级新卡；后到 WS 推荐覆盖弱条并回到卡片态重新计时', () => {
  seedConv('stage-replace')
  recommend('stage-replace', 'call-old')
  recommend('stage-replace', 'call-new', ['reviewer'])
  useChatStore.getState().downgradeExpertRecommend('stage-replace', 'call-old')
  let { recommend: rec, hint: weak } = read('stage-replace')
  assert.equal(rec.toolCallId, 'call-new')
  assert.equal(weak, null)

  useChatStore.getState().downgradeExpertRecommend('stage-replace', 'call-new')
  assert.equal(read('stage-replace').recommend, null)
  assert.equal(read('stage-replace').hint[0].id, 'reviewer')

  // 弱条在场时来新 WS 推荐 → 卡片重新出现、弱条让位、重新计时
  const before = Date.now()
  recommend('stage-replace', 'call-newer', ['editor'])
  rec = read('stage-replace').recommend
  assert.equal(rec.toolCallId, 'call-newer')
  assert.ok(rec.downgradeAt >= before + 30000)
  assert.equal(read('stage-replace').hint, null)
})

test('弱条不自动消失：轮次收尾 / 下一轮开始 / 新卡降级前都不清', () => {
  seedConv('stage-life')
  recommend('stage-life', 'call-1')
  useChatStore.getState().downgradeExpertRecommend('stage-life', 'call-1')
  const first = read('stage-life').hint
  assert.equal(first[0].id, 'writer')

  // 轮次收尾
  useChatStore.getState().clearLive('stage-life')
  assert.deepEqual(read('stage-life').hint, first)

  // 下一轮开始（chat.start / 队列接续）
  useChatStore.getState().resetExecutionState('stage-life')
  assert.deepEqual(read('stage-life').hint, first)
  assert.equal(read('stage-life').recommend, null)

  // 卡片在场时也不会被新轮次开始清掉
  useChatStore.getState().clearLive('stage-life')
  recommend('stage-life', 'call-2', ['reviewer'])
  useChatStore.getState().initStreaming('stage-life')
  assert.equal(read('stage-life').recommend.toolCallId, 'call-2')
  assert.equal(read('stage-life').hint, null)

  useChatStore.getState().downgradeExpertRecommend('stage-life', 'call-2')
  assert.equal(read('stage-life').hint[0].id, 'reviewer')
})

test('输入期推荐写弱条：非空覆盖旧值、草稿会话键可用、空结果不写', () => {
  // landing 草稿会话未 seed：ensureConv 建槽
  useChatStore.getState().setExpertHint(DRAFT_KEY, [hint('alpha', { description: '来自输入期' })])
  assert.equal(read(DRAFT_KEY).hint[0].id, 'alpha')
  assert.equal(read(DRAFT_KEY).recommend, null)

  // 下一次推荐更新覆盖旧值
  useChatStore.getState().setExpertHint(DRAFT_KEY, [hint('beta')])
  assert.deepEqual(read(DRAFT_KEY).hint.map((c) => c.id), ['beta'])

  // 空数组等价清空（hook 层空结果不会调用，这里锁 action 语义）
  useChatStore.getState().setExpertHint(DRAFT_KEY, [])
  assert.equal(read(DRAFT_KEY).hint, null)
})

test('dismissExpertRecommend 是唯一清除出口：卡片与弱条一起清', () => {
  seedConv('stage-clear')
  recommend('stage-clear', 'call-1')
  useChatStore.getState().dismissExpertRecommend('stage-clear')
  assert.equal(read('stage-clear').recommend, null)
  assert.equal(read('stage-clear').hint, null)

  // 只清弱条同样生效
  useChatStore.getState().setExpertHint('stage-clear', [hint('alpha')])
  useChatStore.getState().dismissExpertRecommend('stage-clear')
  assert.equal(read('stage-clear').hint, null)

  // 重复关闭 / 未知会话安全
  assert.doesNotThrow(() => {
    useChatStore.getState().dismissExpertRecommend('stage-clear')
    useChatStore.getState().dismissExpertRecommend('missing-conv')
    useChatStore.getState().setExpertRecommend('missing-conv', {
      toolCallId: 'call-x',
      candidates: [],
    })
  })
  assert.equal(read('missing-conv').recommend, null)
})
