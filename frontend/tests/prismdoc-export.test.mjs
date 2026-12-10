import test from 'node:test'
import assert from 'node:assert/strict'
import path from 'node:path'
import { createRequire } from 'node:module'
import { fileURLToPath } from 'node:url'
import { build } from 'esbuild'

const frontendRoot = fileURLToPath(new URL('../', import.meta.url))
const require = createRequire(import.meta.url)

async function load(entry) {
  const result = await build({
    absWorkingDir: frontendRoot,
    entryPoints: [path.join(frontendRoot, entry)],
    bundle: true,
    write: false,
    platform: 'node',
    format: 'cjs',
    target: 'node18',
    external: ['react', 'react/jsx-runtime', 'lucide-react'],
  })
  const loaded = { exports: {} }
  new Function('require', 'module', 'exports', result.outputFiles[0].text)(
    require, loaded, loaded.exports,
  )
  return loaded.exports
}

test('parseExportDegraded 读取多代码并忽略空响应头', async () => {
  const { parseExportDegraded } = await load('src/lib/chat/prismDocApi.ts')
  assert.deepEqual(parseExportDegraded('image, table_layout'), ['image', 'table_layout'])
  assert.deepEqual(parseExportDegraded(''), [])
  assert.deepEqual(parseExportDegraded(null), [])
})

test('导出状态有降级时可见，无降级时不打扰', async () => {
  const { exportStatusText } = await load('src/lib/chat/prismDocState.ts')
  assert.equal(exportStatusText('done', []), '已导出')
  const degraded = exportStatusText('done', ['image', 'table_layout'])
  assert.match(degraded, /图片已替换为文字占位/)
  assert.match(degraded, /表格文字已保留/)
  assert.equal(exportStatusText('running', []), '导出中…')
  assert.equal(exportStatusText('error', []), null)
})

test('exportDocument 返回 Blob 与响应头中的降级代码', async () => {
  const { exportDocument } = await load('src/lib/chat/prismDocApi.ts')
  const originalFetch = globalThis.fetch
  let requestUrl = ''
  let requestBody = null
  globalThis.fetch = async (url, options) => {
    requestUrl = String(url)
    requestBody = JSON.parse(options.body)
    return new Response('docx-bytes', {
      status: 200,
      headers: { 'X-PrismDoc-Export-Degraded': 'image' },
    })
  }
  try {
    const result = await exportDocument('token', 'session', 'doc')
    assert.match(requestUrl, /\/api\/sessions\/session\/documents\/doc\/export$/)
    assert.deepEqual(requestBody, { format: 'docx', theme: 'light' })
    assert.equal(await result.blob.text(), 'docx-bytes')
    assert.deepEqual(result.degraded, ['image'])
  } finally {
    globalThis.fetch = originalFetch
  }
})
