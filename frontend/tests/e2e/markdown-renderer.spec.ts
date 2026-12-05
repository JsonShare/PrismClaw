import { expect, test } from '@playwright/test'
import { build } from 'esbuild'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const frontendRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..')
const SESSION_ID = 'sess-markdown-audit'
const AUTH_KEY = 'prismclaw.auth.v1'
const ACTIVE_CONV_KEY = 'prismclaw-active-conv'
const AUTH = JSON.stringify({ token: 'e2e-token', userId: 'e2e-user', nickname: '测试用户' })
const EMPTY_EXPERT_STATE = {
  expert_id: null,
  source: null,
  selected_skill_ids: [],
  unavailable_reason: null,
}

const frame = (type: string, data: Record<string, unknown> = {}) =>
  JSON.stringify({ type, conversation_id: SESSION_ID, seq: 0, ts: Date.now(), data })

// 来源事实：本机 Redis DB15 会话 web:admin:演示:s:33fe975cc14b75db 的 assistant entry 349d1944 定稿首段。
// 仅摘取首段，未做脱敏或文字修复；保留原文段首未闭合的 `**`，不包含凭据。
// 累计 run_projection entry 2582a8a6=486 字、1b63f850=2073 字，定稿=3337 字；三者共同以该未闭合前缀开头，两快照均为定稿精确前缀。
// 这些是周期保存的累计文本快照，不是完整网络逐帧日志，不能用于还原每个 chat.delta 的边界。
const INCIDENT_FIRST_PARAGRAPH = '**结论先行：佐来曲替尼和恩曲替尼并非同一种靶点的“同类药”。佐来曲替尼（Zurletrectinib, ICP-723，诺诚健华，商品名宜诺欣）是第二代泛 TRK 抑制剂，中国已批准用于 NTRK 融合阳性实体瘤（成人及 12 岁以上青少年，2025 年 12 月附条件批准；2026 年 11 月又批准 2–12 岁儿童）；恩曲替尼（Entrectinib，罗氏，罗圣全 Rozlytrek）作用于 TRK/ROS1/ALK，在中国已批准 NTRK 融合实体瘤和 ROS1 阳性非小细胞肺癌。两者的主要区别体现在靶点谱、适应人群、代际定位、给药方案和证据成熟度上。'

const CASES: Array<{ id: string; label: string; markdown: string }> = [
  { id: 'c01', label: '标准加粗', markdown: '这是**加粗**文本。' },
  { id: 'c02', label: '加粗后接汉字', markdown: '这是**加粗**中文。' },
  { id: 'c03', label: '冒号结尾后接汉字', markdown: '**结论先行：**佐来曲替尼不同。' },
  { id: 'c04', label: '冒号结尾后接拉丁字母', markdown: '**结论先行：**ABC 不同。' },
  { id: 'c05', label: '冒号结尾后接数字', markdown: '**结论先行：**123 不同。' },
  { id: 'c06', label: '真实事故首段：段首未闭合', markdown: INCIDENT_FIRST_PARAGRAPH },
  { id: 'c07', label: '段尾未闭合', markdown: '这段有未闭合的强调**' },
  { id: 'c08', label: '内容含单星号', markdown: '这是**a*b**文本。' },
  { id: 'c09', label: '内容含中文与单星号', markdown: '这是**加*粗**中文。' },
  { id: 'c10', label: '中文语境下划线强调', markdown: '这是__加粗__中文。' },
  { id: 'c11', label: '两个加粗片段', markdown: '**甲：**中文；**乙：**ABC。' },
  { id: 'c12', label: '代码块内星号', markdown: '```text\n**not-bold**\n```' },
  { id: 'c13', label: '行内代码星号', markdown: '`**not-bold**` 正常。' },
  { id: 'c14', label: '单波浪号不划掉', markdown: '一日 1~2 次，1~2 袋。' },
  { id: 'c15', label: '双波浪号删除线', markdown: '这是~~删除线~~文本。' },
  { id: 'c16', label: '标题与列表', markdown: '#### 标题\n\n- **字段**：值\n- 第二项\n\n1. 第一\n2. 第二' },
  { id: 'c17', label: 'GFM 表格', markdown: '| 项 | 值 |\n|---|---|\n| 甲 | 1 |\n| 乙 | 2 |' },
  { id: 'c18', label: '畸形列数表格', markdown: '| 项 | 值 |\n|---|---|---|---|\n| 甲 | 1 |' },
  { id: 'c19', label: '引用提示', markdown: '> [!NOTE]\n> 这是提示。' },
  { id: 'c20', label: '软换行', markdown: '第一行\n第二行\n第三行' },
  { id: 'c21', label: '链接', markdown: '[示例](https://example.com)' },
  { id: 'c22', label: '数学公式', markdown: '行内 $a^2+b^2=c^2$，块公式：\n\n$$\na^2\n$$' },
  { id: 'c23', label: '嵌套加粗/斜体', markdown: '**加粗含 *斜体* 文本**中文。' },
  { id: 'c24', label: 'HTML 加粗', markdown: '<b>加粗</b>中文。' },
  { id: 'c25', label: '加粗跨软换行', markdown: '**第一行\n第二行**中文。' },
  { id: 'c26', label: '加粗跨空行', markdown: '**第一段\n\n第二段**中文。' },
  { id: 'c27', label: '标识符双下划线', markdown: 'snake__case 与 snake__case。' },
  { id: 'c28', label: '加粗含行内代码', markdown: '**加粗含 `code` 文本**中文。' },
  { id: 'c29', label: '转义星号', markdown: '\\*\\*not bold\\*\\* 正常。' },
  { id: 'c30', label: '三星粗斜体', markdown: '***粗斜体***中文。' },
  { id: 'c31', label: '乘方符号不得丢失', markdown: 'Python 乘方：2**3 = 8' },
  { id: 'c32', label: '孤立通配符不得改写', markdown: '通配符：**.py' },
  { id: 'c33', label: 'dunder 标识符不得改写', markdown: '标识符：foo.__bar 与 snake__case。' },
  { id: 'c34', label: '链接 destination 不得改写', markdown: '[链接](https://example.com/a**b)' },
  { id: 'c35', label: '合法 strong 内标识符不得截断', markdown: '**bold snake__case**' },
  { id: 'c36', label: '混合孤立标记按字面保留', markdown: '**foo__bar' },
  { id: 'c37', label: '缩进代码按字面保留', markdown: '    const x = **;' },
  { id: 'c38', label: '非 ASCII 标识符不得制造强调', markdown: 'é__foo__' },
  { id: 'c39', label: '孤立路径通配符不得改写', markdown: '路径：foo/**/bar' },
  { id: 'c40', label: '转义 CJK 星号不得制造强调', markdown: '\\*\\*结论：\\*\\*中文' },
  { id: 'c41', label: '转义 CJK 下划线不得制造强调', markdown: '\\_\\_加粗\\_\\_中文' },
]

const caseMarker = (id: string) => `CASE_${id.slice(1)}`
const FULL_MARKDOWN = CASES.map((item) => `### ${caseMarker(item.id)}\n\n${item.markdown}`).join('\n\n')

async function openMarkdownAuditPage(page: import('@playwright/test').Page) {
  await page.addInitScript(
    ({ authKey, auth, activeKey, sessionId }) => {
      localStorage.setItem(authKey, auth)
      localStorage.setItem(activeKey, sessionId)
    },
    { authKey: AUTH_KEY, auth: AUTH, activeKey: ACTIVE_CONV_KEY, sessionId: SESSION_ID },
  )

  const entries = [
    { id: 'msg-user', role: 'user', content: '请测试 Markdown 渲染', seq: 1 },
    { id: 'msg-markdown', role: 'assistant', content: FULL_MARKDOWN, seq: 2 },
  ]

  await page.route('**/api/**', async (route) => {
    const url = new URL(route.request().url())
    const requestPath = url.pathname
    const json = (body: unknown) =>
      route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) })
    if (requestPath === '/api/workspaces') return json({ workspaces: [{ id: 'default', name: '默认工作区' }] })
    if (requestPath === '/api/sessions' && route.request().method() === 'GET') {
      return json({
        items: [{ id: SESSION_ID, title: 'Markdown 渲染审计', created_at: '2026-12-04T00:00:00Z' }],
        has_more: false,
      })
    }
    if (requestPath === `/api/sessions/${SESSION_ID}`) {
      return json({ id: SESSION_ID, message_count: entries.length, expert_state: EMPTY_EXPERT_STATE })
    }
    if (requestPath === `/api/sessions/${SESSION_ID}/messages`) return json(entries)
    if (requestPath === '/api/experts') return json([])
    if (requestPath === '/api/skills') return json([])
    if (requestPath === '/api/skills/list') return json([])
    return json({})
  })

  await page.routeWebSocket('**/api/ws', (ws) => {
    setTimeout(() => ws.send(frame('hello')), 20)
    ws.onMessage((message) => {
      if (String(message).includes('"identify"')) {
        ws.send(frame('ready', { conversations: [], protocol_version: 1 }))
      }
    })
  })

  await page.goto('/')
  await expect(page.locator('.rich-markdown').filter({ hasText: 'CASE_01' })).toBeVisible({ timeout: 20_000 })
}

/** 把真实导出模块打成 IIFE 注入浏览器，避免测试复制一份导出实现。 */
async function injectExportRenderer(page: import('@playwright/test').Page) {
  const sourcePath = path.join(frontendRoot, 'src/lib/render/markdown-export.ts')
  const result = await build({
    absWorkingDir: frontendRoot,
    stdin: {
      contents: `import { renderMarkdownToHtml } from ${JSON.stringify(sourcePath)}; window.__renderMarkdownToHtml = renderMarkdownToHtml;`,
      resolveDir: frontendRoot,
      loader: 'ts',
    },
    bundle: true,
    write: false,
    format: 'iife',
    platform: 'browser',
    target: 'es2020',
  })
  await page.addScriptTag({ content: result.outputFiles[0].text })
}

/** 用真实 RichMarkdown 建立可控 React 根，逐帧提交累计快照并检查 DOM 稳定性。 */
async function injectStreamingMarkdownDriver(page: import('@playwright/test').Page) {
  const sourcePath = path.join(frontendRoot, 'src/components/chat/MarkdownRenderer.tsx')
  const messageBubblePath = path.join(frontendRoot, 'src/components/chat/MessageBubble.tsx')
  const messageIdentityPath = path.join(frontendRoot, 'src/lib/chat/messageIdentity.ts')
  const result = await build({
    absWorkingDir: frontendRoot,
    stdin: {
      contents: `
        import React from 'react';
        import { flushSync } from 'react-dom';
        import { createRoot } from 'react-dom/client';
        import { RichMarkdown } from ${JSON.stringify(sourcePath)};
        import MessageBubble from ${JSON.stringify(messageBubblePath)};
        import { messagePresentationKey, STREAMING_MESSAGE_ID } from ${JSON.stringify(messageIdentityPath)};
        const host = document.createElement('div');
        host.id = 'markdown-stream-harness';
        document.body.appendChild(host);
        const root = createRoot(host);
        window.__renderStreamingMarkdown = (content, streaming) => {
          flushSync(() => root.render(React.createElement(RichMarkdown, { content, streaming })));
          return { text: host.textContent || '', invisibleChars: (host.textContent || '').match(/\\p{Cf}/gu)?.length || 0 };
        };
        const handoffHost = document.createElement('div');
        handoffHost.id = 'message-handoff-harness';
        document.body.appendChild(handoffHost);
        const handoffRoot = createRoot(handoffHost);
        window.__renderMessageHandoff = (items) => {
          flushSync(() => handoffRoot.render(React.createElement(React.Fragment, null,
            items.map((message, index) => React.createElement('div', { key: messagePresentationKey(items, index) },
              React.createElement(MessageBubble, {
                message,
                isStreaming: message.id === STREAMING_MESSAGE_ID,
                conversationId: 'conv-markdown-handoff',
                workspaceId: 'ws-markdown-handoff',
                token: 'token',
                questionText: '问题',
              }),
            )),
          )));
        };
      `,
      resolveDir: frontendRoot,
      loader: 'ts',
    },
    bundle: true,
    write: false,
    format: 'iife',
    platform: 'browser',
    target: 'es2020',
    jsx: 'automatic',
    loader: { '.css': 'empty', '.png': 'dataurl' },
    external: ['@pierre/diffs/react'],
  })
  await page.addScriptTag({ content: result.outputFiles[0].text })
}

interface CaseReport {
  id: string
  label: string
  text?: string
  literalStars?: number
  literalUnderscores?: number
  invisibleChars?: number
  strong?: Array<string | null>
  hrefs?: Array<string | null>
  tags?: Record<string, number>
  error?: string
}

interface ExportReport extends CaseReport {
  html?: string
}

test('咨询正文 Markdown 标准解析与无损降级', async ({ page }) => {
  await openMarkdownAuditPage(page)
  await injectExportRenderer(page)

  const screen = await page.evaluate((cases) => {
    const root = Array.from(document.querySelectorAll<HTMLElement>('.rich-markdown'))
      .find((node) => node.textContent?.includes('CASE_01') && node.textContent?.includes('CASE_30'))
    if (!root) return [{ error: 'root not found' }] as CaseReport[]
    const headings = Array.from(root.querySelectorAll('h3'))
      .filter((node) => /^CASE_\d+$/.test((node.textContent || '').trim()))
    return cases.map((item) => {
      const marker = `CASE_${item.id.slice(1)}`
      const heading = headings.find((node) => (node.textContent || '').trim() === marker)
      if (!heading) return { id: item.id, label: item.label, error: 'section not found' }
      const section = document.createElement('div')
      let sibling = heading.nextElementSibling
      while (sibling && sibling.tagName !== 'H3') {
        section.appendChild(sibling.cloneNode(true))
        sibling = sibling.nextElementSibling
      }
      const text = (section.textContent || '').replace(/\s+/g, ' ').trim()
      const count = (selector: string) => section.querySelectorAll(selector).length
      return {
        id: item.id,
        label: item.label,
        text,
        literalStars: ((section.textContent || '').match(/\*/g) || []).length,
        literalUnderscores: ((section.textContent || '').match(/_/g) || []).length,
        invisibleChars: ((section.textContent || '').match(/\p{Cf}/gu) || []).length,
        strong: Array.from(section.querySelectorAll('strong, b')).map((node) => node.textContent),
        hrefs: Array.from(section.querySelectorAll('a')).map((node) => node.getAttribute('href')),
        tags: {
          p: count('p'), h4: count('h4'), ul: count('ul'), ol: count('ol'), li: count('li'),
          table: count('table'), code: count('code'), pre: count('pre'), a: count('a'), br: count('br'),
          del: count('s, del, strike'), em: count('em'), blockquote: count('blockquote'),
          katex: count('.katex'), katexDisplay: count('.katex-display'),
        },
      }
    })
  }, CASES.map(({ id, label }) => ({ id, label })))

  const exported = await page.evaluate((cases) => {
    const render = (window as unknown as { __renderMarkdownToHtml?: (src: string) => string }).__renderMarkdownToHtml
    if (!render) return [{ error: 'export renderer not found' }] as ExportReport[]
    return cases.map((item) => {
      const html = render(item.markdown)
      const doc = new DOMParser().parseFromString(html, 'text/html')
      return {
        id: item.id,
        label: item.label,
        html,
        text: (doc.body.textContent || '').replace(/\s+/g, ' ').trim(),
        literalStars: ((doc.body.textContent || '').match(/\*/g) || []).length,
        literalUnderscores: ((doc.body.textContent || '').match(/_/g) || []).length,
        invisibleChars: ((doc.body.textContent || '').match(/\p{Cf}/gu) || []).length,
        strong: Array.from(doc.querySelectorAll('strong, b')).map((node) => node.textContent),
        hrefs: Array.from(doc.querySelectorAll('a')).map((node) => node.getAttribute('href')),
        tags: {
          p: doc.querySelectorAll('p').length,
          table: doc.querySelectorAll('table').length,
          codeBlock: doc.querySelectorAll('.code-block').length,
          katex: doc.querySelectorAll('.katex').length,
          math: doc.querySelectorAll('math').length,
          annotation: doc.querySelectorAll('annotation').length,
        },
      }
    })
  }, CASES)

  expect(screen.filter((item) => item.error)).toEqual([])
  expect(exported.filter((item) => item.error)).toEqual([])

  const s = (id: string) => screen.find((item) => item.id === id)!
  const e = (id: string) => exported.find((item) => item.id === id)!

  for (const [id, strong] of [['c01', '加粗'], ['c02', '加粗'], ['c08', 'a*b'], ['c09', '加*粗']]) {
    expect(s(id).strong).toEqual([strong])
    expect(e(id).strong).toEqual([strong])
  }

  // 显示与导出均遵循 CommonMark/GFM，不对 CJK 文本追加非标准强调规则。
  for (const report of [s('c03'), e('c03')]) {
    expect(report.strong).toEqual([])
    expect(report.literalStars).toBe(4)
  }
  for (const id of ['c04', 'c05']) {
    expect(s(id).strong).toEqual([])
    expect(s(id).literalStars).toBe(4)
    expect(e(id).strong).toEqual([])
    expect(e(id).literalStars).toBe(4)
  }
  // 无法配对的标记按 CommonMark 原样保留，禁止“清理”正文。
  for (const id of ['c06', 'c07']) {
    expect(s(id).literalStars).toBe(2)
    expect(e(id).literalStars).toBe(2)
  }
  for (const report of [s('c06'), e('c06')]) {
    expect(report.text).toBe(INCIDENT_FIRST_PARAGRAPH)
  }
  expect(s('c26').literalStars).toBe(4)
  expect(e('c26').literalStars).toBe(4)
  for (const report of [s('c10'), e('c10')]) {
    expect(report.strong).toEqual([])
    expect(report.literalUnderscores).toBe(4)
  }
  for (const report of [s('c11'), e('c11')]) {
    expect(report.strong).toEqual([])
    expect(report.literalStars).toBe(8)
  }

  expect(s('c12').literalStars).toBe(4)
  expect(s('c12').strong).toEqual([])
  expect(e('c12').html).toContain('<div class="code-block">')
  expect(e('c12').html).toContain('**not-bold**')
  expect(s('c13').literalStars).toBe(4)
  expect(e('c13').html).toContain('<code>**not-bold**</code>')
  expect(s('c27').literalUnderscores).toBe(4)
  expect(s('c27').strong).toEqual([])
  expect(e('c27').html).toContain('snake__case')
  expect(s('c28').strong).toHaveLength(1)
  expect(s('c28').tags?.code).toBe(1)
  expect(e('c28').strong).toHaveLength(1)
  expect(s('c29').literalStars).toBe(4)
  expect(s('c29').strong).toEqual([])
  for (const report of [s('c40'), e('c40')]) {
    expect(report.strong).toEqual([])
    expect(report.literalStars).toBe(4)
    expect(report.text).toBe('**结论：**中文')
  }
  for (const report of [s('c41'), e('c41')]) {
    expect(report.strong).toEqual([])
    expect(report.literalUnderscores).toBe(4)
    expect(report.text).toBe('__加粗__中文')
  }
  expect(s('c30').strong).toHaveLength(1)
  expect(s('c30').tags?.em).toBe(1)

  expect(s('c14').tags?.del).toBe(0)
  expect(s('c15').tags?.del).toBe(1)
  expect(s('c16').tags?.h4).toBe(1)
  expect(s('c16').tags?.ul).toBe(1)
  expect(s('c16').tags?.ol).toBe(1)
  expect(s('c17').tags?.table).toBe(1)
  for (const report of [s('c18'), e('c18')]) {
    expect(report.tags?.table).toBe(0)
    expect(report.tags?.p).toBe(1)
    expect(report.text).toBe('| 项 | 值 | |---|---|---|---| | 甲 | 1 |')
  }
  expect(s('c19').tags?.blockquote).toBe(1)
  expect(s('c20').tags?.p).toBe(1)
  expect(s('c20').tags?.br).toBe(0)
  expect(s('c20').text).toBe('第一行 第二行 第三行')
  expect(s('c21').tags?.a).toBe(1)
  expect(s('c22').tags?.katex).toBe(2)
  expect(s('c22').tags?.katexDisplay).toBe(1)
  expect(e('c22').tags?.katex).toBe(0)
  expect(e('c22').tags?.math).toBe(0)
  expect(e('c22').tags?.annotation).toBe(0)
  expect(e('c22').text).toContain('$a^2+b^2=c^2$')
  expect(e('c22').text).toContain('$$ a^2 $$')
  expect(s('c23').strong).toHaveLength(1)
  expect(s('c23').tags?.em).toBe(1)
  expect(s('c24').strong).toEqual(['加粗'])
  expect(s('c25').strong).toHaveLength(1)

  // 数据完整性硬不变量：正文不得丢字符，链接不得改写，DOM 不得含 Unicode Cf 格式控制字符。
  for (const item of [...screen, ...exported]) {
    expect(item.invisibleChars, `${item.id} 不得包含 Unicode Cf 格式控制字符`).toBe(0)
  }
  for (const report of [s('c31'), e('c31')]) {
    expect(report.text).toContain('2**3 = 8')
    expect(report.strong).toEqual([])
  }
  for (const report of [s('c32'), e('c32')]) {
    expect(report.text).toContain('**.py')
  }
  for (const report of [s('c39'), e('c39')]) {
    expect(report.text).toContain('foo/**/bar')
  }
  for (const report of [s('c33'), e('c33')]) {
    expect(report.text).toContain('foo.__bar')
    expect(report.text).toContain('snake__case')
  }
  expect(s('c34').hrefs).toEqual(['https://example.com/a**b'])
  expect(e('c34').hrefs).toEqual(['https://example.com/a**b'])
  for (const report of [s('c35'), e('c35')]) {
    expect(report.strong).toEqual(['bold snake__case'])
    expect(report.literalUnderscores).toBe(2)
  }
  for (const report of [s('c36'), e('c36')]) {
    expect(report.text).toBe('**foo__bar')
    expect(report.strong).toEqual([])
  }
  for (const report of [s('c37'), e('c37')]) {
    expect(report.text).toContain('const x = **;')
  }
  for (const report of [s('c38'), e('c38')]) {
    expect(report.text).toBe('é__foo__')
    expect(report.strong).toEqual([])
  }
})

test('导出共享 AST 保留代码与公式源文本并消毒 raw HTML', async ({ page }) => {
  await page.goto('about:blank')
  await injectExportRenderer(page)

  const report = await page.evaluate(() => {
    const render = (window as unknown as { __renderMarkdownToHtml?: (src: string) => string }).__renderMarkdownToHtml!
    const inspect = (source: string) => {
      const html = render(source)
      const doc = new DOMParser().parseFromString(html, 'text/html')
      return {
        html,
        text: doc.body.textContent || '',
        headers: Array.from(doc.querySelectorAll('.code-block-header')).map((node) => node.textContent),
        codes: Array.from(doc.querySelectorAll('.code-block-body pre code')).map((node) => node.textContent),
        codeBlocks: doc.querySelectorAll('.code-block').length,
        mathSources: doc.querySelectorAll('p.math-source').length,
        mathTexts: Array.from(doc.querySelectorAll('p.math-source')).map((node) => node.textContent),
        preCodeTexts: Array.from(doc.querySelectorAll('pre > code')).map((node) => node.textContent),
        katex: doc.querySelectorAll('.katex, math, annotation').length,
        scripts: doc.querySelectorAll('script, iframe, img').length,
        unsafeAttributes: doc.querySelectorAll('[onclick], [onerror], [href^="javascript:"]').length,
      }
    }
    return {
      multi: inspect('```javascript\nconst x = 1 < 2;\n```\n\n~~~python\nprint("**notbold**")\n~~~'),
      longFence: inspect('````markdown\n```js\ninside\n```\n````'),
      unclosed: inspect('```js\nconst x = 1;'),
      mathFence: inspect('```math\nz=3\n```'),
      latexFence: inspect('```latex\nx^2\n```'),
      wrappedMathFence: inspect('```math\n$$\nz=3\n$$\n```'),
      wrappedLatexFence: inspect('```latex\n$$x^2$$\n```'),
      trailingBlank: inspect('```js\nconst x = 1;\n\n```'),
      trailingBlankTwo: inspect('```js\nconst x = 1;\n\n\n```'),
      inlineMath: inspect('inline $x^2$'),
      spacedInlineMath: inspect('inline $ x $'),
      sameLineDisplayMath: inspect('$$x^2$$'),
      spacedSameLineDisplayMath: inspect('$$ x^2 $$'),
      multilineDisplayMath: inspect('$$\ny=1\n$$'),
      quotedDisplayMath: inspect('> $$\n> x^2\n> $$'),
      listedDisplayMath: inspect('- $$\n  y=1\n  $$'),
      quotedInlineMath: inspect('> $x\n> y$'),
      spanMath: inspect('<span class="math-inline">$z$</span>'),
      divMath: inspect('<div class="math-display">$$z=2$$</div>'),
      rawInlineCode: inspect('<code class="math-inline">x^2</code>'),
      rawPreCode: inspect('<pre><code>raw</code></pre>'),
      rawDisplayCode: inspect('<pre><code class="math-display">x^2</code></pre>'),
      escapedCjkStars: inspect('\\*\\*结论：\\*\\*中文'),
      escapedCjkUnderscores: inspect('\\_\\_加粗\\_\\_中文'),
      rawHtml: inspect('<b class="ok" onclick="alert(1)">safe</b><script>alert(1)</script><img src=x onerror=alert(1)><a href="javascript:alert(1)">bad</a>'),
      indented: inspect('    const x = 1 < 2;\n    return x;'),
      fencedPipe: inspect('```md\n| A | B |\n|---|---|---|\n| 1 | 2 |\n```'),
    }
  })

  expect(report.multi.codeBlocks).toBe(2)
  expect(report.multi.headers).toEqual(['javascript', 'python'])
  expect(report.multi.codes).toEqual(['const x = 1 < 2;', 'print("**notbold**")'])
  expect(report.longFence.headers).toEqual(['markdown'])
  expect(report.longFence.codes).toEqual(['```js\ninside\n```'])
  expect(report.unclosed.codes).toEqual(['const x = 1;'])
  for (const [item, text] of [
    [report.mathFence, '$$\nz=3\n$$'],
    [report.latexFence, '$$\nx^2\n$$'],
    [report.wrappedMathFence, '$$\nz=3\n$$'],
    [report.wrappedLatexFence, '$$\nx^2\n$$'],
  ]) {
    expect(item.codeBlocks).toBe(0)
    expect(item.mathSources).toBe(1)
    expect(item.text).toBe(text)
    expect(item.preCodeTexts).toEqual([])
    expect(item.katex).toBe(0)
  }
  expect(report.trailingBlank.codes).toEqual(['const x = 1;\n'])
  expect(report.trailingBlankTwo.codes).toEqual(['const x = 1;\n\n'])

  expect(report.inlineMath.text).toBe('inline $x^2$')
  expect(report.spacedInlineMath.text).toBe('inline $ x $')
  expect(report.sameLineDisplayMath.text).toBe('$$x^2$$')
  expect(report.spacedSameLineDisplayMath.text).toBe('$$ x^2 $$')
  expect(report.multilineDisplayMath.text).toBe('$$\ny=1\n$$')
  expect(report.quotedDisplayMath.mathTexts).toEqual(['$$\nx^2\n$$'])
  expect(report.listedDisplayMath.mathTexts).toEqual(['$$\ny=1\n$$'])
  expect(report.quotedInlineMath.text.trim()).toBe('$x\ny$')
  expect(report.spanMath.text).toBe('$z$')
  expect(report.divMath.text).toBe('$$z=2$$')
  for (const item of [report.inlineMath, report.sameLineDisplayMath, report.multilineDisplayMath, report.spanMath, report.divMath]) {
    expect(item.katex).toBe(0)
  }
  expect(report.rawInlineCode.text).toBe('x^2')
  expect(report.rawInlineCode.html).toContain('<code class="math-inline">x^2</code>')
  expect(report.rawInlineCode.mathSources).toBe(0)
  expect(report.rawPreCode.text).toBe('raw')
  expect(report.rawPreCode.preCodeTexts).toEqual(['raw'])
  expect(report.rawPreCode.codeBlocks).toBe(0)
  expect(report.rawPreCode.mathSources).toBe(0)
  expect(report.rawDisplayCode.text).toBe('x^2')
  expect(report.rawDisplayCode.preCodeTexts).toEqual(['x^2'])
  expect(report.rawDisplayCode.codeBlocks).toBe(0)
  expect(report.rawDisplayCode.mathSources).toBe(0)
  expect(report.escapedCjkStars.text).toBe('**结论：**中文')
  expect(report.escapedCjkStars.html).not.toContain('<strong>')
  expect(report.escapedCjkUnderscores.text).toBe('__加粗__中文')
  expect(report.escapedCjkUnderscores.html).not.toContain('<strong>')

  expect(report.rawHtml.text).toBe('safebad')
  expect(report.rawHtml.html).toContain('<b class="ok">safe</b>')
  expect(report.rawHtml.scripts).toBe(0)
  expect(report.rawHtml.unsafeAttributes).toBe(0)
  expect(report.indented.codeBlocks).toBe(1)
  expect(report.indented.headers).toEqual(['code'])
  expect(report.indented.codes).toEqual(['const x = 1 < 2;\nreturn x;'])
  expect(report.fencedPipe.codes).toEqual(['| A | B |\n|---|---|---|\n| 1 | 2 |'])
})

test('Web 整篇 AST 保留文档语义、逐帧文本与既有 DOM', async ({ page }) => {
  await page.goto('about:blank')
  await injectStreamingMarkdownDriver(page)

  const semanticSource = '[**参考**][ref]\n\n- parent\n\n  continued *emphasis*\n\n- sibling\n\n[ref]: https://example.com/a**b'
  await page.evaluate((source) => {
    const render = (window as unknown as { __renderStreamingMarkdown: (text: string, streaming: boolean) => unknown }).__renderStreamingMarkdown
    render(source, true)
  }, semanticSource)
  const root = page.locator('#markdown-stream-harness .rich-markdown')
  await expect(root.locator('a')).toHaveAttribute('href', 'https://example.com/a**b')
  await expect(root.locator('a strong')).toHaveText('参考')
  await expect(root.locator('ul > li')).toHaveCount(2)
  await expect(root.locator('li').first()).toContainText('continued')
  await expect(root.locator('li').first().locator('em')).toHaveText('emphasis')
  await expect(root).not.toContainText('[ref]:')

  const frames = await page.evaluate((source) => {
    const render = (window as unknown as {
      __renderStreamingMarkdown: (text: string, streaming: boolean) => { text: string; invisibleChars: number }
    }).__renderStreamingMarkdown
    const characters = Array.from(source)
    const cuts = Array.from({ length: Math.ceil(characters.length / 31) }, (_, index) => Math.min((index + 1) * 31, characters.length))
    return cuts.map((length) => {
      const expected = characters.slice(0, length).join('')
      const report = render(expected, true)
      return { expected, actual: report.text, invisibleChars: report.invisibleChars }
    })
  }, INCIDENT_FIRST_PARAGRAPH)
  expect(frames).toHaveLength(Math.ceil(Array.from(INCIDENT_FIRST_PARAGRAPH).length / 31))
  for (const frame of frames) {
    expect(frame.actual).toBe(frame.expected)
    expect(frame.invisibleChars).toBe(0)
  }

  const settled = '第一段保持。\n\n```json\n{"ok":true}\n```'
  await page.evaluate((source) => {
    const render = (window as unknown as { __renderStreamingMarkdown: (text: string, streaming: boolean) => unknown }).__renderStreamingMarkdown
    render(source, true)
  }, settled)
  await expect(root.locator('.rich-json-frame')).toBeVisible()
  await page.evaluate((source) => {
    const scope = window as unknown as {
      __renderStreamingMarkdown: (text: string, streaming: boolean) => unknown
      __stableParagraph?: Element
      __stableJsonFrame?: Element
    }
    scope.__stableParagraph = document.querySelector('#markdown-stream-harness .rich-markdown > p')!
    scope.__stableJsonFrame = document.querySelector('#markdown-stream-harness .rich-json-frame')!
    scope.__renderStreamingMarkdown(`${source}\n\n\`\`\`latex\nx^2`, true)
  }, settled)
  await expect(root.locator('.rich-pending-frame')).toHaveCount(1)
  await expect(root.locator('.rich-json-frame')).toHaveCount(1)
  expect(await page.evaluate(() => {
    const scope = window as unknown as { __stableParagraph?: Element; __stableJsonFrame?: Element }
    return {
      paragraph: scope.__stableParagraph === document.querySelector('#markdown-stream-harness .rich-markdown > p'),
      jsonFrame: scope.__stableJsonFrame === document.querySelector('#markdown-stream-harness .rich-json-frame'),
    }
  })).toEqual({ paragraph: true, jsonFrame: true })

  await page.evaluate((source) => {
    const render = (window as unknown as { __renderStreamingMarkdown: (text: string, streaming: boolean) => unknown }).__renderStreamingMarkdown
    render(`${source}\n\n\`\`\`latex\nx^2\n\`\`\`\n\n最终 **加粗**。`, false)
  }, settled)
  await expect(root.locator('.rich-pending-frame')).toHaveCount(0)
  await expect(root.locator('.rich-math-frame .katex-display')).toBeVisible()
  await expect(root.locator('strong')).toHaveText('加粗')
  expect(await page.evaluate(() => {
    const scope = window as unknown as { __stableParagraph?: Element; __stableJsonFrame?: Element }
    return scope.__stableParagraph === document.querySelector('#markdown-stream-harness .rich-markdown > p')
      && scope.__stableJsonFrame === document.querySelector('#markdown-stream-harness .rich-json-frame')
  })).toBe(true)

  for (const [pendingSource, completeSource] of [
    ['> ```latex\n> x^2', '> ```latex\n> x^2\n> ```'],
    ['- ```latex\n  x^2', '- ```latex\n  x^2\n  ```'],
  ]) {
    await page.evaluate((source) => {
      const render = (window as unknown as { __renderStreamingMarkdown: (text: string, streaming: boolean) => unknown }).__renderStreamingMarkdown
      render(source, true)
    }, pendingSource)
    await expect(root.locator('.rich-pending-frame')).toHaveCount(1)
    await page.evaluate((source) => {
      const render = (window as unknown as { __renderStreamingMarkdown: (text: string, streaming: boolean) => unknown }).__renderStreamingMarkdown
      render(source, true)
    }, completeSource)
    await expect(root.locator('.rich-pending-frame')).toHaveCount(0)
    await expect(root.locator('.rich-math-frame .katex-display')).toBeVisible()
  }

  for (const source of [
    '> ```latex\n> x^2\n',
    '> ```latex\r\n> x^2\r\n',
    '- ```latex\n  x^2\n  ',
    '> ```latex\n> x^2\n>',
  ]) {
    await page.evaluate((content) => {
      const render = (window as unknown as { __renderStreamingMarkdown: (text: string, streaming: boolean) => unknown }).__renderStreamingMarkdown
      render(content, true)
    }, source)
    await expect(root.locator('.rich-pending-frame')).toHaveCount(1)
  }
  await page.evaluate(() => {
    const render = (window as unknown as { __renderStreamingMarkdown: (text: string, streaming: boolean) => unknown }).__renderStreamingMarkdown
    render('> ```latex\n> old\n\n', true)
  })
  await expect(root.locator('.rich-pending-frame')).toHaveCount(0)
  await expect(root.locator('.rich-math-frame .katex-display')).toBeVisible()
  for (const source of [
    '> ```js\n> old\n\n```latex\nx^2\n```',
    '- ```js\n  old\n\n```latex\nx^2\n```',
  ]) {
    await page.evaluate((content) => {
      const render = (window as unknown as { __renderStreamingMarkdown: (text: string, streaming: boolean) => unknown }).__renderStreamingMarkdown
      render(content, true)
    }, source)
    await expect(root.locator('.rich-pending-frame')).toHaveCount(0)
    await expect(root.locator('.rich-math-frame .katex-display')).toBeVisible()
  }

  for (const language of ['math', 'latex']) {
    await page.evaluate((lang) => {
      const render = (window as unknown as { __renderStreamingMarkdown: (text: string, streaming: boolean) => unknown }).__renderStreamingMarkdown
      render(`\`\`\`${lang}\n$$x^2$$\n\`\`\``, false)
    }, language)
    await expect(root.locator('.katex-display')).toBeVisible()
    await expect(root.locator('.katex-error')).toHaveCount(0)
    await expect(root).not.toContainText('$$')
  }

  await page.evaluate(() => {
    const render = (window as unknown as { __renderStreamingMarkdown: (text: string, streaming: boolean) => unknown }).__renderStreamingMarkdown
    render('<b class="ok" onclick="alert(1)">safe</b><script>alert(1)</script>', false)
  })
  await expect(root).toHaveText('safe')
  await expect(root.locator('script, iframe, img, [onclick]')).toHaveCount(0)
})

test('Web 流式围栏与定稿交接保持统一 Pending 和 DOM 身份', async ({ page }) => {
  await page.goto('about:blank')
  await injectStreamingMarkdownDriver(page)
  const root = page.locator('#markdown-stream-harness .rich-markdown')

  for (const language of ['math', 'latex']) {
    await page.evaluate((lang) => {
      const render = (window as unknown as { __renderStreamingMarkdown: (text: string, streaming: boolean) => unknown }).__renderStreamingMarkdown
      render(`\`\`\`${lang}\nx^2`, true)
    }, language)
    await expect(root.locator('.rich-pending-frame')).toHaveCount(1)
    await expect(root.locator('.katex')).toHaveCount(0)

    await page.evaluate((lang) => {
      const render = (window as unknown as { __renderStreamingMarkdown: (text: string, streaming: boolean) => unknown }).__renderStreamingMarkdown
      render(`\`\`\`${lang}\nx^2\n\`\`\``, true)
    }, language)
    await expect(root.locator('.rich-pending-frame')).toHaveCount(0)
    await expect(root.locator('.rich-math-frame .katex-display')).toBeVisible()
  }

  for (const language of ['plantuml', 'puml']) {
    for (const source of [`\`\`\`${language}\nA -> B\n\`\`\``, `\`\`\`${language}\nA -> B`]) {
      await page.evaluate((content) => {
        const render = (window as unknown as { __renderStreamingMarkdown: (text: string, streaming: boolean) => unknown }).__renderStreamingMarkdown
        render(content, true)
      }, source)
      await expect(root.locator('.rich-pending-frame')).toHaveCount(0)
      await expect(root.locator('code')).toContainText('A -> B')
    }
  }

  const content = '```json\n{"ok":true}\n```'
  const user = { id: 'local-user', clientMessageId: 'client-turn-1', role: 'user', content: '问题', timestamp: 1 }
  await page.evaluate(({ user, content }) => {
    const render = (window as unknown as { __renderMessageHandoff: (items: unknown[]) => void }).__renderMessageHandoff
    render([user, { id: '__streaming__', role: 'assistant', content, timestamp: 2 }])
  }, { user, content })
  const handoff = page.locator('#message-handoff-harness')
  await expect(handoff.locator('.rich-json-frame')).toBeVisible()
  await page.evaluate(() => {
    ;(window as unknown as { __stableHandoffFrame?: Element }).__stableHandoffFrame = document.querySelector('#message-handoff-harness .rich-json-frame')!
  })

  await page.evaluate(({ user, content }) => {
    const render = (window as unknown as { __renderMessageHandoff: (items: unknown[]) => void }).__renderMessageHandoff
    render([
      { ...user, id: 'server-user' },
      { id: 'server-assistant', role: 'assistant', content, timestamp: 3 },
    ])
  }, { user, content })
  await expect(handoff.locator('.rich-json-frame')).toBeVisible()
  expect(await page.evaluate(() => {
    const stable = (window as unknown as { __stableHandoffFrame?: Element }).__stableHandoffFrame
    return stable === document.querySelector('#message-handoff-harness .rich-json-frame')
  })).toBe(true)
})

test('Web 图片附件导出转义数据 URL 属性', async ({ page }) => {
  await page.goto('about:blank')
  await injectStreamingMarkdownDriver(page)
  await page.evaluate(() => {
    const scope = window as unknown as {
      __renderMessageHandoff: (items: unknown[]) => void
      __exportedBlobs: Blob[]
      __exportXss?: string
    }
    scope.__exportedBlobs = []
    URL.createObjectURL = (blob: Blob) => {
      scope.__exportedBlobs.push(blob)
      return 'blob:export-test'
    }
    HTMLAnchorElement.prototype.click = () => undefined
    scope.__renderMessageHandoff([{
      id: 'assistant-export',
      role: 'assistant',
      content: [
        { type: 'text', text: '回答' },
        { type: 'image', mime_type: 'image/png', data: 'x" onerror="window.__exportXss=1' },
      ],
      timestamp: 1,
    }])
  })
  const handoff = page.locator('#message-handoff-harness')
  await handoff.getByRole('button', { name: '导出', exact: true }).click()
  await handoff.getByRole('menuitem', { name: '下载为 Word' }).click()
  await expect.poll(() => page.evaluate(() => (
    (window as unknown as { __exportedBlobs: Blob[] }).__exportedBlobs.length
  ))).toBe(1)
  const report = await page.evaluate(async () => {
    const scope = window as unknown as { __exportedBlobs: Blob[]; __exportXss?: string }
    const html = await scope.__exportedBlobs[0].text()
    const doc = new DOMParser().parseFromString(html, 'text/html')
    return {
      unsafeAttributes: doc.querySelectorAll('[onerror]').length,
      src: doc.querySelector('.export-image img')?.getAttribute('src'),
      executed: scope.__exportXss,
    }
  })
  expect(report.unsafeAttributes).toBe(0)
  expect(report.src).toBe('data:image/png;base64,x" onerror="window.__exportXss=1')
  expect(report.executed).toBeUndefined()
})
