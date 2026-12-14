import test from 'node:test'
import assert from 'node:assert/strict'
import path from 'node:path'
import { createRequire } from 'node:module'
import { fileURLToPath } from 'node:url'
import { build } from 'esbuild'

const frontendRoot = fileURLToPath(new URL('../', import.meta.url))

async function loadModule(entry) {
  const result = await build({
    absWorkingDir: frontendRoot,
    entryPoints: [path.join(frontendRoot, entry)],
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

async function loadWarnings() {
  return loadModule('src/lib/chat/exportWarnings.ts')
}

test('自动导出警告只接受固定代码和格式', async () => {
  const { normalizeExportWarnings } = await loadWarnings()
  assert.deepEqual(normalizeExportWarnings([
    { code: 'auto_export_failed', format: 'pdf' },
    { code: 'auto_export_failed', format: 'docx' },
    { code: 'auto_export_failed', format: 'exe' },
    { code: 'other', format: 'pdf' },
    null,
  ]), [
    { code: 'auto_export_failed', format: 'pdf' },
    { code: 'auto_export_failed', format: 'docx' },
  ])
  assert.deepEqual(normalizeExportWarnings(null), [])
})

test('实时 outbox 区分字段缺省与显式空快照', async () => {
  const { outputFilesMetadataPatch } = await loadWarnings()
  assert.equal(outputFilesMetadataPatch({ message_id: 'a1' }), null)
  assert.deepEqual(
    outputFilesMetadataPatch({ files: [], export_warnings: [] }),
    { outputFiles: [], exportWarnings: [] },
  )
  assert.deepEqual(
    outputFilesMetadataPatch({ export_warnings: [{ code: 'auto_export_failed', format: 'pdf' }] }),
    { exportWarnings: [{ code: 'auto_export_failed', format: 'pdf' }] },
  )
})

test('警告文案说明原稿保留和 PDF 的后续路径', async () => {
  const { exportWarningText } = await loadWarnings()
  const pdf = exportWarningText({ code: 'auto_export_failed', format: 'pdf' })
  assert.match(pdf, /PDF 自动导出失败/)
  assert.match(pdf, /原始文稿已保留/)
  assert.match(pdf, /Word 中另存为 PDF/)
  const docx = exportWarningText({ code: 'auto_export_failed', format: 'docx' })
  assert.match(docx, /DOCX 自动导出失败/)
  assert.doesNotMatch(docx, /另存为 PDF/)
})

test('DOCX 排版失败使用独立中文提示且不携带路径', async () => {
  const { normalizeExportWarnings, exportWarningText } = await loadWarnings()
  const warnings = normalizeExportWarnings([
    { code: 'docx_style_failed', format: 'docx' },
    { code: 'docx_style_failed', format: '../../secret.docx', message: '/private/tmp' },
    { code: 'docx_style_failed' },
  ])
  assert.deepEqual(warnings, [
    { code: 'docx_style_failed', format: 'docx' },
  ])
  const text = exportWarningText(warnings[0])
  assert.match(text, /内容已保留/)
  assert.match(text, /自动排版未完成/)
  assert.doesNotMatch(text, /private|secret|Traceback/)
})

test('历史空数组清除旧警告，字段缺省保留实时旁路元数据', async () => {
  const { mapHistoryEntries } = await loadModule('src/hooks/chat/useSessionLoader.ts')
  const [snapshot, missing] = mapHistoryEntries([
    {
      id: 'snapshot', role: 'assistant', content: '完成', timestamp: null,
      output_files: [], export_warnings: [],
    },
    { id: 'missing', role: 'assistant', content: '完成', timestamp: null },
  ])
  assert.deepEqual(snapshot.metadata.outputFiles, [])
  assert.deepEqual(snapshot.metadata.exportWarnings, [])
  assert.equal(Object.hasOwn(missing.metadata, 'outputFiles'), false)
  assert.equal(Object.hasOwn(missing.metadata, 'exportWarnings'), false)
})

test('空正文但有交付物或导出警告的历史消息不会被水合丢弃', async () => {
  const { mapHistoryEntries } = await loadModule('src/hooks/chat/useSessionLoader.ts')
  const messages = mapHistoryEntries([
    {
      id: 'warning-only', role: 'assistant', content: '', timestamp: null,
      output_files: [], export_warnings: [{ code: 'auto_export_failed', format: 'pdf' }],
    },
    {
      id: 'file-only', role: 'assistant', content: [], timestamp: null,
      output_files: ['sessions/s1/outbox/a.pdoc'],
    },
    { id: 'empty', role: 'assistant', content: '', timestamp: null },
  ])
  assert.deepEqual(messages.map(message => message.id), ['warning-only', 'file-only'])
  assert.equal(messages[0].metadata.exportWarnings[0].format, 'pdf')
  assert.deepEqual(messages[1].metadata.outputFiles, ['sessions/s1/outbox/a.pdoc'])
})
