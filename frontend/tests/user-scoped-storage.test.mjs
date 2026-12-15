import assert from 'node:assert/strict'
import test from 'node:test'
import { build } from 'esbuild'

async function loadTs(relativePath, loaders = {}) {
  const entry = new URL(relativePath, import.meta.url)
  const result = await build({
    entryPoints: [entry.pathname],
    bundle: true,
    write: false,
    platform: 'node',
    format: 'esm',
    loader: { '.png': 'dataurl', '.svg': 'dataurl', '.jpg': 'dataurl', ...loaders },
  })
  return import(`data:text/javascript;base64,${Buffer.from(result.outputFiles[0].text).toString('base64')}`)
}

const storage = new Map()
globalThis.window = {
  atob: globalThis.atob,
  localStorage: {
    getItem: (key) => storage.get(key) ?? null,
    setItem: (key, value) => storage.set(key, String(value)),
    removeItem: (key) => storage.delete(key),
  },
}
globalThis.localStorage = globalThis.window.localStorage

const {
  makeSubmitRecord,
  readHistory,
  readReviewer,
  saveSubmitRecord,
  writeReviewer,
} = await loadTs('../subpackages/legal/src/lib/contractReviewText.ts')
const { getAuthUserId } = await loadTs('../src/lib/system-adapter.ts')
const { userScopedStorageKey } = await loadTs('../src/lib/userScope.ts')

function record(fileName = '合同.pdf') {
  return {
    ...makeSubmitRecord({
      stance: 'neutral', strictness: 'normal', contractType: '', reviewer: '张律师',
    }, fileName, { sessionId: 'session-a', workspaceId: 'default' }),
  }
}

test('合同历史按用户隔离，切换账号看不到对方记录', () => {
  storage.clear()
  saveSubmitRecord('alice', record('alice.pdf'))
  assert.equal(readHistory('alice').length, 1)
  assert.deepEqual(readHistory('bob'), [])
  assert.deepEqual(readHistory(null), [])
  assert.ok([...storage.keys()].every((key) => key.endsWith('.alice')))
  assert.ok(storage.has('prismclaw.legal.contract_review.history.alice'))
})

test('审阅人输入按用户隔离，未登录身份不读写', () => {
  storage.clear()
  writeReviewer('alice', '张律师')
  writeReviewer('bob', '李律师')
  assert.equal(readReviewer('alice'), '张律师')
  assert.equal(readReviewer('bob'), '李律师')
  assert.equal(readReviewer(null), '')
  writeReviewer(null, '不应保存')
  assert.ok(![...storage.values()].includes('不应保存'))
})

test('核心会话与未读缓存使用独立账号键，旧共享键不再作为读取来源', () => {
  assert.equal(
    userScopedStorageKey('prismclaw:unread', 'alice'),
    'prismclaw:unread:user:alice',
  )
  assert.equal(
    userScopedStorageKey('prismclaw-active-conv', 'a@example.com'),
    'prismclaw-active-conv:user:a%40example.com',
  )
  storage.set('prismclaw:unread', JSON.stringify(['legacy-session']))
  storage.set(userScopedStorageKey('prismclaw:unread', 'alice'), JSON.stringify(['alice-session']))
  const raw = storage.get(userScopedStorageKey('prismclaw:unread', 'alice'))
  assert.deepEqual(JSON.parse(raw), ['alice-session'])
  assert.notEqual(raw, JSON.stringify(['legacy-session']))
})

test('会话与未读 store 在账号切换时清空内存，不把旧 ID 写入新账号', async () => {
  storage.clear()
  storage.set('prismclaw.auth', JSON.stringify({ token: 'x', userId: 'alice' }))
  const sessionMod = await loadTs('../src/stores/session.ts')
  const chatMod = await loadTs('../src/stores/chat.ts')
  sessionMod.useSessionStore.getState().setActiveConvId('alice-conv')
  sessionMod.useSessionStore.getState().setConversations([{
    id: 'alice-conv', title: 'Alice 私密合同', updatedAt: 1, active: true,
  }])
  chatMod.useChatStore.getState().markConvAsUnread('alice-conv')
  assert.equal(sessionMod.useSessionStore.getState().activeConvId, 'alice-conv')
  assert.ok(chatMod.useChatStore.getState().unreadConvIds.has('alice-conv'))

  sessionMod.useSessionStore.getState().resetForUserChange()
  chatMod.useChatStore.getState().resetForUserChange()
  assert.equal(sessionMod.useSessionStore.getState().activeConvId, null)
  assert.deepEqual(sessionMod.useSessionStore.getState().conversations, [])
  assert.deepEqual([...chatMod.useChatStore.getState().unreadConvIds], [])
  assert.equal(storage.has('prismclaw-active-conv'), false)
})

test('身份优先使用 userId，旧缓存缺少 userId 时从 JWT sub 恢复', () => {
  const header = Buffer.from(JSON.stringify({ alg: 'HS256', typ: 'JWT' })).toString('base64url')
  const payload = Buffer.from(JSON.stringify({ sub: 'jwt-user' })).toString('base64url')
  const token = `${header}.${payload}.signature`
  storage.set('prismclaw.auth', JSON.stringify({ token, userId: 'cached-user' }))
  assert.equal(getAuthUserId(), 'cached-user')
  storage.set('prismclaw.auth', JSON.stringify({ token }))
  assert.equal(getAuthUserId(), 'jwt-user')
  storage.set('prismclaw.auth', JSON.stringify({ token: 'not-a-jwt' }))
  assert.equal(getAuthUserId(), null)
})
