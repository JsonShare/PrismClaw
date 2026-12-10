import assert from 'node:assert/strict'
import { test } from 'node:test'
import { build } from 'esbuild'
import { pathToFileURL } from 'node:url'
import path from 'node:path'
import os from 'node:os'
import fs from 'node:fs/promises'

const root = path.resolve(import.meta.dirname, '..')

async function loadTs(entry) {
  const outdir = await fs.mkdtemp(path.join(os.tmpdir(), 'app-delivery-test-'))
  const outfile = path.join(outdir, 'bundle.mjs')
  await build({
    entryPoints: [path.join(root, entry)],
    bundle: true,
    format: 'esm',
    platform: 'node',
    outfile,
    logLevel: 'silent',
    plugins: [{
      name: 'taro-stub',
      setup(build) {
        build.onResolve({ filter: /^@tarojs\/taro$/ }, () => ({ path: 'taro', namespace: 'stub' }))
        build.onLoad({ filter: /.*/, namespace: 'stub' }, () => ({
          contents: `
            const data = globalThis.__mockMessages;
            export default {
              request: async () => ({ statusCode: 200, data }),
              getStorageSync: () => '',
            }
          `,
          loader: 'js',
        }))
      },
    }],
  })
  return import(pathToFileURL(outfile).href)
}

test('mobile maps seq/turnOrder/deliveryError and keeps system fallback', async () => {
  globalThis.__mockMessages = [
    { id: 'u1', role: 'user', content: '生成文件', seq: 1, turn_order: 0 },
    {
      id: 'a1', role: 'assistant', content: '', seq: 20, turn_order: 0,
      delivery_error: { decision_id: 'd1', message: '缺少产物' },
    },
    { id: 'delivery_failure:d2', role: 'system', content: '另一轮失败', seq: 30, turn_order: 2 },
  ]
  const { fetchMessages } = await loadTs('src/services/sessions.ts')

  const messages = await fetchMessages('s1')
  assert.equal(messages[1].turnOrder, 0)
  assert.equal(messages[1].seq, 20)
  assert.deepEqual(messages[1].metadata.deliveryError, { decisionId: 'd1', message: '缺少产物' })
  assert.equal(messages[2].role, 'system')
})

test('mobile ordering and temporary error dedupe match PC contract', async () => {
  const { sortMessagesForDisplay, removeSettledDeliveryErrors } = await loadTs('src/lib/chat/messageOrder.ts')
  const ordered = sortMessagesForDisplay([
    { id: 'old', seq: 999, turnOrder: 0 },
    { id: 'new', seq: 3, turnOrder: 2 },
  ])
  assert.deepEqual(ordered.map((m) => m.id), ['old', 'new'])

  const current = [
    { id: 'err-d1', role: 'error', turnOrder: 0, metadata: { deliveryError: { decisionId: 'd1' } } },
    { id: 'err-d2', role: 'error', turnOrder: 2, metadata: { deliveryError: { decisionId: 'd2' } } },
  ]
  const settled = [
    { id: 'a1', role: 'assistant', turnOrder: 0, metadata: { deliveryError: { decisionId: 'd1' } } },
    { id: 'a2', role: 'assistant', turnOrder: 2, metadata: { deliveryError: null } },
  ]
  assert.deepEqual(removeSettledDeliveryErrors(current, settled).map((m) => m.id), [])
})
