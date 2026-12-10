import assert from 'node:assert/strict'
import { test } from 'node:test'
import { build } from 'esbuild'
import { pathToFileURL } from 'node:url'
import path from 'node:path'
import os from 'node:os'
import fs from 'node:fs/promises'

const root = path.resolve(import.meta.dirname, '..')

async function loadTs(entry) {
  const outdir = await fs.mkdtemp(path.join(os.tmpdir(), 'pc-delivery-test-'))
  const outfile = path.join(outdir, 'bundle.mjs')
  await build({
    entryPoints: [path.join(root, entry)],
    bundle: true,
    format: 'esm',
    platform: 'node',
    outfile,
    logLevel: 'silent',
  })
  return import(pathToFileURL(outfile).href)
}

test('PC history maps turnOrder, system fallback and persistent deliveryError', async () => {
  const { mapHistoryEntries } = await loadTs('src/hooks/chat/useSessionLoader.ts')
  const messages = mapHistoryEntries([
    { id: 'u1', role: 'user', content: '生成文件', seq: 1, turn_order: 0 },
    {
      id: 'a1',
      role: 'assistant',
      content: '',
      seq: 20,
      turn_order: 0,
      delivery_error: { decision_id: 'd1', message: '缺少产物' },
    },
    {
      id: 'delivery_failure:d2',
      role: 'system',
      content: '另一轮失败',
      seq: 30,
      turn_order: 2,
    },
  ])

  assert.equal(messages[1].turnOrder, 0)
  assert.deepEqual(messages[1].metadata.deliveryError, {
    decisionId: 'd1',
    message: '缺少产物',
  })
  assert.equal(messages[2].role, 'system')
  assert.equal(messages[2].content, '另一轮失败')
})

test('PC display order uses turnOrder instead of review seq', async () => {
  const { sortMessagesForDisplay } = await loadTs('src/lib/chat/messageOrder.ts')
  const ordered = sortMessagesForDisplay([
    { id: 'old-assistant', seq: 999, turnOrder: 0 },
    { id: 'new-user', seq: 3, turnOrder: 2 },
    { id: 'new-assistant', seq: 4, turnOrder: 2 },
  ])
  assert.deepEqual(ordered.map((m) => m.id), ['old-assistant', 'new-user', 'new-assistant'])
})

test('settled projection removes only matching temporary delivery error', async () => {
  const { removeSettledDeliveryErrors } = await loadTs('src/lib/chat/messageOrder.ts')
  const current = [
    { id: 'err-d1', role: 'error', turnOrder: 0, metadata: { deliveryError: { decisionId: 'd1' } } },
    { id: 'err-d2', role: 'error', turnOrder: 2, metadata: { deliveryError: { decisionId: 'd2' } } },
    { id: 'err-local', role: 'error' },
  ]
  const settled = [
    { id: 'a1', role: 'assistant', turnOrder: 0, metadata: { deliveryError: { decisionId: 'd1' } } },
    { id: 'a2', role: 'assistant', turnOrder: 2, metadata: { deliveryError: null } },
  ]
  assert.deepEqual(removeSettledDeliveryErrors(current, settled).map((m) => m.id), [
    'err-local',
  ])
})

test('system authoritative item and tombstone remove matching temporary error', async () => {
  const { removeSettledDeliveryErrors } = await loadTs('src/lib/chat/messageOrder.ts')
  const current = [
    { id: 'delivery_error:d1', role: 'error', metadata: { deliveryError: { decisionId: 'd1' } } },
    { id: 'delivery_error:d2', role: 'error', turnOrder: 2, metadata: { deliveryError: { decisionId: 'd2' } } },
  ]
  const system = [{ id: 'delivery_failure:d1', role: 'system' }]
  assert.deepEqual(removeSettledDeliveryErrors(current, system).map((m) => m.id), [
    'delivery_error:d2',
  ])
  const tombstone = [{ id: 'delivery_failure:d2', role: 'system', projectionTombstone: true }]
  assert.deepEqual(removeSettledDeliveryErrors(current, tombstone).map((m) => m.id), [
    'delivery_error:d1',
  ])
  const userOnly = [{ id: 'u2', role: 'user', turnOrder: 2 }]
  assert.deepEqual(removeSettledDeliveryErrors(current, userOnly).map((m) => m.id), [
    'delivery_error:d1',
  ])
})
