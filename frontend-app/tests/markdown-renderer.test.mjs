import test from 'node:test'
import assert from 'node:assert/strict'
import path from 'node:path'
import { createRequire } from 'node:module'
import { fileURLToPath } from 'node:url'
import { build } from 'esbuild'

const appRoot = fileURLToPath(new URL('../', import.meta.url))

async function compileRenderer() {
  const result = await build({
    absWorkingDir: appRoot,
    stdin: {
      contents: `
        import React from 'react'
        import { renderToStaticMarkup } from 'react-dom/server'
        import { MarkdownText } from ${JSON.stringify(path.join(appRoot, 'src/components/MarkdownText/index.tsx'))}
        import { StreamingMarkdown } from ${JSON.stringify(path.join(appRoot, 'src/components/StreamingMarkdown/index.tsx'))}
        export const render = (text, streaming = false) => renderToStaticMarkup(React.createElement(MarkdownText, { text, streaming }))
        export const renderStreaming = (text) => renderToStaticMarkup(React.createElement(StreamingMarkdown, { text }))
      `,
      resolveDir: appRoot,
      loader: 'tsx',
    },
    bundle: true,
    write: false,
    platform: 'node',
    format: 'cjs',
    target: 'node18',
    external: ['react', 'react-dom/server', 'react/jsx-runtime'],
    plugins: [{
      name: 'taro-renderer-contract-stubs',
      setup(build) {
        build.onResolve({ filter: /^@tarojs\/(components|taro)$/ }, (args) => ({ path: args.path, namespace: 'taro-stub' }))
        build.onLoad({ filter: /.*/, namespace: 'taro-stub' }, (args) => ({
          loader: 'js',
          contents: args.path === '@tarojs/components' ? `
            import React from 'react'
            export const View = ({ children, onClick, ...props }) => React.createElement('div', { ...props, 'data-clickable': onClick ? 'true' : undefined }, children)
            export const Text = ({ children, onClick, ...props }) => React.createElement('span', { ...props, 'data-clickable': onClick ? 'true' : undefined }, children)
            export const Image = ({ src, className, 'aria-label': ariaLabel }) => React.createElement('img', { src, className, alt: ariaLabel })
          ` : `export default { setClipboardData() {}, showToast() {} }`,
        }))
        build.onResolve({ filter: /RichContent\// }, (args) => ({ path: args.path, namespace: 'rich-stub' }))
        build.onLoad({ filter: /.*/, namespace: 'rich-stub' }, (args) => {
          const math = args.path.endsWith('/MathText')
          const code = args.path.endsWith('/CodeBlock')
          const name = args.path.split('/').pop().toLowerCase()
          return {
            loader: 'js',
            contents: math ? `
              import React from 'react'
              export const InlineMath = ({ tex }) => React.createElement('span', { className: 'md-math-inline' }, '$' + tex + '$')
              export const BlockMath = ({ tex }) => React.createElement('div', { className: 'md-math-block' }, '$$' + tex + '$$')
            ` : `
              import React from 'react'
              export default function RichStub(props) {
                return ${code
                  ? `React.createElement('pre', { className: 'stub-code', 'data-lang': props.lang }, React.createElement('code', null, props.code))`
                  : `React.createElement('div', { 'data-rich': ${JSON.stringify(name)} }, props.code || '')`}
              }
            `,
          }
        })
      },
    }],
  })
  const loaded = { exports: {} }
  new Function('require', 'module', 'exports', result.outputFiles[0].text)(createRequire(import.meta.url), loaded, loaded.exports)
  return loaded.exports
}

async function compilePreviewBlock() {
  const result = await build({
    absWorkingDir: appRoot,
    stdin: {
      contents: `
        import React from 'react'
        import { renderToStaticMarkup } from 'react-dom/server'
        import PreviewBlock from ${JSON.stringify(path.join(appRoot, 'src/components/RichContent/PreviewBlock.tsx'))}
        export const render = (code, kind = 'pdf') => renderToStaticMarkup(React.createElement(PreviewBlock, { code, kind }))
      `,
      resolveDir: appRoot,
      loader: 'tsx',
    },
    bundle: true,
    write: false,
    platform: 'node',
    format: 'cjs',
    target: 'node18',
    external: ['react', 'react-dom/server', 'react/jsx-runtime'],
    plugins: [{
      name: 'preview-block-contract-stubs',
      setup(build) {
        build.onResolve({ filter: /^@tarojs\/(components|taro)$/ }, (args) => ({ path: args.path, namespace: 'preview-taro-stub' }))
        build.onLoad({ filter: /.*/, namespace: 'preview-taro-stub' }, (args) => ({
          loader: 'js',
          contents: args.path === '@tarojs/components' ? `
            import React from 'react'
            export const View = ({ children, onClick, ...props }) => {
              if (onClick) globalThis.__previewClick = onClick
              return React.createElement('div', props, children)
            }
            export const Text = ({ children, ...props }) => React.createElement('span', props, children)
            export const Image = ({ children, ...props }) => React.createElement('img', props, children)
          ` : `export default {
            setClipboardData({ data }) { globalThis.__copiedPreviewUrl = data; return Promise.resolve() },
            showToast({ title }) { globalThis.__previewToast = title; return Promise.resolve() },
            previewImage() { return Promise.resolve() },
          }`,
        }))
        build.onResolve({ filter: /(?:CodeBlock|Icon)$/ }, (args) => ({ path: args.path, namespace: 'preview-child-stub' }))
        build.onLoad({ filter: /.*/, namespace: 'preview-child-stub' }, () => ({
          loader: 'js',
          contents: `import React from 'react'; export default function Stub() { return React.createElement('span') }`,
        }))
      },
    }],
  })
  const loaded = { exports: {} }
  new Function('require', 'module', 'exports', result.outputFiles[0].text)(createRequire(import.meta.url), loaded, loaded.exports)
  return loaded.exports
}

const renderer = compileRenderer()
const previewRenderer = compilePreviewBlock()

test('移动端遵循 CommonMark 强调与无损字面降级', async () => {
  const { render } = await renderer
  for (const source of ['**结论：**中文', '2**3 = 8', '**.py', 'foo/**/bar', 'foo.__bar']) {
    const html = render(source)
    assert.ok(html.includes(source), `${source} → ${html}`)
    assert.ok(!html.includes('md-strong'))
  }
  const formatted = render('这是 **加粗**、*斜体* 与 ~~删除~~。')
  assert.match(formatted, /class="md-strong"/)
  assert.match(formatted, /class="md-em"/)
  assert.match(formatted, /class="md-delete"/)
  const raw = render('<b>safe</b>')
  assert.ok(raw.includes('&lt;b&gt;'))
  assert.ok(raw.includes('&lt;/b&gt;'))
  assert.ok(raw.includes('safe'))
  assert.ok(!raw.includes('<b>safe</b>'))
})

test('移动端保留 Setext 标题与真正的水平线语义', async () => {
  const { render } = await renderer
  const html = render('[标题]\n---')
  assert.ok(html.includes('md-heading md-h2'), html)
  assert.ok(html.includes('[标题]'), html)
  assert.ok(!html.includes('md-hr'), html)
  assert.ok(render('***').includes('md-hr'))
})

test('移动端递归渲染嵌套列表、起始编号与任务项', async () => {
  const { render } = await renderer
  const html = render('3. parent\n   - child **bold**\n   - sibling')
  assert.equal((html.match(/<div class="md-list">/g) || []).length, 2)
  assert.ok(html.includes('<span class="md-list-mark">3.</span>'))
  assert.ok(html.includes('child'))
  assert.ok(html.includes('md-strong'))
  assert.ok(render('- [x] done\n- [ ] todo').includes('☑'))
  assert.ok(render('- [x] done\n- [ ] todo').includes('☐'))
})

test('移动端保留图片、引用链接和未解析引用语义', async () => {
  const { render } = await renderer
  const html = render('[label][id]\n\n![diagram][image]\n\n[id]: https://example.com/a**b\n[image]: https://example.com/diagram.png')
  assert.ok(html.includes('class="md-link"'))
  assert.ok(html.includes('src="https://example.com/diagram.png"'))
  assert.ok(html.includes('alt="diagram"'))
  assert.ok(!html.includes('[label][id]'))
  assert.ok(!html.includes('![diagram][image]'))
  assert.ok(render('[missing][x]').includes('[missing][x]'))
})

test('移动端危险链接不绑定点击行为，合法链接保持可点击', async () => {
  const { render } = await renderer
  const safe = render('[direct](https://example.com)\n\n[reference][id]\n\n[id]: mailto:user@example.com')
  assert.equal((safe.match(/data-clickable="true"/g) || []).length, 2, safe)
  for (const source of [
    '[direct](javascript:alert(1))',
    '[reference][id]\n\n[id]: javascript:alert(1)',
    '[data](data:text/html,hello)',
    '[empty](<>)',
  ]) {
    const html = render(source)
    assert.ok(html.includes('class="md-link"'), html)
    assert.ok(!html.includes('data-clickable'), html)
  }
})

test('移动端 JSON 围栏保留为代码块而非越界预览', async () => {
  const { render } = await renderer
  const html = render('```json\n{"ok":true}\n```')
  assert.ok(html.includes('<pre class="stub-code" data-lang="json">'), html)
  assert.ok(html.includes('&quot;ok&quot;:true'), html)
  assert.ok(!html.includes('data-rich="previewblock"'), html)
  const streaming = render('```json\n{"ok":true}', true)
  assert.ok(streaming.includes('<pre class="stub-code" data-lang="json">'), streaming)
  assert.ok(!streaming.includes('正在生成内容'), streaming)
})

test('文件预览在 H5 隔离新窗口，在其他端复制链接', async () => {
  const { render } = await previewRenderer
  const source = '{"src":"https://example.com/a.pdf"}'
  const previousEnv = process.env.TARO_ENV
  const previousWindow = globalThis.window
  try {
    const calls = []
    globalThis.window = { open: (...args) => calls.push(args) }
    process.env.TARO_ENV = 'h5'
    const html = render(source)
    assert.ok(html.includes('打开'), html)
    globalThis.__previewClick()
    assert.deepEqual(calls, [['https://example.com/a.pdf', '_blank', 'noopener,noreferrer']])

    process.env.TARO_ENV = 'weapp'
    globalThis.__copiedPreviewUrl = ''
    const nativeHtml = render(source)
    assert.ok(nativeHtml.includes('复制链接'), nativeHtml)
    globalThis.__previewClick()
    assert.equal(globalThis.__copiedPreviewUrl, 'https://example.com/a.pdf')
    assert.equal(globalThis.__previewToast, '链接已复制')
  } finally {
    if (previousEnv === undefined) delete process.env.TARO_ENV
    else process.env.TARO_ENV = previousEnv
    if (previousWindow === undefined) delete globalThis.window
    else globalThis.window = previousWindow
    delete globalThis.__previewClick
    delete globalThis.__copiedPreviewUrl
    delete globalThis.__previewToast
  }
})

test('移动端不会把图片嵌进小程序 Text 容器', async () => {
  const { render } = await renderer
  const sources = [
    '[![linked](https://example.com/linked.png)](https://example.com)',
    '**![strong](https://example.com/strong.png)**',
    '# ![heading](https://example.com/heading.png)',
    '[![linked](https://example.com/linked.png)][id]\n\n[id]: <>',
    '[![linked][image]][id]\n\n[id]: <>\n\n[image]: https://example.com/linked.png',
  ]
  for (const source of sources) {
    const html = render(source)
    const tags = html.match(/<\/?(?:span|img)\b[^>]*>/g) || []
    let textDepth = 0
    for (const tag of tags) {
      if (tag.startsWith('</span')) textDepth -= 1
      else if (tag.startsWith('<span')) textDepth += 1
      else assert.equal(textDepth, 0, `${source} → ${html}`)
    }
    assert.equal(textDepth, 0, source)
    assert.ok(html.includes('<img'), source)
  }
})

test('移动端递归收集容器内引用定义', async () => {
  const { render } = await renderer
  const quote = render('[quote][ref]\n\n> [ref]: https://example.com/quote')
  assert.ok(quote.includes('class="md-link"'), quote)
  assert.ok(!quote.includes('[quote][ref]'), quote)
  assert.ok(!quote.includes('[ref]:'), quote)
  const list = render('[item][ref]\n\n- [ref]: https://example.com/item')
  assert.ok(list.includes('class="md-link"'), list)
  assert.ok(!list.includes('[item][ref]'), list)
  assert.ok(!list.includes('[ref]:'), list)
})

test('移动端保留合法空目标链接与图片语义', async () => {
  const { render } = await renderer
  for (const source of [
    '[**label**][id]\n\n[id]: <>',
    '[**label**][id]\n\n[id]: <>\n\n[id]: https://example.com/later',
  ]) {
    const html = render(source)
    assert.ok(html.includes('class="md-link"'), html)
    assert.ok(html.includes('class="md-strong"'), html)
    assert.ok(!html.includes('[**label**][id]'), html)
  }
  const directLink = render('[label](<>)')
  assert.ok(directLink.includes('class="md-link"'), directLink)
  for (const source of ['![alt][id]\n\n[id]: <>', '![alt](<>)']) {
    const html = render(source)
    assert.ok(html.includes('<img'), html)
    assert.ok(html.includes('src=""'), html)
    assert.ok(!html.includes('![alt][id]'), html)
  }
})

test('移动端识别容器内未闭合富围栏', async () => {
  const { render } = await renderer
  const cases = [
    ['> ```mermaid\n> graph TD; A-->B', '> ```mermaid\n> graph TD; A-->B\n> ```'],
    ['- ```mermaid\n  graph TD; A-->B', '- ```mermaid\n  graph TD; A-->B\n  ```'],
  ]
  for (const [pendingSource, completeSource] of cases) {
    const pending = render(pendingSource, true)
    assert.ok(pending.includes('正在生成内容'), pendingSource)
    assert.ok(!pending.includes('data-rich="mermaidblock"'), pendingSource)
    const complete = render(completeSource, true)
    assert.ok(!complete.includes('正在生成内容'), completeSource)
    assert.ok(complete.includes('data-rich="mermaidblock"'), completeSource)
  }
  for (const source of [
    '> ```mermaid\n> graph\n',
    '> ```mermaid\r\n> graph\r\n',
    '- ```mermaid\n  graph\n  ',
    '> ```mermaid\n> graph\n>',
  ]) {
    const pending = render(source, true)
    assert.ok(pending.includes('正在生成内容'), JSON.stringify(source))
    assert.ok(!pending.includes('data-rich="mermaidblock"'), JSON.stringify(source))
  }
  const implicit = render('> ```mermaid\n> old\n\n', true)
  assert.ok(!implicit.includes('正在生成内容'), implicit)
  assert.ok(implicit.includes('data-rich="mermaidblock"'), implicit)
  for (const source of [
    '> ```js\n> old\n\n```mermaid\ngraph TD; A-->B\n```',
    '- ```js\n  old\n\n```mermaid\ngraph TD; A-->B\n```',
  ]) {
    const complete = render(source, true)
    assert.ok(!complete.includes('正在生成内容'), source)
    assert.ok(complete.includes('data-rich="mermaidblock"'), source)
  }
})

test('移动端使用共享数学语义且不重复包裹公式围栏', async () => {
  const { render } = await renderer
  const currency = render('$100 和 $200')
  assert.ok(currency.includes('md-math-inline'))
  assert.ok(currency.includes('$100 和 $'))
  assert.ok(currency.includes('200'))
  assert.ok(render('$$\ny=1\n$$').includes('$$y=1$$'))
  for (const language of ['math', 'latex']) {
    const html = render(`\`\`\`${language}\n$$x^2$$\n\`\`\``)
    assert.ok(html.includes('$$x^2$$'), html)
    assert.ok(!html.includes('$$$$'), html)
  }
})

test('移动端只延迟流式尾部富围栏且保留代码正文', async () => {
  const { render } = await renderer
  const pending = render('```mermaid\ngraph TD; A-->B', true)
  assert.ok(pending.includes('正在生成内容'))
  assert.ok(!pending.includes('data-rich="mermaidblock"'))
  const complete = render('```mermaid\ngraph TD; A-->B\n```', true)
  assert.ok(complete.includes('data-rich="mermaidblock"'))
  const code = render('    const x = **;')
  assert.ok(code.includes('<pre class="stub-code"'))
  assert.ok(code.includes('const x = **;'))
})

test('StreamingMarkdown 只创建一个整篇 Markdown 根', async () => {
  const { renderStreaming } = await renderer
  const html = renderStreaming('第一段\n\n第二段\n\n[ref]: https://example.com')
  assert.equal((html.match(/<div class="md">/g) || []).length, 1)
  assert.ok(html.includes('第一段'))
  assert.ok(html.includes('第二段'))
  assert.ok(!html.includes('[ref]:'))
})

test('移动端表格、引用块和硬换行保留结构', async () => {
  const { render } = await renderer
  const table = render('| A | B |\n|:---|---:|\n| **x** | 2 |')
  assert.ok(table.includes('md-table'))
  assert.ok(table.includes('text-align:left'))
  assert.ok(table.includes('text-align:right'))
  assert.ok(table.includes('md-strong'))
  const quote = render('> quote\n>\n> - nested')
  assert.ok(quote.includes('md-quote'))
  assert.ok(quote.includes('md-list'))
  assert.ok(render('first  \nsecond').includes('first'))
  assert.ok(render('first  \nsecond').includes('\n'))
})
