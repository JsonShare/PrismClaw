import assert from 'node:assert/strict'
import { test } from 'node:test'
import { build } from 'esbuild'
import { pathToFileURL } from 'node:url'
import path from 'node:path'
import os from 'node:os'
import fs from 'node:fs/promises'

const root = path.resolve(import.meta.dirname, '..')
const outdir = await fs.mkdtemp(path.join(os.tmpdir(), 'pc-store-test-'))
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

function message(id, extra = {}) {
  return { id, role: 'assistant', content: '', timestamp: 0, ...extra }
}

test('tombstone removal rebuilds indexes and applies later assistant update', () => {
  const store = useChatStore.getState()
  store.setMessages('c1', [
    message('u1', { role: 'user', turnOrder: 0 }),
    message('delivery_failure:r1', { role: 'system', turnOrder: 0, seq: 10 }),
    message('u2', { role: 'user', turnOrder: 2, seq: 11 }),
    message('a2', { turnOrder: 2, seq: 12 }),
  ], { settledSeq: 12 })

  assert.doesNotThrow(() => {
    useChatStore.getState().applySettledMessages('c1', [
      message('delivery_failure:r1', {
        role: 'system', turnOrder: 0, seq: 20, projectionTombstone: true,
      }),
      message('a2', { turnOrder: 2, seq: 20, content: '已修复', metadata: { deliveryError: null } }),
    ], 20)
  })

  const conv = useChatStore.getState().convStates.c1
  assert.equal(conv.settledSeq, 20)
  assert.equal(conv.messages.some((m) => m.id === 'delivery_failure:r1'), false)
  assert.equal(conv.messages.find((m) => m.id === 'a2')?.content, '已修复')
})

test('settled output snapshot clears stale warnings without erasing absent metadata', () => {
  const store = useChatStore.getState()
  store.setMessages('c3', [
    message('a1', {
      seq: 10,
      metadata: {
        outputFiles: ['old.pdoc'],
        exportWarnings: [{ code: 'auto_export_failed', format: 'pdf' }],
        referenceSources: [{ title: '保留来源' }],
      },
    }),
    message('a2', {
      seq: 10,
      metadata: { exportWarnings: [{ code: 'auto_export_failed', format: 'docx' }] },
    }),
  ], { settledSeq: 10 })

  useChatStore.getState().applySettledMessages('c3', [
    message('a1', {
      seq: 20,
      metadata: { outputFiles: [], exportWarnings: [] },
    }),
    message('a2', { seq: 20, content: '无 output_files 快照' }),
  ], 20)

  const byId = new Map(useChatStore.getState().convStates.c3.messages.map((m) => [m.id, m]))
  assert.deepEqual(byId.get('a1').metadata.outputFiles, [])
  assert.deepEqual(byId.get('a1').metadata.exportWarnings, [])
  assert.deepEqual(byId.get('a1').metadata.referenceSources, [{ title: '保留来源' }])
  assert.deepEqual(byId.get('a2').metadata.exportWarnings, [
    { code: 'auto_export_failed', format: 'docx' },
  ])
})

test('new system failure replaces previous decision in same turn', () => {
  const store = useChatStore.getState()
  store.setMessages('c2', [
    message('u1', { role: 'user', turnOrder: 0 }),
    message('delivery_failure:r1', { role: 'system', turnOrder: 0, seq: 10 }),
  ], { settledSeq: 10 })
  useChatStore.getState().applySettledMessages('c2', [
    message('delivery_failure:r2', { role: 'system', turnOrder: 0, seq: 20 }),
  ], 20)
  const systems = useChatStore.getState().convStates.c2.messages
    .filter((m) => m.id.startsWith('delivery_failure:'))
  assert.deepEqual(systems.map((m) => m.id), ['delivery_failure:r2'])
})
