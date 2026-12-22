import { expect, test } from '@playwright/test'

const SESSION_ID = 'sess-autosend-e2e'
const AUTH_KEY = 'prismclaw.auth'
const AUTH = JSON.stringify({ token: 'e2e-token', userId: 'e2e-user', nickname: '测试用户' })

const emptyExpertState = {
  expert_id: null,
  source: null,
  selected_skill_ids: [],
  unavailable_reason: null,
}

const frame = (type: string, data: Record<string, unknown> = {}) =>
  JSON.stringify({ type, conversation_id: SESSION_ID, seq: 0, ts: Date.now(), data })

function expectSkillPrefillFirst(sent: string, skillId: string, taskStart: string) {
  const marker = `<|skill|${encodeURIComponent(skillId)}|>`
  // 失败时带出实际正文：技能前缀缺失/错位时直接可读，不用二分猜绑定。
  expect(sent.startsWith(`${marker} ${taskStart}`), `sent=${JSON.stringify(sent)}`).toBe(true)
  expect(sent.lastIndexOf(marker)).toBe(0)
}

async function stubApis(
  page: import('@playwright/test').Page,
  options: {
    availableSkills?: string[]
    onSessionCreate?: (expertId: string | null) => void
    degradeExpert?: boolean
  } = {},
) {
  await page.route('**/api/**', async (route) => {
    const request = route.request()
    const path = new URL(request.url()).pathname
    const json = (body: unknown) =>
      route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) })
    if (path === '/api/workspaces') return json({ workspaces: [{ id: 'default', name: '默认工作区' }] })
    // POST 必须先判：同一路径下面还有 GET 列表，顺序反了会把建会话吞成空列表。
    if (path === '/api/sessions' && route.request().method() === 'POST') {
      const body = route.request().postDataJSON() as { expert_id?: string }
      const expertId = body.expert_id ?? null
      options.onSessionCreate?.(expertId)
      return json({
        session_id: SESSION_ID,
        id: SESSION_ID,
        title: '预填测试会话',
        expert_state: expertId && !options.degradeExpert
          ? {
              ...emptyExpertState,
              expert_id: expertId,
              source: 'user',
            }
          : emptyExpertState,
      })
    }
    if (path.startsWith('/api/sessions/') && route.request().method() === 'DELETE') {
      return json({ ok: true })
    }
    if (path === '/api/sessions') return json({ items: [], has_more: false })
    if (path === '/api/experts') return json([])
    if (path === '/api/skills') {
      // 按 owner 分包还原真实目录形状：useCatalogs 令 pluginName = pkg.expert_name，
      // prefill 的 pruneSkillsForExpert 按 pluginName === expertId 剪枝——单包会让
      // 非 contract-dispute-team 专家的技能被误剪。
      const byOwner = new Map<string, Array<{ id: string; name: string; description: string }>>()
      for (const id of options.availableSkills ?? []) {
        const owner = id.includes(':') ? id.slice(0, id.indexOf(':')) : 'base'
        const list = byOwner.get(owner) ?? []
        list.push({ id, name: id, description: '' })
        byOwner.set(owner, list)
      }
      return json([...byOwner].map(([expert_name, skills]) => ({ expert_name, skills })))
    }
    if (path === '/api/files/upload' && request.method() === 'POST') {
      return json({
        files: [{
          original_name: '粘贴合同.md',
          path: 'inbox/粘贴合同.md',
          size_bytes: 128,
          mime_type: 'text/markdown',
        }],
        skipped: [],
      })
    }
    if (path === '/api/skills/list') return json([])
    return json({})
  })
}

/**
 * 只 stub 连接握手，不 stub 用户动作。
 * ready=false 时故意不回 ready 帧，模拟「连接未就绪」，用于 R3 降级路径。
 */
async function stubWs(
  page: import('@playwright/test').Page,
  options: { ready: boolean; onChatSend?: (text: string) => void },
) {
  let readySent = false
  await page.routeWebSocket('**/api/ws', (ws) => {
    setTimeout(() => ws.send(frame('hello')), 30)
    ws.onMessage((message) => {
      const raw = String(message)
      if (raw.includes('"identify"')) {
        if (options.ready) {
          ws.send(frame('ready', { conversations: [], protocol_version: 1 }))
          readySent = true
        }
        return
      }
      if (!options.ready) return
      const data = JSON.parse(raw) as { type?: string; content?: string }
      if (data.type === 'chat.send') options.onChatSend?.(data.content ?? '')
    })
  })
  return () => readySent
}

async function openDraftPage(page: import('@playwright/test').Page) {
  // 域深链只在 navigate 时生效（reload 会被 ChatPage 主动清参），page.goto 正是 navigate。
  await page.goto('/?domain=legal&page=draft')
  await expect(page.getByLabel('文书内容')).toBeVisible()
}

test.describe('autoSend 跨页交接', () => {
  test.beforeEach(async ({ page }) => {
    await page.addInitScript(
      ({ authKey, auth }) => localStorage.setItem(authKey, auth),
      { authKey: AUTH_KEY, auth: AUTH },
    )
    // 默认提供当前绑定契约所需的全部技能（expert.ts skillIdsFor + medical expert.ts）；
    // 缺失技能用例会覆盖此默认值。
    await stubApis(page, {
      availableSkills: [
        'family-team:lit-analyze-claim-basis',
        'legal-document:nonlit-litigation-response',
        'contract-review:nonlit-review-contract',
        'contract-dispute-team:lit-draft-complaint',
        'labor-dispute-team:lit-labor-dispute',
        'translation-med:medical-translation',
        'record-med:panoramic-record-html',
      ],
    })
  })

  test('文书起草点发送 + 连接就绪：自动发出 chat.send，输入框清空', async ({ page }) => {
    const chatContents: string[] = []
    const isReady = await stubWs(page, { ready: true, onChatSend: (t) => chatContents.push(t) })

    await openDraftPage(page)
    // 必须等 WS 真的 ready 再点发送：否则命中 R3 降级分支（只预填），
    // 那是符合规范的行为，但会让本用例测不到自动发送主路径。
    await expect.poll(isReady).toBe(true)

    await page.getByLabel('文书内容').fill('自动发送的起草内容')
    await page.getByRole('button', { name: '发送' }).click()

    await expect.poll(() => chatContents.length).toBe(1)
    expect(chatContents[0]).toContain('自动发送的起草内容')
    await expect(page.getByRole('textbox', { name: /发消息/ })).toHaveText('')
    // 自动发送只应派发一次：若 prefill 被重放，第二次会因「已在流式」落入 outbox，
    // 表现为底部多出一条「队列任务」。stub 的 WS 不发完成帧，isStreaming 会持续为真，
    // 因此任何二次 sendMessage 都会稳定暴露成队列项。
    await expect(page.getByText('队列任务', { exact: true })).toHaveCount(0)
  })

  test('定时任务「通过对话创建」预填：缺省不自动发', async ({ page }) => {
    const chatContents: string[] = []
    const isReady = await stubWs(page, { ready: true, onChatSend: (t) => chatContents.push(t) })

    await page.goto('/')
    await expect.poll(isReady).toBe(true)

    // 真实 UI 路径：侧栏「定时任务」→「新建任务」→「通过对话创建」。
    // 该来源只 setPendingComposerPrefill({text, nonce})，不带 autoSend，应为默认 false。
    await page.getByRole('button', { name: '定时任务' }).click()
    await page.getByRole('button', { name: /新建任务/ }).click()
    await page.getByRole('button', { name: '通过对话创建' }).click()

    await expect(page.getByRole('textbox', { name: /发消息/ })).toContainText(
      '我想创建一个自动化任务',
    )
    expect(chatContents).toEqual([])
  })

  test('文书起草交接：技能已选进咨询框并随正文发送，且新建会话', async ({ page }) => {
    const chatContents: string[] = []
    const isReady = await stubWs(page, { ready: true, onChatSend: (t) => chatContents.push(t) })

    await openDraftPage(page)
    await expect.poll(isReady).toBe(true)

    // 必须真实产生非空 skillIds：切要素式并点案由子标签。
    // 只 fill 文书内容时 docType=null → skillIdsFor 返回 []，既测不到技能交接，
    // 也测不到 handoff 的异步过滤分支（阶段 0 探针 P1–P5 实证）。
    await page.getByRole('tab', { name: '要素式文书' }).click()
    await expect(page.getByLabel('案件情况')).toBeVisible()
    await page.locator('.legal-card__chip').first().click()
    await page.getByLabel('案件情况').fill('起草一份起诉状')
    await page.getByRole('button', { name: '发送' }).click()

    await expect.poll(() => chatContents.length).toBe(1)
    // 技能以 qualified id 编码成卡片标记随正文发送；encodeChip 对 ':' 做 percent-encode。
    expectSkillPrefillFirst(
      chatContents[0],
      'family-team:lit-analyze-claim-basis',
      '起草一份起诉状',
    )
  })

  test('合同审查交接：技能位于任务描述第一行最前', async ({ page }) => {
    const chatContents: string[] = []
    const isReady = await stubWs(page, { ready: true, onChatSend: (text) => chatContents.push(text) })

    await page.goto('/?domain=legal&page=contract_review')
    await expect(page.getByRole('heading', { name: '合同审查', exact: true })).toBeVisible()
    await expect.poll(isReady).toBe(true)
    await page.getByRole('tab', { name: '粘贴文本', exact: true }).click()
    await page.getByLabel('粘贴合同文本').fill('甲方应于交付后三十日内支付合同价款。')
    await page.getByRole('button', { name: '开始审查', exact: true }).click()

    await expect.poll(() => chatContents.length).toBe(1)
    expectSkillPrefillFirst(
      chatContents[0],
      'contract-review:nonlit-review-contract',
      '请审查以下合同。',
    )
    expect(chatContents[0]).toContain('来源名称：粘贴合同.md')
  })

  test('医学翻译交接：技能位于任务描述第一行最前', async ({ page }) => {
    const chatContents: string[] = []
    const isReady = await stubWs(page, { ready: true, onChatSend: (text) => chatContents.push(text) })

    await page.goto('/?domain=medical&page=translate')
    await expect(page.getByRole('heading', { name: '医学翻译', exact: true })).toBeVisible()
    await expect.poll(isReady).toBe(true)
    await page.getByLabel('翻译内容').fill('患者于术后第二天恢复进食。')
    await page.locator('.med-send').click()

    await expect.poll(() => chatContents.length).toBe(1)
    // 任务模板首行是方向指令「中文翻译成English：」，技能标记仍须在最前；
    // taskStart 是其后的正文首句（buildTranslationTaskText 结构，非紧随 marker）。
    const tSent = chatContents[0]
    const tMarker = `<|skill|${encodeURIComponent('translation-med:medical-translation')}|>`
    expect(tSent.startsWith(`${tMarker} 中文翻译成English：`), `sent=${JSON.stringify(tSent)}`).toBe(true)
    expect(tSent).toContain('请翻译我在下方粘贴的医学文本。')
    expect(tSent.lastIndexOf(tMarker)).toBe(0)
    expect(tSent).toContain('患者于术后第二天恢复进食。')
  })

  test('智能病历交接：技能位于任务描述第一行最前', async ({ page }) => {
    const chatContents: string[] = []
    const isReady = await stubWs(page, { ready: true, onChatSend: (text) => chatContents.push(text) })

    await page.goto('/?domain=medical&page=record')
    await expect(page.getByRole('heading', { name: '智能病历', exact: true })).toBeVisible()
    await expect.poll(isReady).toBe(true)
    await page.getByLabel('病历资料').fill('2026-11-08 检验：空腹血糖 8.2 mmol/L。')
    await page.locator('.med-send').click()

    await expect.poll(() => chatContents.length).toBe(1)
    expectSkillPrefillFirst(
      chatContents[0],
      'record-med:panoramic-record-html',
      '请整理我在下方粘贴的病历文本。',
    )
    expect(chatContents[0]).toContain('空腹血糖 8.2 mmol/L')
  })

  test('文书起草点发送 + 连接未就绪：交接等待就绪，不发 chat.send', async ({ page }) => {
    const chatContents: string[] = []
    await stubWs(page, { ready: false, onChatSend: (t) => chatContents.push(t) })

    await openDraftPage(page)
    await page.getByLabel('文书内容').fill('未就绪时发送的内容')
    await page.getByRole('button', { name: '发送' }).click()

    // autoSend 预填在 WS ready 前不消费；不会走 sendMessage 的未就绪错误分支，
    // 也不会发出 chat.send。连接恢复后由 prefill 状态机继续同一次交接。
    await expect(page.getByText('连接未就绪，消息未发送。请等待连接恢复后重试。')).toHaveCount(0)
    await expect(page.getByRole('textbox', { name: /发消息/ })).toHaveText('')
    expect(chatContents).toEqual([])
  })

  test('交接技能不在 /api/skills 清单：取消交接，不建会话也不发送', async ({ page }) => {
    let sessionCreates = 0
    // 覆盖 beforeEach 的默认清单：给一个不含目标技能的空清单。
    await stubApis(page, {
      availableSkills: [],
      onSessionCreate: () => { sessionCreates += 1 },
    })
    const chatContents: string[] = []
    const isReady = await stubWs(page, { ready: true, onChatSend: (t) => chatContents.push(t) })

    await openDraftPage(page)
    await expect.poll(isReady).toBe(true)
    await page.getByRole('tab', { name: '要素式文书' }).click()
    await expect(page.getByLabel('案件情况')).toBeVisible()
    await page.locator('.legal-card__chip').first().click()
    await page.getByLabel('案件情况').fill('缺少技能时不能静默继续')
    await page.getByRole('button', { name: '发送' }).click()

    await expect(page.getByText(/指定技能不可用，交接已取消/)).toBeVisible()
    expect(sessionCreates).toBe(0)
    expect(chatContents).toEqual([])
  })

  test('显式专家被后端降级：取消交接、删除空会话且不发送', async ({ page }) => {
    let sessionCreates = 0
    let sessionDeletes = 0
    await stubApis(page, {
      degradeExpert: true,
      onSessionCreate: () => { sessionCreates += 1 },
    })
    page.on('request', (request) => {
      const url = new URL(request.url())
      if (request.method() === 'DELETE' && url.pathname.endsWith(`/api/sessions/${SESSION_ID}`)) {
        sessionDeletes += 1
      }
    })
    const chatContents: string[] = []
    const isReady = await stubWs(page, { ready: true, onChatSend: (t) => chatContents.push(t) })

    await openDraftPage(page)
    await expect.poll(isReady).toBe(true)
    await page.getByLabel('文书内容').fill('专家不可用时不能静默降级')
    await page.getByRole('button', { name: '发送' }).click()

    await expect(page.getByText(/指定专家不可用，交接已取消/)).toBeVisible()
    await expect.poll(() => sessionDeletes).toBe(1)
    expect(sessionCreates).toBe(1)
    expect(chatContents).toEqual([])
  })

  test('传统文书保持自然语言补全，关键要素缺失时不能绕过', async ({ page }) => {
    const chatContents: string[] = []
    const isReady = await stubWs(page, { ready: true, onChatSend: (t) => chatContents.push(t) })

    await openDraftPage(page)
    await expect.poll(isReady).toBe(true)
    await page.getByRole('tab', { name: '保全文书' }).click()
    await page.getByRole('button', { name: /诉前财产保全申请书/ }).click()

    const prose = page.locator('.legal-sheet__prose')
    await expect(prose).toHaveCSS('white-space', 'pre-wrap')
    await expect(prose).toHaveCSS('line-height', '22px')
    const visible = (await prose.textContent()) ?? ''
    expect(visible).toContain('我是申请人')
    expect(visible).toContain('\n')
    expect(visible).not.toContain('\n\n')
    for (const token of ['姓名或名称', '身份信息', '保全金额', '担保方式', '受诉法院全称', '日期']) {
      await expect(page.getByPlaceholder(token, { exact: true }).first()).toBeVisible()
    }
    for (const forbidden of ['.md', '不得保留', '模板占位符', '<drafting-contract>', '{{']) {
      expect(visible).not.toContain(forbidden)
    }

    await page.getByRole('button', { name: '发送' }).click()
    await expect(page.getByText(/还有 \d+ 处信息未填写/)).toBeVisible()
    await expect(page.getByRole('button', { name: '仍然发送' })).toHaveCount(0)
    expect(chatContents).toEqual([])
  })

  test('24 类传统文书的补全标签短且不含模板原文', async ({ page }) => {
    const docTypes = [
      '民事起诉状', '民事答辩状（一审）', '民事代理词（一审）', '民事反诉状',
      '行政起诉状', '行政复议申请书', '刑事自诉状', '管辖权异议申请书',
      '延期举证申请书', '证据清单', '民事答辩状（二审）', '民事上诉状',
      '民事代理词（二审）', '行政上诉状', '民事再审申请书', '执行申请书',
      '强制执行异议申请书', '律师函', '法律意见书（民事）', '法律意见书（非诉）',
      '诉前财产保全申请书', '诉前证据保全申请书', '诉中财产保全申请书', '诉中证据保全申请书',
    ]
    await stubWs(page, { ready: true })
    await openDraftPage(page)
    for (const docType of docTypes) {
      await page.locator('.legal-card', {
        has: page.locator('.legal-card__title', { hasText: new RegExp(`^${docType}$`) }),
      }).click()
      const prose = page.locator('.legal-sheet__prose')
      const visible = (await prose.textContent()) ?? ''
      expect(visible).toContain('\n')
      expect(visible).not.toContain('\n\n')
      for (const forbidden of ['.md', '不得保留', '模板占位符', '<drafting-contract>', '{{', '{{字段名}}']) {
        expect(visible).not.toContain(forbidden)
      }
      const labels = await page.locator('[data-legal-slot]').evaluateAll((nodes) =>
        nodes.map((node) => (node as HTMLInputElement | HTMLTextAreaElement).placeholder),
      )
      expect(labels.length).toBeGreaterThan(3)
      for (const label of labels) {
        expect(label.length).toBeLessThanOrEqual(16)
      }
    }
  })

  test('补全后发送自然语言正文，不带模板路径或额外话术', async ({ page }) => {
    const chatContents: string[] = []
    const isReady = await stubWs(page, { ready: true, onChatSend: (t) => chatContents.push(t) })

    await openDraftPage(page)
    await expect.poll(isReady).toBe(true)
    await page.getByRole('tab', { name: '保全文书' }).click()
    await page.getByRole('button', { name: /诉前财产保全申请书/ }).click()

    const slots = page.locator('[data-legal-slot]')
    const count = await slots.count()
    expect(count).toBeGreaterThan(8)
    for (let i = 0; i < count; i += 1) {
      await slots.nth(i).fill(`字段${i + 1}`)
    }

    await page.getByRole('button', { name: '发送' }).click()
    await expect.poll(() => chatContents.length).toBe(1)
    const sent = chatContents[0]
    expect(sent).toContain('我是申请人')
    expect(sent).toContain('请据此起草一份诉前财产保全申请书。')
    expect(sent).toContain('\n')
    expect(sent).not.toContain('\n\n')
    for (const forbidden of ['<drafting-contract', '.md', '不得保留', '模板占位符', '{{']) {
      expect(sent).not.toContain(forbidden)
    }
  })

  test('传统文书分类保持单行，左右箭头可滚动且末项可点击', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 1000 })
    await stubWs(page, { ready: true })
    await openDraftPage(page)

    const tablist = page.getByRole('tablist', { name: '文书分类' })
    const left = page.getByRole('button', { name: '向左滚动文书分类' })
    const right = page.getByRole('button', { name: '向右滚动文书分类' })
    const scrollLeft = () => tablist.evaluate((node) => (node as HTMLElement).scrollLeft)
    const rowCount = () =>
      tablist.getByRole('tab').evaluateAll((tabs) => {
        const tops = new Set(tabs.map((tab) => Math.round(tab.getBoundingClientRect().top)))
        return tops.size
      })

    await expect(right).toBeVisible()
    await expect(left).toBeVisible()
    await expect(left).toBeDisabled()
    await expect.poll(rowCount).toBe(1)

    await right.click()
    await expect.poll(scrollLeft).toBeGreaterThan(50)
    await expect.poll(() => right.isDisabled()).toBe(true)
    await expect(left).toBeEnabled()

    await tablist.getByRole('tab', { name: '常用合同' }).click()
    await expect(page.getByRole('button', { name: /买卖合同/ })).toBeVisible()

    await page.setViewportSize({ width: 390, height: 844 })
    await expect.poll(rowCount).toBe(1)
    await expect(right).toBeVisible()
    const layout = await tablist.evaluate((node) => {
      const listRect = node.getBoundingClientRect()
      const card = document.querySelector('.legal-card')
      const cardRect = card?.getBoundingClientRect()
      return {
        listBottom: listRect.bottom,
        cardTop: cardRect?.top ?? 0,
        scrollHeight: (node as HTMLElement).scrollHeight,
        clientHeight: (node as HTMLElement).clientHeight,
      }
    })
    expect(layout.scrollHeight).toBeLessThanOrEqual(layout.clientHeight + 1)
    expect(layout.listBottom).toBeLessThanOrEqual(layout.cardTop)
  })
})
