/** PrismDoc 右栏真浏览器 E2E（P2 全链路）。
 *
 * 复用既有 spec 的离线模式：page.route stub 所有 REST、routeWebSocket stub WS、
 * localStorage 注入 auth 与 active conv，不需要真实账号或后端数据。
 * 不 import 任何源码模块 —— 只驱动真实 DOM 与网络请求。
 */
import { expect, test, type Page } from '@playwright/test'

const SESSION_ID = 'sess-prismdoc-e2e'
const DOC_ID = 'doc_e2e_001'
const BATCH_ID = 'batch_e2e_001'
const MESSAGE_ID = 'msg_e2e_001'
const AUTH_KEY = 'prismclaw.auth.v1'
const PDOC_PATH = `sessions/${SESSION_ID}/outbox/起诉状.pdoc`

const emptyExpertState = {
  expert_id: null,
  source: null,
  selected_skill_ids: [],
  unavailable_reason: null,
}

const DOC = {
  id: DOC_ID,
  sessionId: SESSION_ID,
  ownerUserId: 'e2e-user',
  workspaceId: 'default',
  title: '起诉状',
  fileName: '起诉状.pdoc',
  schemaVersion: 1,
  headRevision: 1,
  headContentHash: 'h1',
  state: 'active',
  createdAt: '2026-01-01T00:00:00Z',
  updatedAt: '2026-01-01T00:00:00Z',
  messageId: MESSAGE_ID,
}

const CONTENT = {
  type: 'doc',
  content: [
    {
      type: 'heading',
      attrs: { level: 1, nodeId: 'n_1' },
      content: [{ type: 'text', text: '起诉状' }],
    },
    {
      type: 'paragraph',
      attrs: { nodeId: 'n_2' },
      content: [{ type: 'text', text: '甲方与乙方就违约责任约定如下。' }],
    },
  ],
}

const RICH_CONTENT = {
  type: 'doc',
  content: [
    CONTENT.content[0],
    {
      type: 'orderedList',
      attrs: { start: 10, nodeId: 'n_ol' },
      content: [
        {
          type: 'listItem',
          attrs: { number: 10, nodeId: 'n_li1' },
          content: [{ type: 'paragraph', attrs: { nodeId: 'n_p1' }, content: [{ type: 'text', text: '第一项' }] }],
        },
        {
          type: 'listItem',
          attrs: { number: 11, nodeId: 'n_li2' },
          content: [
            { type: 'paragraph', attrs: { nodeId: 'n_p2' }, content: [{ type: 'text', text: '第二项' }] },
            {
              type: 'orderedList',
              attrs: { start: 1, nodeId: 'n_nested_ol' },
              content: [{
                type: 'listItem',
                attrs: { number: 1, nodeId: 'n_nested_li' },
                content: [{ type: 'paragraph', attrs: { nodeId: 'n_nested_p' }, content: [{ type: 'text', text: '嵌套项' }] }],
              }],
            },
          ],
        },
      ],
    },
    {
      type: 'table',
      attrs: { nodeId: 'n_tbl' },
      content: [
        {
          type: 'tableRow',
          attrs: { nodeId: 'n_tr1' },
          content: [{
            type: 'tableHeader',
            attrs: { nodeId: 'n_th1' },
            content: [{ type: 'paragraph', attrs: { nodeId: 'n_thp1' }, content: [{ type: 'text', text: '项目' }] }],
          }],
        },
        {
          type: 'tableRow',
          attrs: { nodeId: 'n_tr2' },
          content: [{
            type: 'tableCell',
            attrs: { nodeId: 'n_td1' },
            content: [{ type: 'paragraph', attrs: { nodeId: 'n_tdp1' }, content: [{ type: 'text', text: '甲' }] }],
          }],
        },
        {
          type: 'tableRow',
          attrs: { nodeId: 'n_tr3' },
          content: [{
            type: 'tableCell',
            attrs: { nodeId: 'n_td2' },
            content: [{ type: 'paragraph', attrs: { nodeId: 'n_tdp2' }, content: [{ type: 'text', text: '乙' }] }],
          }],
        },
      ],
    },
  ],
}

const ENVELOPE = {
  docId: DOC_ID,
  sessionId: SESSION_ID,
  messageId: MESSAGE_ID,
  revision: 2,
  baseRevision: 1,
  batchId: BATCH_ID,
  contentHash: 'h2',
  ts: '2026-01-01T00:00:01Z',
}

const frame = (type: string, data: Record<string, unknown> = {}) =>
  JSON.stringify({ type, conversation_id: SESSION_ID, seq: 0, ts: Date.now(), data })

interface Call {
  method: string
  path: string
  body: string
}

interface StubOptions {
  /** 前 N 次 commit 返回 500，用于验证失败后待提交队列不丢。 */
  failFirstCommits?: number
  /** 注入一条网页参考来源，用于真实渲染字号量测。 */
  withReferenceSource?: boolean
  /** 注入 AI committed 帧，进入 Diff Mode 验证导出阻断。 */
  withReviewNotice?: boolean
  /** 让 commit 回包延迟，验证提交途中继续输入仍会收敛为最终末态。 */
  delayCommitMs?: number
  /** 包含有序列表与表格，用于版式契约量测。 */
  withRichContent?: boolean
}

async function stubAll(page: Page, calls: Call[], options: StubOptions = {}) {
  let settled = false
  let commitCount = 0
  await page.route('**/api/**', async (route) => {
    const request = route.request()
    const url = new URL(request.url())
    const path = url.pathname
    const body = request.postData() ?? ''
    calls.push({ method: request.method(), path, body })
    const json = (data: unknown) =>
      route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(data) })

    if (path === '/api/workspaces') {
      return json({ workspaces: [{ id: 'default', name: '默认工作区' }] })
    }
    if (path === '/api/sessions') {
      return json({
        items: [{ id: SESSION_ID, title: '文稿测试', created_at: '2026-01-01T00:00:00Z' }],
        has_more: false,
      })
    }
    if (path === `/api/sessions/${SESSION_ID}`) {
      return json({ id: SESSION_ID, message_count: 1, expert_state: emptyExpertState })
    }
    if (path === `/api/sessions/${SESSION_ID}/messages`) {
      return json([{
        id: MESSAGE_ID,
        role: 'assistant',
        content: options.withReferenceSource
          ? '原告民族、身份证号、住所地、电话；被告性别、身份证号、住址。'
          : '已生成文稿',
        timestamp: '2026-01-01T00:00:00Z',
        ...(options.withReferenceSource ? {
          reference_sources: [{
            kind: 'web', title: '中华人民共和国民法典（第六百六十七条）',
            url: 'https://npc.gov.cn/x', year: 2020,
          }],
        } : {}),
        output_files: [PDOC_PATH],
        document_refs: [{
          docId: DOC_ID,
          revision: 1,
          messageId: MESSAGE_ID,
          batchId: BATCH_ID,
        }],
      }])
    }
    if (path === `/api/conversations/${SESSION_ID}/sync`) {
      return json({ settled_seq: 0, run_state: 'idle', messages: [], has_more: false })
    }
    if (path === '/api/files/raw') {
      return route.fulfill({ status: 200, contentType: 'text/plain', body: '# 起诉状\n\n甲方与乙方。' })
    }
    if (path === `/api/sessions/${SESSION_ID}/documents/${DOC_ID}`) {
      return json({
        doc: DOC,
        content: options.withRichContent ? RICH_CONTENT : CONTENT,
        revision: 1,
        contentHash: 'h1',
        pendingBatchId: settled ? null : BATCH_ID,
      })
    }
    if (path === `/api/sessions/${SESSION_ID}/documents/${DOC_ID}/commit`) {
      commitCount += 1
      if (options.delayCommitMs) {
        await new Promise((resolve) => setTimeout(resolve, options.delayCommitMs))
      }
      if (commitCount <= (options.failFirstCommits ?? 0)) {
        return route.fulfill({
          status: 500,
          contentType: 'application/json',
          body: JSON.stringify({ detail: { code: 'INTERNAL', message: '服务端暂时不可用' } }),
        })
      }
      return json({
        result: { revision: 2, contentHash: 'h2' },
        envelope: ENVELOPE,
      })
    }
    if (path === `/api/sessions/${SESSION_ID}/documents/${DOC_ID}/confirm`) {
      settled = true
      return json({
        batch: {
          id: BATCH_ID, docId: DOC_ID, messageId: MESSAGE_ID, baseRevision: 0,
          eventSeqs: [1], status: 'confirmed', openedAt: '2026-01-01T00:00:00Z', closedAt: null,
        },
        envelope: ENVELOPE,
      })
    }
    if (path === `/api/sessions/${SESSION_ID}/documents/${DOC_ID}/revert`) {
      return json({ outcome: 'reverted', result: { revision: 2, contentHash: 'h2' }, envelope: ENVELOPE })
    }
    if (path === `/api/sessions/${SESSION_ID}/documents/${DOC_ID}/events`) {
      return json({ docId: DOC_ID, headRevision: 1, events: [] })
    }
    if (path === `/api/sessions/${SESSION_ID}/documents/${DOC_ID}/quotes`) {
      return json({ quote: { quoteId: 'quote_e2e_001' } })
    }
    if (path === `/api/sessions/${SESSION_ID}/documents/quotes/quote_e2e_001`) {
      return json({
        quote: {
          quoteId: 'quote_e2e_001', docId: DOC_ID, sessionId: SESSION_ID,
          nodeIds: ['n_2'], baseRevision: 1, contentHash: 'h1',
          createdAt: '2026-01-01T00:00:00Z',
        },
        docId: DOC_ID,
        preview: '甲方与乙方就违约责任约定如下。',
        baseRevision: 1,
        currentRevision: 1,
        drift: false,
      })
    }
    if (path === `/api/sessions/${SESSION_ID}/documents/${DOC_ID}/export`) {
      return route.fulfill({
        status: 200,
        contentType: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
        body: Buffer.from('PK\x03\x04fake-docx'),
      })
    }
    if (path === '/api/experts' || path === '/api/skills' || path === '/api/skills/list') {
      return json([])
    }
    return json({})
  })

  await page.routeWebSocket('**/api/ws', (ws) => {
    setTimeout(() => ws.send(frame('hello')), 30)
    ws.onMessage((message) => {
      if (String(message).includes('"identify"')) {
        ws.send(frame('ready', { conversations: [], protocol_version: 1 }))
        if (options.withReviewNotice) {
          setTimeout(() => ws.send(frame('document.committed', {
            conversationId: SESSION_ID,
            envelope: { ...ENVELOPE, revision: 2 },
            actor: 'ai',
            kind: 'patch',
            patches: [{ op: 'set_text', nodeId: 'n_2', text: 'AI 修订正文' }],
          })), 120)
        }
      }
    })
  })
}

async function openWithHistory(page: Page) {
  await page.addInitScript(
    ({ authKey, sessionId }) => {
      localStorage.setItem(authKey, JSON.stringify({
        token: 'e2e-token', userId: 'e2e-user', nickname: '测试用户',
      }))
      localStorage.setItem('prismclaw-active-conv', sessionId)
    },
    { authKey: AUTH_KEY, sessionId: SESSION_ID },
  )
  await page.goto('/')
}

test.describe('PrismDoc 右栏编辑态', () => {
  test('历史回放自动挂载文稿：编辑器 / 版本 / 导出按钮 / 审阅按钮', async ({ page }) => {
    const calls: Call[] = []
    await stubAll(page, calls)
    await openWithHistory(page)

    // C1：非文件卡片，直接进 view=document 编辑态
    await expect(page.locator('.prismdoc-panel')).toBeVisible({ timeout: 15000 })
    await expect(page.getByText('起诉状', { exact: true }).first()).toBeVisible()
    await expect(page.getByText('版本 1', { exact: true })).toBeVisible()

    // GET /documents/{id} 真的被调用（不是靠 WS 帧猜内容）
    await expect.poll(() => calls.some(
      (c) => c.method === 'GET' && c.path.endsWith(`/documents/${DOC_ID}`),
    )).toBe(true)

    // P2-02：Tiptap 编辑框可编辑
    const editor = page.locator('.prismdoc-editor')
    await expect(editor).toBeVisible()
    await expect(editor).toHaveAttribute('contenteditable', 'true')

    // §9：导出按钮在工具栏右侧
    await expect(page.getByRole('button', { name: '导出 Word', exact: true })).toBeVisible()
    await expect(page.getByRole('button', { name: 'PDF', exact: true })).toHaveCount(0)

    // 工具栏与底部状态栏（设计图：撤销/加粗/标题级别/字符数）
    await expect(page.getByRole('button', { name: '撤销', exact: true })).toBeVisible()
    await expect(page.getByRole('button', { name: '加粗', exact: true })).toBeVisible()
    await expect(page.getByRole('button', { name: '标题级别' })).toBeVisible()
    // 向官方模板看齐补齐的控件；Code Block / 图片 / 上下标 / 主题按裁决不出现
    await expect(page.getByRole('button', { name: '列表', exact: true })).toBeVisible()
    await expect(page.getByRole('button', { name: '斜体', exact: true })).toBeVisible()
    await expect(page.getByRole('button', { name: '行内代码', exact: true })).toBeVisible()
    await expect(page.getByRole('button', { name: '高亮', exact: true })).toBeVisible()
    await expect(
      page.getByRole('button', { name: '高亮', exact: true }).locator('svg path[fill-rule="evenodd"]'),
    ).toHaveCount(1)
    await expect(page.getByRole('button', { name: '对齐', exact: true })).toBeVisible()
    await expect(page.getByRole('button', { name: '引用块', exact: true })).toBeVisible()
    await expect(page.getByRole('toolbar', { name: '文稿工具栏' })).toBeVisible()
    await expect(page.getByRole('button', { name: '上标', exact: true })).toHaveCount(0)
    await expect(page.getByRole('button', { name: '下标', exact: true })).toHaveCount(0)
    await expect(page.getByRole('button', { name: '主题切换', exact: true })).toHaveCount(0)
    await expect(page.getByText(/\d+ 字符/)).toBeVisible()

    // §7.2：有 pending 批次时应能 Confirm / Reject（底部中央浮条）
    await expect(page.getByRole('button', { name: '全部接受', exact: true })).toBeVisible()
    await expect(page.getByRole('button', { name: '全部拒绝', exact: true })).toBeVisible()
  })

  test('排版设置默认页面视图与导出一致，阅读偏好只在阅读模式生效', async ({ page }) => {
    const calls: Call[] = []
    await stubAll(page, calls)
    await openWithHistory(page)
    const editor = page.locator('.prismdoc-editor')
    const host = page.locator('.prismdoc-editor-host')
    await expect(editor).toBeVisible({ timeout: 15000 })

    await expect(host).not.toHaveClass(/-pdoc-reading/)
    await expect(editor).toHaveCSS('font-size', '18.6667px')
    await expect(editor).toHaveCSS('line-height', '32.6667px')
    await expect(editor).toHaveCSS('padding-top', '96px')
    const pageTokens = await editor.evaluate((el) => {
      const style = getComputedStyle(el)
      return {
        width: style.getPropertyValue('--pdoc-page-width').trim(),
        contentWidth: style.getPropertyValue('--pdoc-content-width').trim(),
      }
    })
    expect(pageTokens).toEqual({ width: '793.7008px', contentWidth: '601.7008px' })
    await expect(editor).toHaveCSS('font-family', /FangSong|仿宋|Songti/)
    await expect(editor.locator('p').first()).toHaveCSS('text-indent', '37.3333px')
    await expect(editor.locator('p').first()).toHaveCSS('text-align', 'justify')

    await page.getByRole('button', { name: '排版设置', exact: true }).click()
    const panel = page.getByRole('dialog', { name: '排版设置' })
    await expect(panel).toBeVisible()
    await expect(page.getByRole('button', { name: '页面视图', exact: true }))
      .toHaveAttribute('data-on', 'true')
    await expect(page.getByRole('button', { name: '阅读模式', exact: true }))
      .toHaveAttribute('data-on', 'false')

    await page.getByRole('button', { name: '阅读模式', exact: true }).click()
    await expect(host).toHaveClass(/-pdoc-reading/)
    await page.getByRole('button', { name: '无衬线字体', exact: true }).click()
    await expect(host).toHaveClass(/-pdoc-sans/)

    const before = calls.filter((c) => c.method === 'POST' && c.path.endsWith('/commit')).length
    await page.getByRole('button', { name: '首行缩进', exact: true }).click()
    await expect(host).not.toHaveClass(/-pdoc-indent/)
    expect(calls.filter((c) => c.method === 'POST' && c.path.endsWith('/commit')).length).toBe(before)

    await page.getByRole('button', { name: '页面视图', exact: true }).click()
    await expect(host).not.toHaveClass(/-pdoc-reading/)
  })

  test('页面视图有序列表与表格共用导出契约', async ({ page }) => {
    const calls: Call[] = []
    await stubAll(page, calls, { withRichContent: true })
    await openWithHistory(page)
    const editor = page.locator('.prismdoc-editor')
    await expect(editor).toBeVisible({ timeout: 15000 })

    const items = page.locator('.prismdoc-editor ol > li')
    await expect(items.first()).toHaveAttribute('data-cn-number', '十')
    await expect(items.nth(1)).toHaveAttribute('data-cn-number', '十一')
    await expect(items.first()).toHaveCSS('text-indent', '37.3333px')
    await expect(editor.locator('ol ol > li').first()).toHaveAttribute('data-cn-number', '一')
    const marker = await items.first().evaluate((el) => getComputedStyle(el, '::before').content)
    expect(marker).toContain('十')

    await expect(editor.locator('th')).toHaveCSS('background-color', 'rgb(249, 249, 249)')
    await expect(editor.locator('td').first()).toHaveCSS('background-color', 'rgb(255, 255, 255)')
    await expect(editor.locator('td').nth(1)).toHaveCSS('background-color', 'rgb(249, 249, 249)')
    await expect(editor.locator('th')).toHaveCSS('padding-top', '10.6667px')
    await expect(editor.locator('th')).toHaveCSS('border-top-color', 'rgb(231, 231, 231)')
  })

  test('用户手改走 commit(user)，防抖后只提交一次', async ({ page }) => {
    const calls: Call[] = []
    await stubAll(page, calls)
    await openWithHistory(page)
    const editor = page.locator('.prismdoc-editor')
    await expect(editor).toBeVisible({ timeout: 15000 })

    await editor.click()
    await page.keyboard.type('新增一段约定')
    await expect.poll(
      () => calls.filter((c) => c.method === 'POST' && c.path.endsWith('/commit')).length,
      { timeout: 5000 },
    ).toBe(1)

    const commit = calls.find((c) => c.method === 'POST' && c.path.endsWith('/commit'))
    const payload = JSON.parse(commit?.body ?? '{}') as {
      actor?: string
      baseRevision?: number
      patches?: Array<{ op?: string }>
    }
    expect(payload.actor).toBe('user')
    expect(payload.baseRevision).toBe(1)
    expect(payload.patches?.length).toBeGreaterThan(0)
    await expect(page.getByText('已保存', { exact: true })).toBeVisible()
  })

  // 断链回归：真实 AI commit 帧进入 Diff Mode 后，settleDraft 会以 review-mode
  // 拒绝发送 / 导出；该守卫不得挡住结算按钮自身的 confirm / revert。
  for (const [label, api] of [['全部接受', 'confirm'], ['全部拒绝', 'revert']] as const) {
    test(`Diff Mode 下点击${label}仍走 ${api}`, async ({ page }) => {
      const calls: Call[] = []
      await stubAll(page, calls, { withReviewNotice: true })
      await openWithHistory(page)
      await expect(page.locator('.prismdoc-panel')).toBeVisible({ timeout: 15000 })
      await expect(page.getByText(/已进入 Diff Mode/)).toBeVisible()

      await page.getByRole('button', { name: label, exact: true }).click()
      await expect.poll(() => calls.some(
        (c) => c.method === 'POST' && c.path.endsWith(`/${api}`),
      )).toBe(true)
      await expect(page.getByText(/已进入 Diff Mode/)).toHaveCount(0)
    })
  }

  test('全部接受走 confirm；引用到会话走 quotes 并插入 doc chip', async ({ page }) => {
    const calls: Call[] = []
    await stubAll(page, calls)
    await openWithHistory(page)
    await expect(page.locator('.prismdoc-panel')).toBeVisible({ timeout: 15000 })

    await page.getByRole('button', { name: '全部接受', exact: true }).click()
    await expect.poll(() => calls.some(
      (c) => c.method === 'POST' && c.path.endsWith('/confirm'),
    )).toBe(true)

    // 段落标记：全选顶层块 → 浮动「引用到会话」→ 服务端只读快照 → 输入框 doc chip
    const editor = page.locator('.prismdoc-editor')
    await editor.click()
    await page.keyboard.press('ControlOrMeta+A')
    const quoteBtn = page.getByRole('button', { name: /引用到会话/ })
    await expect(quoteBtn).toBeVisible({ timeout: 5000 })
    await quoteBtn.click()
    await expect.poll(() => calls.some(
      (c) => c.method === 'POST' && c.path.endsWith('/quotes'),
    )).toBe(true)
    const quoteCall = calls.find((c) => c.method === 'POST' && c.path.endsWith('/quotes'))
    const quoteBody = JSON.parse(quoteCall?.body ?? '{}') as {
      nodeIds?: string[]
      baseRevision?: number
    }
    expect(quoteBody.nodeIds?.length).toBeGreaterThan(0)
    expect(quoteBody.baseRevision).toBe(1)
    await expect(page.locator('[data-chip][data-kind="doc"]')).toHaveCount(1)

    // 关闭 × 不得压住文字：文字右缘必须落在 × 左缘左侧（修复前二者重叠）
    const noOverlap = await page.locator('[data-chip][data-kind="doc"]').evaluate((el) => {
      const label = el.querySelector('.input-chip-label')?.getBoundingClientRect()
      const remove = el.querySelector('.input-chip-remove')?.getBoundingClientRect()
      return label && remove ? label.right <= remove.left : false
    })
    expect(noOverlap).toBe(true)

    // 悬浮预览：卡片仍只带 quoteId，正文按 id 从服务端只读快照取。
    const chip = page.locator('[data-chip][data-kind="doc"]')
    expect(await chip.getAttribute('data-value')).toBe('quote_e2e_001')
    expect(await chip.getAttribute('title')).toBeNull()
    // 色块直接显示引用摘要与字数（目标稿），不再只写「文稿引用」
    await expect(chip.locator('.input-chip-label'))
      .toHaveText('甲方与乙方就违约责任... (15字)')

    // 引文色块与技能色块共用系统胶囊：999px 圆角、--c-surface-2 填充、无描边。
    const chipStyle = await chip.evaluate((el) => {
      const cs = getComputedStyle(el)
      const probe = document.createElement('span')
      probe.className = 'input-chip'
      probe.dataset.chip = ''
      probe.dataset.kind = 'skill'
      el.parentElement?.appendChild(probe)
      const skillBg = getComputedStyle(probe).backgroundColor
      const skillRadius = getComputedStyle(probe).borderRadius
      probe.remove()
      return {
        bg: cs.backgroundColor, skillBg,
        radius: cs.borderRadius, skillRadius,
        borderColor: cs.borderTopColor,
      }
    })
    expect(chipStyle.radius).toBe(chipStyle.skillRadius)
    expect(chipStyle.bg).toBe(chipStyle.skillBg)
    expect(chipStyle.bg).not.toBe('rgba(0, 0, 0, 0)')
    await expect(chip.locator('svg.chip-icon-doc path'))
      .toHaveAttribute('d', /M512 298\.666667/)

    await chip.hover()
    const preview = page.locator('.doc-chip-preview')
    await expect(preview).toBeVisible({ timeout: 5000 })
    await expect(preview.locator('.doc-chip-preview-body'))
      .toHaveText('甲方与乙方就违约责任约定如下。')
    await expect.poll(() => calls.some(
      (c) => c.method === 'GET' && c.path.endsWith('/quotes/quote_e2e_001'),
    )).toBe(true)
    await page.locator('.prismdoc-panel').hover()
    await expect(preview).toHaveCount(0)
  })

  test('引用按钮只在真实文本选区出现，普通点击文档不弹出', async ({ page }) => {
    const calls: Call[] = []
    await stubAll(page, calls)
    await openWithHistory(page)
    await expect(page.locator('.prismdoc-panel')).toBeVisible({ timeout: 15000 })

    const editor = page.locator('.prismdoc-editor')
    const quoteBtn = page.getByRole('button', { name: /引用到会话/ })

    // 普通点击只落折叠光标，不得弹出引用按钮。
    await editor.locator('p').first().click()
    await expect(quoteBtn).toHaveCount(0)

    // 真正选中文本后才弹出。
    await page.keyboard.press('ControlOrMeta+A')
    await expect(quoteBtn).toBeVisible({ timeout: 5000 })

    // 再次点击把选区收回折叠态，按钮必须消失。
    await editor.locator('p').first().click()
    await expect(quoteBtn).toHaveCount(0)
  })

  test('Word 导出按钮触发 export 端点', async ({ page }) => {
    const calls: Call[] = []
    await stubAll(page, calls)
    await openWithHistory(page)
    await expect(page.locator('.prismdoc-panel')).toBeVisible({ timeout: 15000 })

    await page.getByRole('button', { name: '导出 Word', exact: true }).click()
    await expect.poll(() => calls.some(
      (c) => c.method === 'POST' && c.path.endsWith('/export'),
    )).toBe(true)
    const exportCall = calls.find((c) => c.method === 'POST' && c.path.endsWith('/export'))
    expect(JSON.parse(exportCall?.body ?? '{}')).toMatchObject({ format: 'docx' })
  })

  test('输入后立即导出：先把末态提交成 HEAD，再调用 export', async ({ page }) => {
    const calls: Call[] = []
    await stubAll(page, calls)
    await openWithHistory(page)
    const editor = page.locator('.prismdoc-editor')
    await expect(editor).toBeVisible({ timeout: 15000 })

    await editor.click()
    await page.keyboard.press('End')
    await page.keyboard.type('导出前末态')

    // 防抖窗口内直接导出：doExport 必须清 timer、先 flush，再 export。
    await page.getByRole('button', { name: '导出 Word', exact: true }).click()
    await expect.poll(() => calls.some(
      (c) => c.method === 'POST' && c.path.endsWith('/export'),
    )).toBe(true)

    const commits = calls.filter((c) => c.method === 'POST' && c.path.endsWith('/commit'))
    expect(commits.length).toBe(1)
    expect(commits[0].body).toContain('导出前末态')
    const commitIndex = calls.indexOf(commits[0])
    const exportIndex = calls.findIndex((c) => c.method === 'POST' && c.path.endsWith('/export'))
    expect(commitIndex).toBeLessThan(exportIndex)
  })

  test('commit 失败时导出阻断，不拿旧 HEAD 冒充当前文稿', async ({ page }) => {
    const calls: Call[] = []
    await stubAll(page, calls, { failFirstCommits: 99 })
    await openWithHistory(page)
    const editor = page.locator('.prismdoc-editor')
    await expect(editor).toBeVisible({ timeout: 15000 })

    await editor.click()
    await page.keyboard.press('End')
    await page.keyboard.type('未保存改动')
    await expect(page.getByText('服务端暂时不可用', { exact: true })).toBeVisible({ timeout: 5000 })

    await page.getByRole('button', { name: '导出 Word', exact: true }).click()
    await expect(page.getByText('文稿尚未保存，导出已取消', { exact: true })).toBeVisible({ timeout: 5000 })
    expect(calls.some((c) => c.method === 'POST' && c.path.endsWith('/export'))).toBe(false)
  })

  test('Diff Mode 是审阅派生视图，导出必须阻断', async ({ page }) => {
    const calls: Call[] = []
    await stubAll(page, calls, { withReviewNotice: true })
    await openWithHistory(page)
    await expect(page.getByText(/已进入 Diff Mode/)).toBeVisible({ timeout: 15000 })

    await page.getByRole('button', { name: '导出 Word', exact: true }).click()
    await expect(page.getByText('审阅视图不是交付内容，请先全部接受或全部拒绝后再导出', { exact: true }))
      .toBeVisible({ timeout: 5000 })
    expect(calls.some((c) => c.method === 'POST' && c.path.endsWith('/export'))).toBe(false)
  })

  test('commit 首次失败后继续编辑，第一次改动不丢（末态重算）', async ({ page }) => {
    const calls: Call[] = []
    await stubAll(page, calls, { failFirstCommits: 1 })
    await openWithHistory(page)
    await expect(page.locator('.prismdoc-panel')).toBeVisible({ timeout: 15000 })

    // 第一次改动只落在标题块 n_1
    const heading = page.locator('.prismdoc-editor h1')
    await expect(heading).toBeVisible()
    await heading.click()
    await page.keyboard.press('End')
    await page.keyboard.type('（修订）')

    await expect.poll(
      () => calls.filter((c) => c.method === 'POST' && c.path.endsWith('/commit')).length,
      { timeout: 5000 },
    ).toBe(1)
    // 坐实 500 已进入 UI 失败态，而不是请求还在飞行
    await expect(page.getByText('服务端暂时不可用', { exact: true })).toBeVisible({ timeout: 5000 })

    // 第二次改动落在另一个顶层块 n_2：失败时基准不推进、末态保留，
    // 重算 diff 必须同时带出 n_1 与 n_2（原 bug 只带 n_2）。
    const paragraph = page.locator('.prismdoc-editor p').first()
    await paragraph.click()
    await page.keyboard.press('End')
    await page.keyboard.type('补充条款。')

    await expect.poll(
      () => calls.filter((c) => c.method === 'POST' && c.path.endsWith('/commit')).length,
      { timeout: 5000 },
    ).toBe(2)

    const commits = calls.filter((c) => c.method === 'POST' && c.path.endsWith('/commit'))
    const parse = (c: Call) => JSON.parse(c.body) as {
      baseRevision?: number
      patches?: Array<{ op?: string; nodeId?: string }>
    }
    const ids1 = new Set((parse(commits[0]).patches ?? []).map((p) => p.nodeId))
    const second = parse(commits[1])
    const ids2 = new Set((second.patches ?? []).map((p) => p.nodeId))

    expect(ids1.has('n_1')).toBe(true)
    expect(ids2.has('n_2')).toBe(true)
    // 关键断言：第一次未落库的改动随末态一起被重算进下一批
    expect(ids2.has('n_1')).toBe(true)
    // 失败不推进本地 revision，仍以服务端 HEAD 为 base
    expect(second.baseRevision).toBe(1)
    await expect(page.getByText('已保存', { exact: true })).toBeVisible()
  })

  test('新增块逐字输入只提交一次 insert；首次失败后重算 diff 不重复插入', async ({ page }) => {
    const calls: Call[] = []
    await stubAll(page, calls, { failFirstCommits: 1 })
    await openWithHistory(page)
    await expect(page.locator('.prismdoc-panel')).toBeVisible({ timeout: 15000 })

    // Enter 新建一个顶层块（ID 在编辑器落定时生成），再逐字输入：防抖窗口内
    // 每次 onUpdate 只覆盖末态，到期对服务端基准重算一次 diff。
    const paragraph = page.locator('.prismdoc-editor p').first()
    await paragraph.click()
    await page.keyboard.press('End')
    await page.keyboard.press('Enter')
    await page.keyboard.type('第一段')

    await expect.poll(
      () => calls.filter((c) => c.method === 'POST' && c.path.endsWith('/commit')).length,
      { timeout: 5000 },
    ).toBe(1)
    const commitsOf = () => calls.filter((c) => c.method === 'POST' && c.path.endsWith('/commit'))
    const parsePatches = (c: Call) => (JSON.parse(c.body) as {
      baseRevision?: number
      patches?: Array<{
        op?: string
        nodes?: Array<{
          attrs?: { nodeId?: string }
          content?: Array<{ text?: string }>
        }>
      }>
    }).patches ?? []

    // 关键：逐字输入不能累积成 N 个 insert_after（否则服务端会插入 N 个段落）。
    const first = parsePatches(commitsOf()[0])
    expect(first.length).toBe(1)
    expect(first[0].op).toBe('insert_after')
    expect(first[0].nodes?.length).toBe(1)
    // 身份在编辑器落定时生成：服务端无需提交后再回拉新块 ID，也就没有
    // 回拉窗口吞掉防抖末态的机会。
    expect(first[0].nodes?.[0]?.attrs?.nodeId).toMatch(/^n_\d+$/)

    await expect(page.getByText('服务端暂时不可用', { exact: true })).toBeVisible({ timeout: 5000 })

    // 失败后不归还队列，只保留末态；继续输入后重算一次 diff，
    // 仍是 1 个 insert_after 且携带完整文本。
    await page.keyboard.type('追加')
    await expect.poll(() => commitsOf().length, { timeout: 5000 }).toBe(2)
    const secondBody = JSON.parse(commitsOf()[1].body) as { baseRevision?: number }
    const second = parsePatches(commitsOf()[1])
    const inserts = second.filter((p) => p.op === 'insert_after')
    expect(inserts.length).toBe(1)
    const texts = inserts.flatMap((p) => (p.nodes ?? [])
      .flatMap((n) => n.content ?? []).map((t) => t.text ?? ''))
    expect(texts).toEqual(['第一段追加'])
    expect(secondBody.baseRevision).toBe(1)
    await expect(page.getByText('已保存', { exact: true })).toBeVisible()
  })

  test('提交回包未返回时继续输入：二次提交携带最终末态', async ({ page }) => {
    const calls: Call[] = []
    const commitResponses: number[] = []
    page.on('response', (response) => {
      if (response.url().includes(`/documents/${DOC_ID}/commit`)) commitResponses.push(Date.now())
    })
    await stubAll(page, calls, { delayCommitMs: 600 })
    await openWithHistory(page)
    await expect(page.locator('.prismdoc-panel')).toBeVisible({ timeout: 15000 })

    const paragraph = page.locator('.prismdoc-editor p').first()
    await paragraph.click()
    await page.keyboard.press('End')
    await page.keyboard.type('甲')
    const commitsOf = () => calls.filter((c) => c.method === 'POST' && c.path.endsWith('/commit'))
    await expect.poll(() => commitsOf().length, { timeout: 5000 }).toBe(1)

    // 第一次 commit 回包还在路上；这段输入必须被结算循环看见并再次提交。
    await page.keyboard.type('乙')
    // 第一次回包落地后必须立刻进入第二次提交，而不是等下一次防抖；
    // 这也保证 UI 不会提前显示「已保存」。
    await expect.poll(() => commitResponses.length, { timeout: 5000 }).toBe(1)
    await expect.poll(() => commitsOf().length, { timeout: 120 }).toBe(2)
    await expect(page.getByText('保存中…', { exact: true })).toBeVisible()
    await expect(page.getByText('已保存', { exact: true })).toHaveCount(0)

    const parseTexts = (call: Call): string => {
      const body = JSON.parse(call.body) as {
        patches?: Array<{
          op?: string
          node?: { content?: Array<{ text?: string }> }
          nodes?: Array<{ content?: Array<{ text?: string }> }>
        }>
      }
      return (body.patches ?? []).flatMap((p) => [
        ...(p.node?.content ?? []), ...(p.nodes ?? []).flatMap((n) => n.content ?? []),
      ]).map((t) => t.text ?? '').join('')
    }
    expect(parseTexts(commitsOf()[0])).toContain('甲')
    expect(parseTexts(commitsOf()[1])).toContain('甲乙')
    await expect(page.getByText('已保存', { exact: true })).toBeVisible()
  })


  test('高亮 / 斜体 / 行内代码进入 commit patch，不被 diff 丢弃', async ({ page }) => {
    const calls: Call[] = []
    await stubAll(page, calls)
    await openWithHistory(page)
    await expect(page.locator('.prismdoc-panel')).toBeVisible({ timeout: 15000 })

    const editor = page.locator('.prismdoc-editor')
    await editor.click()
    await page.keyboard.press('ControlOrMeta+A')
    await page.getByRole('button', { name: '高亮', exact: true }).click()
    await page.getByRole('button', { name: '斜体', exact: true }).click()

    await expect.poll(
      () => calls.filter((c) => c.method === 'POST' && c.path.endsWith('/commit')).length,
      { timeout: 5000 },
    ).toBe(1)
    const commit = calls.find((c) => c.method === 'POST' && c.path.endsWith('/commit'))
    const body = commit?.body ?? ''
    expect(body).toContain('"highlight"')
    expect(body).toContain('"italic"')
    await expect(page.getByText('已保存', { exact: true })).toBeVisible()
  })


})

test.describe('参考来源卡片', () => {
  test('来源标题与正文同字号（--fs-md = 14px），不用 semibold 放大视觉', async ({ page }) => {
    const calls: Call[] = []
    await stubAll(page, calls, { withReferenceSource: true })
    await openWithHistory(page)
    await page.getByText(/参考来源 1 篇/).click()
    const body = page.getByText('原告民族、身份证号、住所地、电话', { exact: false }).first()
    const title = page.getByText('中华人民共和国民法典（第六百六十七条）')
    await expect(title).toBeVisible()
    const bodyFont = await body.evaluate((el) => getComputedStyle(el).fontSize)
    const titleFont = await title.evaluate((el) => getComputedStyle(el).fontSize)
    expect(titleFont).toBe(bodyFont)
    expect(titleFont).toBe('14px')
  })
})

test.describe('官方工具栏外壳与引用块', () => {
  test('引用块按钮把段落包成 blockquote 并进入 commit', async ({ page }) => {
    const calls: Call[] = []
    await stubAll(page, calls)
    await openWithHistory(page)
    const editor = page.locator('.prismdoc-editor')
    await expect(editor).toBeVisible({ timeout: 15000 })

    await expect(page.getByRole('toolbar', { name: '文稿工具栏' })).toBeVisible()
    const quoteBtn = page.getByRole('button', { name: '引用块', exact: true })
    await expect(quoteBtn).toBeVisible()
    await expect(page.getByRole('button', { name: '上标', exact: true })).toHaveCount(0)

    await editor.locator('p').last().click()
    await quoteBtn.click()

    await expect.poll(
      () => calls.filter((c) => c.method === 'POST' && c.path.endsWith('/commit')).length,
      { timeout: 5000 },
    ).toBe(1)
    const body = calls.find((c) => c.method === 'POST' && c.path.endsWith('/commit'))?.body ?? ''
    // 这里断言 diff 契约本身，不依赖 stub 回显提交后的内容。
    const patches = JSON.parse(body).patches as Array<{ op: string; nodeId?: string }>
    expect(patches.some((x) => x.op === 'delete' && x.nodeId === 'n_2')).toBe(true)
    expect(patches.some((x) => x.op === 'insert_after' && x.nodeId === 'n_1')).toBe(true)
    expect(body).toContain('"blockquote"')
  })
})

test.describe('官方工具栏外壳视觉契约', () => {
  test('floating+plain 不引入白底，每一行都水平居中', async ({ page }) => {
    const calls: Call[] = []
    await stubAll(page, calls)
    await openWithHistory(page)
    await expect(page.locator('.prismdoc-panel')).toBeVisible({ timeout: 15000 })

    const m = await page.evaluate(() => {
      const cs = (el: Element) => getComputedStyle(el as HTMLElement)
      const panel = document.querySelector('.prismdoc-panel') as HTMLElement
      const middle = document.querySelector('.app-panel') as HTMLElement | null
      const toolbar = document.querySelector('[role="toolbar"]') as HTMLElement
      const tb = toolbar.getBoundingClientRect()
      // flex-wrap 下 justify-center 作用于每一行；按元素中线分桶度量每行留白。
      const rows = new Map<number, { left: number; right: number }>()
      for (const child of Array.from(toolbar.children) as HTMLElement[]) {
        const r = child.getBoundingClientRect()
        const key = Math.round((r.top + r.height / 2) / 8)
        const cur = rows.get(key) ?? { left: Infinity, right: -Infinity }
        cur.left = Math.min(cur.left, r.left)
        cur.right = Math.max(cur.right, r.right)
        rows.set(key, cur)
      }
      return {
        panelBg: cs(panel).backgroundColor,
        middleBg: middle ? cs(middle).backgroundColor : null,
        toolbarBg: cs(toolbar).backgroundColor,
        toolbarJustify: cs(toolbar).justifyContent,
        toolbarVariant: toolbar.getAttribute('data-variant'),
        toolbarPlain: toolbar.getAttribute('data-plain'),
        groupCount: toolbar.querySelectorAll('[role="group"]').length,
        rows: [...rows.values()].map((r) => ({
          left: Math.round(r.left - tb.left),
          right: Math.round(tb.right - r.right),
        })),
      }
    })
    expect(m.toolbarVariant).toBe('floating')
    expect(m.toolbarPlain).toBe('true')
    expect(m.toolbarBg).toBe('rgba(0, 0, 0, 0)')
    expect(m.toolbarJustify).toBe('center')
    expect(m.groupCount).toBe(3)
    expect(m.middleBg).not.toBeNull()
    expect(m.panelBg).toBe(m.middleBg)
    expect(m.rows.length).toBeGreaterThan(0)
    for (const row of m.rows) {
      expect(Math.abs(row.left - row.right)).toBeLessThan(16)
    }
  })
})


test.describe('导出按钮图标与提示', () => {
  test('Word 带文档图标与 tooltip，PDF 按钮已移除', async ({ page }) => {
    const calls: Call[] = []
    await stubAll(page, calls)
    await openWithHistory(page)
    await expect(page.locator('.prismdoc-panel')).toBeVisible({ timeout: 15000 })

    const word = page.getByRole('button', { name: '导出 Word', exact: true })
    await expect(word).toBeVisible()
    await expect(page.getByRole('button', { name: 'PDF', exact: true })).toHaveCount(0)
    expect(await word.locator('svg').count()).toBeGreaterThan(0)

    await word.hover()
    await expect(page.getByText('导出为 Word', { exact: true })).toBeVisible({ timeout: 5000 })
  })
})
