import test from 'node:test'
import assert from 'node:assert/strict'
import path from 'node:path'
import { createRequire } from 'node:module'
import { fileURLToPath } from 'node:url'
import { build } from 'esbuild'

const frontendRoot = fileURLToPath(new URL('../', import.meta.url))

async function loadReducer() {
  const result = await build({
    absWorkingDir: frontendRoot,
    entryPoints: [path.join(frontendRoot, 'src/lib/chat/prismDocState.ts')],
    bundle: true,
    write: false,
    platform: 'node',
    format: 'cjs',
    target: 'node18',
  })
  const loaded = { exports: {} }
  new Function('require', 'module', 'exports', result.outputFiles[0].text)(
    createRequire(import.meta.url),
    loaded,
    loaded.exports,
  )
  return loaded.exports
}

test('documentReducer 拒绝过期世代的 loadError', async () => {
  const { documentReducer } = await loadReducer()
  const opened = documentReducer({ view: 'none' }, { type: 'open', docId: 'doc-a' })
  assert.equal(opened.token, 1)

  const stale = documentReducer(opened, {
    type: 'loadError', docId: 'doc-a', message: '旧请求失败', token: 0,
  })
  assert.equal(stale, opened)

  const current = documentReducer(opened, {
    type: 'loadError', docId: 'doc-a', message: '当前请求失败', token: 1,
  })
  assert.equal(current.load, 'error')
  assert.equal(current.error, '当前请求失败')

  const switched = documentReducer(opened, { type: 'open', docId: 'doc-b' })
  const previousDoc = documentReducer(switched, {
    type: 'loadError', docId: 'doc-a', message: '上一文档失败', token: 1,
  })
  assert.equal(previousDoc, switched)
})
