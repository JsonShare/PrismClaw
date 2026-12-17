import { expect, test, type Page } from '@playwright/test'

const SESSION_ID = 'sess-expert-e2e'
const SKILL_ID = 'writer:draft'
/** 会话专家状态夹具：字段与 src/stores/session.ts 的 ExpertState 对齐。 */
interface ExpertStateFixture {
  expert_id: string | null
  source: string | null
  selected_skill_ids: string[]
  unavailable_reason: string | null
}

const emptyExpertState: ExpertStateFixture = {
  expert_id: null,
  source: null,
  selected_skill_ids: [],
  unavailable_reason: null,
}

/** routeWebSocket 回调里拿到的桩对象；显式声明避免 `let x = null` 被收窄成 null。 */
interface TestSocket {
  send: (data: string) => void
}

const frame = (type: string, data: Record<string, unknown> = {}) =>
  JSON.stringify({ type, conversation_id: SESSION_ID, seq: 0, ts: Date.now(), data })

const userFrame = (type: string, data: Record<string, unknown>) =>
  JSON.stringify({ type, conversation_id: null, seq: 0, ts: Date.now(), data })

test.describe('专家与技能输入区', () => {
  test.beforeEach(async ({ page }) => {
    await page.addInitScript((sessionId) => {
      localStorage.setItem(
        'prismclaw.auth',
        JSON.stringify({ token: 'e2e-token', userId: 'e2e-user', nickname: '测试用户' }),
      )
      localStorage.setItem('prismclaw-active-conv', sessionId)
    }, SESSION_ID)

    await page.routeWebSocket('**/api/ws', (ws) => {
      setTimeout(() => ws.send(frame('hello')), 50)
      ws.onMessage((message) => {
        if (String(message).includes('"identify"')) {
          ws.send(frame('ready', { conversations: [], protocol_version: 1 }))
        }
      })
    })
  })

  test('加号菜单包含上传/引用/专家/技能/连接器，未选专家时无药丸', async ({ page }) => {
    await page.route('**/api/**', async (route) => {
      const path = new URL(route.request().url()).pathname
      const json = (body: unknown) => route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify(body),
      })
      if (path === '/api/workspaces') {
        return json({ workspaces: [{ id: 'default', name: '默认工作区' }] })
      }
      if (path === '/api/sessions') {
        return json({
          items: [{ id: SESSION_ID, title: '专家测试', created_at: '2026-01-01T00:00:00Z' }],
          has_more: false,
        })
      }
      if (path === `/api/sessions/${SESSION_ID}`) {
        return json({ id: SESSION_ID, message_count: 0, expert_state: emptyExpertState })
      }
      if (path === `/api/sessions/${SESSION_ID}/messages`) return json([])
      if (path === '/api/experts' || path === '/api/skills' || path === '/api/skills/list') {
        return json([])
      }
      return json({})
    })

    await page.goto('/')
    await page.getByRole('button', { name: '添加', exact: true }).click()

    const menu = page.getByRole('menu')
    await expect(menu.getByRole('menuitem', { name: '上传文件', exact: true })).toBeVisible()
    await expect(menu.getByRole('menuitem', { name: '引用文件', exact: true })).toBeVisible()
    await expect(menu.getByRole('menuitem', { name: '专家', exact: true })).toBeVisible()
    await expect(menu.getByRole('menuitem', { name: '技能', exact: true })).toBeVisible()
    await expect(menu.getByRole('menuitem', { name: '连接器', exact: true })).toBeVisible()
    // 只有专家与技能是子菜单项，右侧带展开箭头
    await expect(menu.locator('svg.lucide-chevron-right')).toHaveCount(2)

    await expect(page.locator('[data-expert-pill]')).toHaveCount(0)
    const send = page.getByRole('button', { name: '发送', exact: true })
    await expect(send).toBeDisabled()
    await page.getByRole('textbox', { name: /发消息/ }).fill('直接提问')
    await expect(send).toBeEnabled()
  })

  test('/ 与手动技能面板一致，/ 和 @ 浮层均不压入输入卡', async ({ page }) => {
    await page.route('**/api/**', async (route) => {
      const request = route.request()
      const path = new URL(request.url()).pathname
      const json = (body: unknown) => route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify(body),
      })
      if (path === '/api/workspaces') {
        return json({ workspaces: [{ id: 'default', name: '默认工作区' }] })
      }
      if (path === '/api/sessions') {
        return json({
          items: [{ id: SESSION_ID, title: '技能弹框测试', created_at: '2026-01-01T00:00:00Z' }],
          has_more: false,
        })
      }
      if (path === `/api/conversations/${SESSION_ID}/sync`) {
        return json({ settled_seq: 0, run_state: 'idle', messages: [], has_more: false })
      }
      if (path === `/api/sessions/${SESSION_ID}`) {
        return json({ id: SESSION_ID, message_count: 0, expert_state: emptyExpertState })
      }
      if (path === `/api/sessions/${SESSION_ID}/messages`) return json([])
      if (path === '/api/experts') return json([])
      if (path === '/api/skills') {
        return json([{
          expert_name: 'base',
          expert_description: '全局基础技能',
          skills: [
            { id: 'pdf', name: 'pdf', name_zh: 'PDF 处理', description: '处理 PDF 文件' },
            { id: 'recommend', name: 'recommend', name_zh: '推荐专家', description: '推荐合适的专家与专家团' },
          ],
        }])
      }
      if (path === '/api/skills/list') return json([])
      if (path === '/api/workspaces/outbox') return json({ items: [], files: [] })
      return json({})
    })

    await page.goto('/')
    const editor = page.getByRole('textbox', { name: /发消息/ })
    const composer = page.locator('form.input-surface')
    const composerBox = await composer.boundingBox()
    expect(composerBox).not.toBeNull()

    await editor.fill('/')
    const quickPanel = page.locator('.overlay-panel').filter({ hasText: '推荐专家' }).last()
    await expect(quickPanel).toBeVisible()
    await expect.soft(quickPanel.getByPlaceholder('搜索技能')).toBeVisible()
    await expect.soft(quickPanel.getByText('内置技能', { exact: true })).toBeVisible()
    const quickBox = await quickPanel.boundingBox()
    expect(quickBox).not.toBeNull()
    expect.soft(quickBox!.width).toBe(360)
    expect.soft(quickBox!.y + quickBox!.height).toBeLessThan(composerBox!.y)

    await page.keyboard.press('Escape')
    await editor.fill('')
    await page.getByRole('button', { name: '添加', exact: true }).click()
    await page.getByRole('menuitem', { name: '技能', exact: true }).click()
    const manualPanel = page.getByPlaceholder('搜索技能')
      .locator('xpath=ancestor::div[contains(@class,"overlay-panel")][1]')
    await expect(manualPanel).toBeVisible()
    const manualBox = await manualPanel.boundingBox()
    expect(manualBox).not.toBeNull()
    expect(manualBox!.width).toBe(quickBox!.width)
    await page.keyboard.press('Escape')
    await expect(editor).toBeFocused()

    await editor.fill('@')
    const atPanel = page.locator('.overlay-panel').filter({ hasText: '暂无可引用的文件' }).last()
    await expect(atPanel).toBeVisible()
    const atBox = await atPanel.boundingBox()
    expect(atBox).not.toBeNull()
    expect.soft(atBox!.y + atBox!.height).toBeLessThan(composerBox!.y)
  })

  test('/ 搜索框选择保留原光标位置，技能 chip 可直接鼠标移除', async ({ page }) => {
    let selectedSkillIds: string[] = []
    await page.route('**/api/**', async (route) => {
      const request = route.request()
      const path = new URL(request.url()).pathname
      const json = (body: unknown) => route.fulfill({
        status: 200, contentType: 'application/json', body: JSON.stringify(body),
      })
      if (path === '/api/workspaces') return json({ workspaces: [{ id: 'default', name: '默认工作区' }] })
      if (path === '/api/sessions') {
        return json({
          items: [{ id: SESSION_ID, title: '光标回归', created_at: '2026-01-01T00:00:00Z' }],
          has_more: false,
        })
      }
      if (path === `/api/conversations/${SESSION_ID}/sync`) {
        return json({ settled_seq: 0, run_state: 'idle', messages: [], has_more: false })
      }
      if (path === `/api/sessions/${SESSION_ID}`) {
        return json({
          id: SESSION_ID,
          message_count: 0,
          expert_state: { ...emptyExpertState, selected_skill_ids: selectedSkillIds },
        })
      }
      if (path === `/api/sessions/${SESSION_ID}/messages`) return json([])
      if (path === '/api/experts' || path === '/api/skills/list') return json([])
      if (path === '/api/skills') {
        return json([{
          expert_name: 'base',
          skills: [
            { id: 'pdf', name: 'pdf', name_zh: 'PDF 处理', description: '处理 PDF' },
            { id: 'docx', name: 'docx', name_zh: 'Word 处理', description: '处理 Word' },
          ],
        }])
      }
      if (path === `/api/sessions/${SESSION_ID}/skills` && request.method() === 'PUT') {
        selectedSkillIds = request.postDataJSON().selected_skill_ids
        return json({ session_id: SESSION_ID, selected_skill_ids: selectedSkillIds })
      }
      const deletePrefix = `/api/sessions/${SESSION_ID}/skills/`
      if (path.startsWith(deletePrefix) && request.method() === 'DELETE') {
        selectedSkillIds = selectedSkillIds.filter((id) => id !== 'docx')
        return json({ session_id: SESSION_ID, selected_skill_ids: selectedSkillIds })
      }
      return json({})
    })

    await page.goto('/')
    const editor = page.getByRole('textbox', { name: /发消息/ })
    await editor.click()
    await page.keyboard.type('保留这段正文 /pd')
    const search = page.getByPlaceholder('搜索技能')
    await expect(search).toBeVisible()
    await search.fill('word')
    await search.press('Enter')

    const chip = editor.locator('[data-chip][data-kind="skill"][data-value="docx"]')
    await expect(chip).toHaveCount(1)
    const order = await editor.evaluate((el) => Array.from(el.childNodes).map((node) => (
      node.nodeType === Node.ELEMENT_NODE && node instanceof HTMLElement && node.dataset.chip !== undefined
        ? '[skill]'
        : node.textContent ?? ''
    )).join('|'))
    expect(order.startsWith('保留这段正文 |[skill]')).toBe(true)

    await page.getByRole('button', { name: '移除技能 docx', exact: true }).click()
    await expect(chip).toHaveCount(0)
    await expect.poll(() => selectedSkillIds).toEqual([])
    await expect(editor).toContainText('保留这段正文')
  })

  test('@ 选择保留正文与文件 marker，达到上限后不消费触发串', async ({ page }) => {
    let chatContent: string | null = null
    const fileCount = 20
    const initialFiles = Array.from({ length: fileCount }, (_, i) => ({
      path: `outbox/f${i}.docx`, kind: 'file',
    }))

    await page.routeWebSocket('**/api/ws', (ws) => {
      setTimeout(() => ws.send(frame('hello')), 30)
      ws.onMessage((message) => {
        const raw = String(message)
        if (raw.includes('"identify"')) {
          ws.send(frame('ready', { conversations: [], protocol_version: 1 }))
          return
        }
        const data = JSON.parse(raw) as { type?: string; content?: string }
        if (data.type === 'chat.send') chatContent = data.content ?? ''
      })
    })

    await page.route('**/api/**', async (route) => {
      const request = route.request()
      const url = new URL(request.url())
      const path = url.pathname
      const json = (body: unknown) => route.fulfill({
        status: 200, contentType: 'application/json', body: JSON.stringify(body),
      })
      if (path === '/api/workspaces') return json({ workspaces: [{ id: 'default', name: '默认工作区' }] })
      if (path === '/api/sessions' && request.method() === 'GET') return json({ items: [], has_more: false })
      if (path === '/api/sessions' && request.method() === 'POST') {
        return json({ session_id: SESSION_ID, expert_state: emptyExpertState })
      }
      if (path === `/api/conversations/${SESSION_ID}/sync`) {
        return json({ settled_seq: 0, run_state: 'idle', messages: [], has_more: false })
      }
      if (path === '/api/experts' || path === '/api/skills' || path === '/api/skills/list') return json([])
      if (path === '/api/files/search') {
        const query = url.searchParams.get('query') ?? ''
        if (query === 'overflow') return json({ matches: [{ path: 'outbox/overflow.docx', kind: 'file' }] })
        const matched = /^f(\d+)$/.exec(query)
        if (matched) {
          return json({ matches: [{ path: `outbox/f${matched[1]}.docx`, kind: 'file' }] })
        }
        return json({ matches: initialFiles })
      }
      if (path === '/api/workspaces/outbox') return json({ items: [] })
      return json({})
    })

    await page.goto('/')
    const editor = page.getByRole('textbox', { name: /发消息/ })
    await page.waitForTimeout(400)
    await editor.click()
    await page.keyboard.type('请参考 ')
    for (let i = 0; i < fileCount; i += 1) {
      await page.keyboard.type(`@f${i}`)
      const item = page.getByRole('button', { name: new RegExp(`f${i}\\.docx`) })
      await item.waitFor()
      await page.keyboard.press('Enter')
      await expect(editor.locator(`[data-value="outbox/f${i}.docx"]`)).toHaveCount(1)
    }
    await expect(editor.locator('[data-kind="file"]')).toHaveCount(fileCount)

    await page.keyboard.type(' @overflow')
    const overflow = page.getByRole('button', { name: /overflow\.docx/ })
    await overflow.waitFor()
    await expect(overflow).toHaveAttribute('aria-disabled', 'true')
    await page.keyboard.press('Enter')
    await expect(editor.locator('[data-kind="file"]')).toHaveCount(fileCount)
    await expect(editor).toContainText('@overflow')
    await expect(page.getByText('最多引用 20 个文件或文稿段落', { exact: true })).toBeVisible()

    // 删除一个已有引用后，额度恢复；选择新文件应清除触发串并插入卡片。
    await page.getByRole('button', { name: '移除文件 f0.docx', exact: true }).click()
    await expect(editor.locator('[data-kind="file"]')).toHaveCount(fileCount - 1)
    await page.keyboard.press('Enter')
    await expect(editor.locator('[data-kind="file"]')).toHaveCount(fileCount)
    await expect(editor).not.toContainText('@overflow')

    await page.keyboard.type(' 总结')
    await page.getByRole('button', { name: '发送', exact: true }).click()
    await expect.poll(() => chatContent).not.toBeNull()
    expect(chatContent).toContain('<|file|outbox%2Foverflow.docx|>')
    expect(chatContent).toContain('请参考')
    expect(chatContent).toContain('总结')
  })

  test('技能 chip 可增删，发送后随本轮清空', async ({ page }) => {
    let selectedSkillIds: string[] = []
    const messages: Array<Record<string, unknown>> = []
    const putBodies: string[][] = []
    const chatContents: string[] = []
    let sock = null as TestSocket | null

    // 覆盖 beforeEach 的 WS 桩：需要在测试里主动发 chat.done 结束本轮。
    await page.routeWebSocket('**/api/ws', (ws) => {
      sock = ws
      setTimeout(() => ws.send(frame('hello')), 50)
      ws.onMessage((message) => {
        const raw = String(message)
        if (raw.includes('"identify"')) {
          ws.send(frame('ready', { conversations: [], protocol_version: 1 }))
          return
        }
        const data = JSON.parse(raw) as { type?: string; content?: string }
        if (data.type === 'chat.send') chatContents.push(data.content ?? '')
      })
    })

    await page.route('**/api/**', async (route) => {
      const request = route.request()
      const path = new URL(request.url()).pathname
      const json = (body: unknown) => route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify(body),
      })
      if (path === '/api/workspaces') {
        return json({ workspaces: [{ id: 'default', name: '默认工作区' }] })
      }
      if (path === '/api/sessions') {
        return json({
          items: [{ id: SESSION_ID, title: '技能测试', created_at: '2026-01-01T00:00:00Z' }],
          has_more: false,
        })
      }
      if (path === `/api/conversations/${SESSION_ID}/sync`) {
        return json({ settled_seq: 0, run_state: 'idle', messages: [], has_more: false })
      }
      if (path === `/api/sessions/${SESSION_ID}`) {
        return json({
          id: SESSION_ID,
          message_count: messages.length,
          expert_state: { ...emptyExpertState, expert_id: 'writer', source: 'user', selected_skill_ids: selectedSkillIds },
        })
      }
      if (path === `/api/sessions/${SESSION_ID}/messages`) return json(messages)
      if (path === '/api/experts') {
        return json([{
          id: 'writer', expertType: 'agent',
          displayName: { en: 'Writing Expert', zh: '写作专家' },
          description: '生成文稿', avatar: '',
        }])
      }
      if (path === '/api/skills') {
        return json([
          {
            expert_name: 'writer',
            expert_description: '写作技能包',
            skills: [{ id: SKILL_ID, name: 'draft', name_zh: '草稿', description: '生成草稿' }],
          },
          {
            expert_name: 'base',
            expert_description: '全局基础技能',
            skills: [{ id: 'pdf', name: 'pdf', name_zh: 'PDF 处理', description: '处理 PDF' }],
          },
        ])
      }
      if (path === '/api/skills/list') return json([])
      if (path === `/api/sessions/${SESSION_ID}/skills` && request.method() === 'PUT') {
        selectedSkillIds = request.postDataJSON().selected_skill_ids
        putBodies.push(selectedSkillIds)
        return json({ session_id: SESSION_ID, selected_skill_ids: selectedSkillIds })
      }
      const deletePrefix = `/api/sessions/${SESSION_ID}/skills/`
      if (path.startsWith(deletePrefix) && request.method() === 'DELETE') {
        const skillId = decodeURIComponent(path.slice(deletePrefix.length))
        selectedSkillIds = selectedSkillIds.filter((id) => id !== skillId)
        return json({ session_id: SESSION_ID, selected_skill_ids: selectedSkillIds })
      }
      return json({})
    })

    await page.goto('/')
    const editor = page.getByRole('textbox', { name: /发消息/ })
    await editor.fill('/')
    await expect(page.getByRole('button', { name: /草稿/ })).toBeVisible()
    await editor.fill('写一段介绍')

    await page.getByRole('button', { name: '添加', exact: true }).click()
    await page.getByRole('menuitem', { name: '技能', exact: true }).click()
    // 已选专家：两组直接展开，专家技能排在前面
    await expect(page.getByText('专家技能', { exact: true })).toBeVisible()
    await expect(page.getByText('内置技能', { exact: true })).toBeVisible()
    await expect(page.getByText('writer', { exact: true })).toHaveCount(0)
    await expect(page.getByRole('button', { name: /PDF 处理/ })).toBeVisible()
    const putRequest = page.waitForRequest((request) =>
      request.url().endsWith(`/api/sessions/${SESSION_ID}/skills`) && request.method() === 'PUT',
    )
    await page.getByRole('button', { name: /草稿/ }).click()
    expect((await putRequest).postDataJSON()).toEqual({ selected_skill_ids: [SKILL_ID] })
    const skillChip = editor.locator('[data-chip][data-kind="skill"]')
    await expect(skillChip).toHaveCount(1)
    await expect(skillChip).toHaveAttribute('data-value', SKILL_ID)
    await expect(editor.locator('.input-chip-label')).toHaveText('writer:draft')

    const deleteRequest = page.waitForRequest((request) =>
      request.url().endsWith(`/api/sessions/${SESSION_ID}/skills/${encodeURIComponent(SKILL_ID)}`)
      && request.method() === 'DELETE',
    )
    await page.getByRole('button', { name: '移除技能 writer:draft', exact: true }).click()
    await deleteRequest
    await expect(editor.locator('[data-chip][data-kind="skill"]')).toHaveCount(0)
    // 技能面板单选即关闭，再次选择需要重新打开
    await expect(editor).toHaveText('写一段介绍')

    await page.getByRole('button', { name: '添加', exact: true }).click()
    await page.getByRole('menuitem', { name: '技能', exact: true }).click()
    await page.getByRole('button', { name: /草稿/ }).click()
    await expect(editor.locator('[data-chip][data-kind="skill"]')).toHaveCount(1)
    const writesBeforeRun = putBodies.length

    // 发送后技能随本轮消费：消息气泡保留卡片，输入框立即清空。
    const purgeRequest = page.waitForRequest((request) =>
      request.url().endsWith(`/api/sessions/${SESSION_ID}/skills`)
      && request.method() === 'PUT'
      && JSON.stringify(request.postDataJSON().selected_skill_ids) === '[]',
    )
    await page.getByRole('button', { name: '发送', exact: true }).click()
    await expect(page.locator('.msg-chip .msg-chip-label')).toHaveText('writer:draft')
    await expect(editor.locator('[data-chip][data-kind="skill"]')).toHaveCount(0)
    await expect.poll(() => chatContents.length).toBe(1)
    expect(chatContents[0]).toContain(encodeURIComponent(SKILL_ID))
    expect(putBodies).toHaveLength(writesBeforeRun)

    // run 授权只来自正文；结束后仅把最新输入选择交还给编辑器持久化。
    sock?.send(frame('chat.done', { aborted: false }))
    await purgeRequest
    await expect.poll(() => selectedSkillIds).toEqual([])

    await page.reload()
    await expect(page.getByRole('textbox', { name: /发消息/ }).locator('[data-chip][data-kind="skill"]')).toHaveCount(0)
  })

  test('landing 新会话首轮技能随本轮消费且不重新水合', async ({ page }) => {
    await page.addInitScript(() => localStorage.removeItem('prismclaw-active-conv'))
    let selectedSkillIds: string[] = []
    const putBodies: string[][] = []
    let sock = null as TestSocket | null

    await page.routeWebSocket('**/api/ws', (ws) => {
      sock = ws
      setTimeout(() => ws.send(frame('hello')), 50)
      ws.onMessage((message) => {
        if (String(message).includes('"identify"')) {
          ws.send(frame('ready', { conversations: [], protocol_version: 1 }))
        }
      })
    })

    await page.route('**/api/**', async (route) => {
      const request = route.request()
      const path = new URL(request.url()).pathname
      const json = (body: unknown) => route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify(body),
      })
      if (path === '/api/workspaces') {
        return json({ workspaces: [{ id: 'default', name: '默认工作区' }] })
      }
      if (path === '/api/sessions' && request.method() === 'GET') {
        return json({ items: [], has_more: false })
      }
      if (path === '/api/sessions' && request.method() === 'POST') {
        return json({ session_id: SESSION_ID, expert_state: emptyExpertState })
      }
      if (path === `/api/conversations/${SESSION_ID}/sync`) {
        return json({ settled_seq: 0, run_state: 'idle', messages: [], has_more: false })
      }
      if (path === `/api/sessions/${SESSION_ID}` && request.method() === 'GET') {
        return json({
          id: SESSION_ID,
          message_count: 0,
          expert_state: { ...emptyExpertState, selected_skill_ids: selectedSkillIds },
        })
      }
      if (path === `/api/sessions/${SESSION_ID}/messages`) return json([])
      if (path === '/api/experts') return json([])
      if (path === '/api/skills') {
        return json([{
          expert_name: 'base',
          expert_description: '全局基础技能',
          skills: [{ id: 'pdf', name: 'pdf', name_zh: 'PDF 处理', description: '处理 PDF' }],
        }])
      }
      if (path === '/api/skills/list') return json([])
      if (path === `/api/sessions/${SESSION_ID}/skills` && request.method() === 'PUT') {
        selectedSkillIds = request.postDataJSON().selected_skill_ids
        putBodies.push(selectedSkillIds)
        return json({ session_id: SESSION_ID, selected_skill_ids: selectedSkillIds })
      }
      return json({})
    })

    await page.goto('/')
    const editor = page.getByRole('textbox', { name: /发消息/ })
    await page.getByRole('button', { name: '添加', exact: true }).click()
    await page.getByRole('menuitem', { name: '技能', exact: true }).click()
    await page.getByRole('button', { name: /PDF 处理/ }).click()
    await expect(editor.locator('[data-chip][data-kind="skill"][data-value="pdf"]')).toHaveCount(1)
    await editor.fill('新会话首轮任务')

    await page.getByRole('button', { name: '发送', exact: true }).click()
    await expect(page.locator('.msg-chip .msg-chip-label')).toHaveText('pdf')
    await page.getByRole('button', { name: '停止', exact: true }).waitFor()
    expect(putBodies).toEqual([])

    sock?.send(frame('chat.done', { aborted: false }))
    await expect(page.getByRole('button', { name: '停止', exact: true })).toHaveCount(0)
    await expect.poll(() => putBodies.length).toBe(1)
    expect(putBodies[0]).toEqual([])
    await expect.poll(() => selectedSkillIds).toEqual([])
    await expect(editor.locator('[data-chip][data-kind="skill"]')).toHaveCount(0)
  })

  test('本轮清理不会覆盖 streaming 期间的新技能选择', async ({ page }) => {
    const nextSkillId = 'pdf'
    let selectedSkillIds = [SKILL_ID]
    let sock = null as TestSocket | null

    await page.routeWebSocket('**/api/ws', (ws) => {
      sock = ws
      setTimeout(() => ws.send(frame('hello')), 50)
      ws.onMessage((message) => {
        if (String(message).includes('"identify"')) {
          ws.send(frame('ready', { conversations: [], protocol_version: 1 }))
        }
      })
    })

    await page.route('**/api/**', async (route) => {
      const request = route.request()
      const path = new URL(request.url()).pathname
      const json = (body: unknown) => route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify(body),
      })
      if (path === '/api/workspaces') {
        return json({ workspaces: [{ id: 'default', name: '默认工作区' }] })
      }
      if (path === '/api/sessions') {
        return json({
          items: [{ id: SESSION_ID, title: '跨轮技能测试', created_at: '2026-01-01T00:00:00Z' }],
          has_more: false,
        })
      }
      if (path === `/api/conversations/${SESSION_ID}/sync`) {
        return json({ settled_seq: 0, run_state: 'idle', messages: [], has_more: false })
      }
      if (path === `/api/sessions/${SESSION_ID}`) {
        return json({
          id: SESSION_ID,
          message_count: 0,
          expert_state: { ...emptyExpertState, selected_skill_ids: selectedSkillIds },
        })
      }
      if (path === `/api/sessions/${SESSION_ID}/messages`) return json([])
      if (path === '/api/experts') return json([])
      if (path === '/api/skills') {
        return json([
          {
            expert_name: 'writer',
            expert_description: '写作技能包',
            skills: [{ id: SKILL_ID, name: 'draft', name_zh: '草稿', description: '生成草稿' }],
          },
          {
            expert_name: 'base',
            expert_description: '全局基础技能',
            skills: [{ id: nextSkillId, name: 'pdf', name_zh: 'PDF 处理', description: '处理 PDF' }],
          },
        ])
      }
      if (path === '/api/skills/list') return json([])
      if (path === `/api/sessions/${SESSION_ID}/skills` && request.method() === 'PUT') {
        selectedSkillIds = request.postDataJSON().selected_skill_ids
        return json({ session_id: SESSION_ID, selected_skill_ids: selectedSkillIds })
      }
      return json({})
    })

    await page.goto('/')
    const editor = page.getByRole('textbox', { name: /发消息/ })
    await expect(editor.locator('[data-chip][data-kind="skill"]')).toHaveCount(1)
    await editor.fill('先处理本轮任务')
    await page.getByRole('button', { name: '发送', exact: true }).click()
    await expect(editor.locator('[data-chip][data-kind="skill"]')).toHaveCount(0)

    // 本轮仍在 streaming，通过正文 `/` 为下一轮选择 PDF。
    await editor.fill('/')
    const nextPut = page.waitForRequest((request) =>
      request.url().endsWith(`/api/sessions/${SESSION_ID}/skills`) && request.method() === 'PUT',
    )
    await page.getByRole('button', { name: /PDF 处理/ }).click()
    await nextPut
    await expect.poll(() => selectedSkillIds).toEqual([nextSkillId])
    await expect(editor.locator('[data-chip][data-kind="skill"]')).toHaveAttribute('data-value', nextSkillId)

    const purgeRequest = page.waitForRequest((request) =>
      request.url().endsWith(`/api/sessions/${SESSION_ID}/skills`) && request.method() === 'PUT',
    )
    sock?.send(frame('chat.done', { aborted: false }))
    const purge = await purgeRequest
    expect(purge.postDataJSON()).toEqual({ selected_skill_ids: [nextSkillId] })
    await expect.poll(() => selectedSkillIds).toEqual([nextSkillId])
    await expect(editor.locator('[data-chip][data-kind="skill"]')).toHaveAttribute('data-value', nextSkillId)
  })

  test('排队消息携带独立技能快照，上一轮结束不得清空下一轮作用域', async ({ page }) => {
    let selectedSkillIds: string[] = []
    let secondStarted = false
    let sock = null as TestSocket | null
    const chats: Array<{ content: string; selectedAtReceive: string[] }> = []
    const writes: Array<{ selected: string[]; secondStarted: boolean }> = []

    await page.routeWebSocket('**/api/ws', (ws) => {
      sock = ws
      setTimeout(() => ws.send(frame('hello')), 50)
      ws.onMessage((message) => {
        const raw = String(message)
        if (raw.includes('"identify"')) {
          ws.send(frame('ready', { conversations: [], protocol_version: 1 }))
          return
        }
        const data = JSON.parse(raw) as { type?: string; content?: string }
        if (data.type !== 'chat.send') return
        if (data.content?.includes('排队消息')) secondStarted = true
        chats.push({ content: data.content ?? '', selectedAtReceive: [...selectedSkillIds] })
      })
    })

    await page.route('**/api/**', async (route) => {
      const request = route.request()
      const path = new URL(request.url()).pathname
      const json = (body: unknown) => route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify(body),
      })
      if (path === '/api/workspaces') {
        return json({ workspaces: [{ id: 'default', name: '默认工作区' }] })
      }
      if (path === '/api/sessions') {
        return json({
          items: [{ id: SESSION_ID, title: '队列技能快照', created_at: '2026-01-01T00:00:00Z' }],
          has_more: false,
        })
      }
      if (path === `/api/conversations/${SESSION_ID}/sync`) {
        return json({ settled_seq: 0, run_state: 'idle', messages: [], has_more: false })
      }
      if (path === `/api/sessions/${SESSION_ID}`) {
        return json({
          id: SESSION_ID,
          message_count: 0,
          expert_state: { ...emptyExpertState, selected_skill_ids: selectedSkillIds },
        })
      }
      if (path === `/api/sessions/${SESSION_ID}/messages`) return json([])
      if (path === '/api/experts' || path === '/api/skills/list') return json([])
      if (path === '/api/skills') {
        return json([{
          expert_name: 'base',
          expert_description: '全局基础技能',
          skills: [
            { id: 'pdf', name: 'pdf', name_zh: 'PDF 处理', description: '处理 PDF' },
            { id: 'docx', name: 'docx', name_zh: 'DOCX 处理', description: '处理 DOCX' },
          ],
        }])
      }
      if (path === `/api/sessions/${SESSION_ID}/skills` && request.method() === 'PUT') {
        selectedSkillIds = request.postDataJSON().selected_skill_ids
        writes.push({ selected: [...selectedSkillIds], secondStarted })
        return json({ session_id: SESSION_ID, selected_skill_ids: selectedSkillIds })
      }
      return json({})
    })

    await page.goto('/', { waitUntil: 'networkidle' })
    const editor = page.getByRole('textbox', { name: /发消息/ })
    await editor.fill('第一轮')
    await page.getByRole('button', { name: '发送', exact: true }).click()
    await page.getByRole('button', { name: '停止', exact: true }).waitFor()

    await editor.fill('排队消息 /')
    await page.getByRole('button', { name: /PDF 处理/ }).click()
    await expect.poll(() => selectedSkillIds).toEqual(['pdf'])
    // 本用例验证排队后的跨轮交接，必须越过发送冷却；冷却拒绝由下一用例单独覆盖。
    await page.waitForTimeout(400)
    await page.getByRole('button', { name: '发送', exact: true }).click()
    await expect(editor.locator('[data-chip][data-kind="skill"]')).toHaveCount(0)
    await expect(page.getByText('队列任务', { exact: true })).toBeVisible()
    expect(chats).toHaveLength(1)

    sock?.send(frame('chat.done', { aborted: false }))
    await expect.poll(() => chats.length).toBe(2)
    // 给旧的 run-settled purge 一个实际执行窗口：它会在 B 已开始后写入 []。
    await page.waitForTimeout(350)
    expect(chats[1].selectedAtReceive).toEqual(['pdf'])
    expect(writes.filter((write) => write.secondStarted && write.selected.length === 0)).toEqual([])

    // B 已开始后再为第三轮选择 DOCX：B 的消息快照不变，B 结束后才交还给 C。
    await editor.fill('第三轮输入 /')
    await page.getByRole('button', { name: /DOCX 处理/ }).click()
    await expect.poll(() => selectedSkillIds).toEqual(['docx'])
    await expect(editor.locator('[data-chip][data-kind="skill"][data-value="docx"]')).toHaveCount(1)
    expect(chats[1].selectedAtReceive).toEqual(['pdf'])

    const writeCountBeforeSettle = writes.length
    sock?.send(frame('chat.done', { aborted: false }))
    await expect.poll(() => writes.length).toBe(writeCountBeforeSettle + 1)
    expect(writes[writes.length - 1].selected).toEqual(['docx'])
    expect(selectedSkillIds).toEqual(['docx'])
    await expect(editor.locator('[data-chip][data-kind="skill"][data-value="docx"]')).toHaveCount(1)
    expect(writes.filter((write) => write.secondStarted && write.selected.length === 0)).toEqual([])
  })

  test('WS 未就绪时不消费技能也不派发消息', async ({ page }) => {
    await page.addInitScript(() => localStorage.removeItem('prismclaw-active-conv'))
    let chatSendCount = 0
    await page.routeWebSocket('**/api/ws', (ws) => {
      setTimeout(() => ws.send(frame('hello')), 50)
      ws.onMessage((message) => {
        if (JSON.parse(String(message)).type === 'chat.send') chatSendCount += 1
      })
    })
    await page.route('**/api/**', async (route) => {
      const path = new URL(route.request().url()).pathname
      const json = (body: unknown) => route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify(body),
      })
      if (path === '/api/workspaces') {
        return json({ workspaces: [{ id: 'default', name: '默认工作区' }] })
      }
      if (path === '/api/sessions' && route.request().method() === 'GET') {
        return json({ items: [], has_more: false })
      }
      if (path === '/api/sessions' && route.request().method() === 'POST') {
        return json({ session_id: SESSION_ID, expert_state: emptyExpertState })
      }
      if (path === `/api/sessions/${SESSION_ID}`) {
        return json({ id: SESSION_ID, message_count: 0, expert_state: emptyExpertState })
      }
      if (path === `/api/sessions/${SESSION_ID}/messages`) return json([])
      if (path === '/api/experts' || path === '/api/skills/list') return json([])
      if (path === '/api/skills') {
        return json([{
          expert_name: 'base',
          expert_description: '全局基础技能',
          skills: [{ id: 'pdf', name: 'pdf', name_zh: 'PDF 处理', description: '处理 PDF' }],
        }])
      }
      return json({})
    })

    await page.goto('/')
    const editor = page.getByRole('textbox', { name: /发消息/ })
    const chip = editor.locator('[data-chip][data-kind="skill"][data-value="pdf"]')
    await page.getByRole('button', { name: '添加', exact: true }).click()
    await page.getByRole('menuitem', { name: '技能', exact: true }).click()
    await page.getByRole('button', { name: /PDF 处理/ }).click()
    await expect(chip).toHaveCount(1)
    await editor.fill('等待连接恢复')
    await page.getByRole('button', { name: '发送', exact: true }).click()

    await expect(page.getByText('连接未就绪，消息未发送。请等待连接恢复后重试。', { exact: true })).toBeVisible()
    await expect(chip).toHaveCount(1)
    expect(chatSendCount).toBe(0)
  })

  test('技能写入失败可见且不提交假状态，后续写不被前序失败阻塞', async ({ page }) => {
    let selectedSkillIds: string[] = []
    let failNextPut = true
    let failNextDelete = true
    await page.route('**/api/**', async (route) => {
      const request = route.request()
      const path = new URL(request.url()).pathname
      const json = (body: unknown, status = 200) => route.fulfill({
        status,
        contentType: 'application/json',
        body: JSON.stringify(body),
      })
      if (path === '/api/workspaces') {
        return json({ workspaces: [{ id: 'default', name: '默认工作区' }] })
      }
      if (path === '/api/sessions') {
        return json({
          items: [{ id: SESSION_ID, title: '技能失败反馈', created_at: '2026-01-01T00:00:00Z' }],
          has_more: false,
        })
      }
      if (path === `/api/sessions/${SESSION_ID}`) {
        return json({
          id: SESSION_ID,
          message_count: 0,
          expert_state: { ...emptyExpertState, expert_id: 'writer', source: 'user', selected_skill_ids: selectedSkillIds },
        })
      }
      if (path === `/api/sessions/${SESSION_ID}/messages`) return json([])
      if (path === '/api/skills/list') return json([])
      if (path === '/api/experts') {
        return json([{
          id: 'writer', expertType: 'agent',
          displayName: { en: 'Writing Expert', zh: '写作专家' },
          description: '生成文稿', avatar: '',
        }])
      }
      if (path === '/api/skills') {
        return json([{
          expert_name: 'writer',
          expert_description: '写作技能包',
          skills: [{ id: SKILL_ID, name: 'draft', name_zh: '草稿', description: '生成草稿' }],
        }])
      }
      if (path === `/api/sessions/${SESSION_ID}/skills` && request.method() === 'PUT') {
        if (failNextPut) {
          failNextPut = false
          return json({ detail: 'write failed' }, 500)
        }
        selectedSkillIds = request.postDataJSON().selected_skill_ids
        return json({ session_id: SESSION_ID, selected_skill_ids: selectedSkillIds })
      }
      if (path === `/api/sessions/${SESSION_ID}/skills/${encodeURIComponent(SKILL_ID)}` && request.method() === 'DELETE') {
        if (failNextDelete) {
          failNextDelete = false
          return json({ detail: 'delete failed' }, 500)
        }
        selectedSkillIds = []
        return json({ session_id: SESSION_ID, selected_skill_ids: [] })
      }
      return json({})
    })

    await page.goto('/')
    const editor = page.getByRole('textbox', { name: /发消息/ })
    const selectDraft = async () => {
      await page.getByRole('button', { name: '添加', exact: true }).click()
      await page.getByRole('menuitem', { name: '技能', exact: true }).click()
      await page.getByRole('button', { name: /草稿/ }).click()
    }
    await selectDraft()
    await expect(page.getByText('技能选择失败，请重试', { exact: true })).toBeVisible()
    await expect(editor.locator('[data-chip][data-kind="skill"]')).toHaveCount(0)

    await selectDraft()
    const chip = editor.locator(`[data-chip][data-kind="skill"][data-value="${SKILL_ID}"]`)
    await expect(chip).toHaveCount(1)
    await page.getByRole('button', { name: '移除技能 writer:draft', exact: true }).click()
    await expect(page.getByText('技能移除失败，请重试', { exact: true })).toBeVisible()
    await expect(chip).toHaveCount(1)
  })

  test('run 结束后的技能状态写回失败必须提示', async ({ page }) => {
    let sock = null as TestSocket | null
    await page.routeWebSocket('**/api/ws', (ws) => {
      sock = ws
      setTimeout(() => ws.send(frame('hello')), 50)
      ws.onMessage((message) => {
        if (String(message).includes('"identify"')) {
          ws.send(frame('ready', { conversations: [], protocol_version: 1 }))
        }
      })
    })
    await page.route('**/api/**', async (route) => {
      const request = route.request()
      const path = new URL(request.url()).pathname
      const json = (body: unknown, status = 200) => route.fulfill({
        status,
        contentType: 'application/json',
        body: JSON.stringify(body),
      })
      if (path === '/api/workspaces') {
        return json({ workspaces: [{ id: 'default', name: '默认工作区' }] })
      }
      if (path === '/api/sessions') {
        return json({
          items: [{ id: SESSION_ID, title: '技能写回失败', created_at: '2026-01-01T00:00:00Z' }],
          has_more: false,
        })
      }
      if (path === `/api/sessions/${SESSION_ID}`) {
        return json({
          id: SESSION_ID,
          message_count: 0,
          expert_state: { ...emptyExpertState, selected_skill_ids: ['pdf'] },
        })
      }
      if (path === `/api/conversations/${SESSION_ID}/sync`) {
        return json({ settled_seq: 0, run_state: 'idle', messages: [], has_more: false })
      }
      if (path === `/api/sessions/${SESSION_ID}/messages`) return json([])
      if (path === '/api/experts' || path === '/api/skills/list') return json([])
      if (path === '/api/skills') {
        return json([{
          expert_name: 'base',
          expert_description: '全局基础技能',
          skills: [{ id: 'pdf', name: 'pdf', name_zh: 'PDF 处理', description: '处理 PDF' }],
        }])
      }
      if (path === `/api/sessions/${SESSION_ID}/skills` && request.method() === 'PUT') {
        const selected = request.postDataJSON().selected_skill_ids as string[]
        if (selected.length === 0) return json({ detail: 'settle failed' }, 500)
        return json({ session_id: SESSION_ID, selected_skill_ids: selected })
      }
      return json({})
    })

    await page.goto('/')
    const editor = page.getByRole('textbox', { name: /发消息/ })
    await editor.fill('执行本轮')
    await page.getByRole('button', { name: '发送', exact: true }).click()
    await page.getByRole('button', { name: '停止', exact: true }).waitFor()
    sock?.send(frame('chat.done', { aborted: false }))

    await expect(page.getByText('技能状态同步失败，请重试', { exact: true })).toBeVisible()
  })

  test('冷却守卫拒绝发送时保留技能与正文且不入队', async ({ page }) => {
    let selectedSkillIds: string[] = []
    let chatSendCount = 0

    await page.routeWebSocket('**/api/ws', (ws) => {
      setTimeout(() => ws.send(frame('hello')), 50)
      ws.onMessage((message) => {
        const raw = String(message)
        if (raw.includes('"identify"')) {
          ws.send(frame('ready', { conversations: [], protocol_version: 1 }))
          return
        }
        if (JSON.parse(raw).type === 'chat.send') chatSendCount += 1
      })
    })

    await page.route('**/api/**', async (route) => {
      const request = route.request()
      const path = new URL(request.url()).pathname
      const json = (body: unknown) => route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify(body),
      })
      if (path === '/api/workspaces') {
        return json({ workspaces: [{ id: 'default', name: '默认工作区' }] })
      }
      if (path === '/api/sessions') {
        return json({
          items: [{ id: SESSION_ID, title: '发送守卫技能快照', created_at: '2026-01-01T00:00:00Z' }],
          has_more: false,
        })
      }
      if (path === `/api/conversations/${SESSION_ID}/sync`) {
        return json({ settled_seq: 0, run_state: 'idle', messages: [], has_more: false })
      }
      if (path === `/api/sessions/${SESSION_ID}`) {
        return json({
          id: SESSION_ID,
          message_count: 0,
          expert_state: { ...emptyExpertState, selected_skill_ids: selectedSkillIds },
        })
      }
      if (path === `/api/sessions/${SESSION_ID}/messages`) return json([])
      if (path === '/api/experts' || path === '/api/skills/list') return json([])
      if (path === '/api/skills') {
        return json([{
          expert_name: 'base',
          expert_description: '全局基础技能',
          skills: [{ id: 'pdf', name: 'pdf', name_zh: 'PDF 处理', description: '处理 PDF' }],
        }])
      }
      if (path === `/api/sessions/${SESSION_ID}/skills` && request.method() === 'PUT') {
        selectedSkillIds = request.postDataJSON().selected_skill_ids
        return json({ session_id: SESSION_ID, selected_skill_ids: selectedSkillIds })
      }
      return json({})
    })

    await page.goto('/', { waitUntil: 'networkidle' })
    const editor = page.getByRole('textbox', { name: /发消息/ })
    await editor.fill('第一轮')
    await page.getByRole('button', { name: '发送', exact: true }).click()
    await page.getByRole('button', { name: '停止', exact: true }).waitFor()

    // 不额外等待，确保第二次 submit 落在 ChatArea 的 350ms 冷却窗口内。
    await editor.fill('被冷却拒绝的消息 /')
    await page.getByRole('button', { name: /PDF 处理/ }).click()
    await expect.poll(() => selectedSkillIds).toEqual(['pdf'])
    await page.getByRole('button', { name: '发送', exact: true }).click()

    await expect(page.getByText('队列任务', { exact: true })).toHaveCount(0)
    expect(chatSendCount).toBe(1)
    await expect(editor).toContainText('被冷却拒绝的消息')
    await expect(editor.locator('[data-chip][data-kind="skill"][data-value="pdf"]')).toHaveCount(1)
    expect(selectedSkillIds).toEqual(['pdf'])
  })

  test('快速连续选择多个技能不会丢失前一次选择', async ({ page }) => {
    let selectedSkillIds: string[] = []
    const putBodies: string[][] = []
    let firstPut = true

    await page.route('**/api/**', async (route) => {
      const request = route.request()
      const path = new URL(request.url()).pathname
      const json = (body: unknown) => route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify(body),
      })
      if (path === '/api/workspaces') {
        return json({ workspaces: [{ id: 'default', name: '默认工作区' }] })
      }
      if (path === '/api/sessions') {
        return json({
          items: [{ id: SESSION_ID, title: '技能并发测试', created_at: '2026-01-01T00:00:00Z' }],
          has_more: false,
        })
      }
      if (path === `/api/sessions/${SESSION_ID}`) {
        return json({
          id: SESSION_ID,
          message_count: 0,
          expert_state: { ...emptyExpertState, expert_id: 'writer', source: 'user', selected_skill_ids: selectedSkillIds },
        })
      }
      if (path === `/api/sessions/${SESSION_ID}/messages`) return json([])
      if (path === '/api/skills/list') return json([])
      if (path === '/api/experts') {
        return json([{
          id: 'writer', expertType: 'agent',
          displayName: { en: 'Writing Expert', zh: '写作专家' },
          description: '生成文稿', avatar: '',
        }])
      }
      if (path === '/api/skills') {
        return json([{
          expert_name: 'writer',
          expert_description: '写作技能包',
          skills: [
            { id: SKILL_ID, name: 'draft', name_zh: '草稿', description: '生成草稿' },
            { id: 'writer:review', name: 'review', name_zh: '复核', description: '复核文稿' },
          ],
        }])
      }
      if (path === `/api/sessions/${SESSION_ID}/skills` && request.method() === 'PUT') {
        const nextIds = request.postDataJSON().selected_skill_ids as string[]
        putBodies.push(nextIds)
        if (firstPut) {
          firstPut = false
          await new Promise((resolve) => setTimeout(resolve, 200))
        }
        selectedSkillIds = nextIds
        return json({ session_id: SESSION_ID, selected_skill_ids: selectedSkillIds })
      }
      return json({})
    })

    await page.goto('/')
    await page.getByRole('button', { name: '添加', exact: true }).click()
    await page.getByRole('menuitem', { name: '技能', exact: true }).click()
    await page.getByRole('button', { name: /草稿/ }).click()
    // 技能面板单选即关闭，多选靠多次打开面板（并发保护仍要覆盖）
    await page.getByRole('button', { name: '添加', exact: true }).click()
    await page.getByRole('menuitem', { name: '技能', exact: true }).click()
    await page.getByRole('button', { name: /复核/ }).click()

    await expect.poll(() => putBodies.length).toBe(2)
    await expect.poll(() => [...selectedSkillIds].sort()).toEqual([SKILL_ID, 'writer:review'].sort())
    const editor = page.getByRole('textbox', { name: /发消息/ })
    await expect(editor.locator('[data-chip][data-kind="skill"]')).toHaveCount(2)
  })

  test('快速连续切换专家以最后一次选择为准', async ({ page }) => {
    let expertState = { ...emptyExpertState }
    const postExpertIds: string[] = []
    let firstPost = true
    let releaseFirstPost = () => {}
    const firstPostBlocked = new Promise<void>((resolve) => { releaseFirstPost = resolve })

    await page.route('**/api/**', async (route) => {
      const request = route.request()
      const path = new URL(request.url()).pathname
      const json = (body: unknown) => route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify(body),
      })
      if (path === '/api/workspaces') {
        return json({ workspaces: [{ id: 'default', name: '默认工作区' }] })
      }
      if (path === '/api/sessions') {
        return json({
          items: [{ id: SESSION_ID, title: '专家并发测试', created_at: '2026-01-01T00:00:00Z' }],
          has_more: false,
        })
      }
      if (path === `/api/sessions/${SESSION_ID}`) {
        return json({ id: SESSION_ID, message_count: 0, expert_state: expertState })
      }
      if (path === `/api/sessions/${SESSION_ID}/messages`) return json([])
      if (path === '/api/skills' || path === '/api/skills/list') return json([])
      if (path === '/api/experts') {
        return json([
          {
            id: 'writer', expertType: 'agent',
            displayName: { en: 'Writing Expert', zh: '写作专家' },
            description: '生成文稿', avatar: '',
          },
          {
            id: 'research-team', expertType: 'team',
            displayName: { en: 'Research Team', zh: '研究团队' },
            description: '协作研究', avatar: '',
          },
        ])
      }
      if (path === `/api/sessions/${SESSION_ID}/expert` && request.method() === 'POST') {
        const expertId = request.postDataJSON().expert_id as string
        postExpertIds.push(expertId)
        if (firstPost) {
          firstPost = false
          await firstPostBlocked
        }
        expertState = { ...emptyExpertState, expert_id: expertId, source: 'user' }
        return json(expertState)
      }
      return json({})
    })

    await page.goto('/')
    await page.getByRole('button', { name: '添加', exact: true }).click()
    await page.getByRole('menuitem', { name: '专家', exact: true }).click()
    await page.getByRole('button', { name: /写作专家/ }).click()
    await expect.poll(() => postExpertIds.length).toBe(1)
    await page.getByRole('menuitem', { name: '专家', exact: true }).click()
    await page.getByRole('button', { name: /研究团队/ }).click()

    releaseFirstPost()
    await expect.poll(() => postExpertIds.length).toBe(2)
    await expect.poll(() => expertState.expert_id).toBe('research-team')
    await expect(page.locator('[data-expert-pill]')).toContainText('研究团队')
  })

  test('专家单选显示药丸，选择/取消失败提示结构化原因并保留权威状态', async ({ page }) => {
    let expertState = { ...emptyExpertState }
    let failNextPost = false
    let failNextDelete = false

    await page.route('**/api/**', async (route) => {
      const request = route.request()
      const path = new URL(request.url()).pathname
      const json = (body: unknown, status = 200) => route.fulfill({
        status,
        contentType: 'application/json',
        body: JSON.stringify(body),
      })
      if (path === '/api/workspaces') {
        return json({ workspaces: [{ id: 'default', name: '默认工作区' }] })
      }
      if (path === '/api/sessions') {
        return json({
          items: [{ id: SESSION_ID, title: '专家药丸测试', created_at: '2026-01-01T00:00:00Z' }],
          has_more: false,
        })
      }
      if (path === `/api/sessions/${SESSION_ID}`) {
        return json({ id: SESSION_ID, message_count: 0, expert_state: expertState })
      }
      if (path === `/api/sessions/${SESSION_ID}/messages`) return json([])
      if (path === '/api/skills' || path === '/api/skills/list') return json([])
      if (path === '/api/experts') {
        return json([
          {
            id: 'writer', expertType: 'agent',
            displayName: { en: 'Writing Expert', zh: '写作专家' },
            profession: { en: 'Writer', zh: '写作' }, description: '生成文稿',
            avatar: '/avatars/writer.svg', members: [],
          },
          {
            id: 'research-team', expertType: 'team',
            displayName: { en: 'Research Team', zh: '研究团队' },
            profession: { en: 'Research', zh: '研究' }, description: '协作研究',
            avatar: '/avatars/research.svg', members: [],
          },
        ])
      }
      if (path === `/api/sessions/${SESSION_ID}/expert` && request.method() === 'POST') {
        if (failNextPost) {
          failNextPost = false
          return json({
            detail: {
              code: 'EXPERT_UNAVAILABLE',
              message: 'Expert was removed by another device.',
            },
          }, 409)
        }
        expertState = {
          ...emptyExpertState,
          expert_id: request.postDataJSON().expert_id,
          source: 'user',
        }
        return json(expertState)
      }
      if (path === `/api/sessions/${SESSION_ID}/expert` && request.method() === 'DELETE') {
        if (failNextDelete) {
          failNextDelete = false
          return json({
            detail: {
              code: 'EXPERT_UNAVAILABLE',
              message: 'Expert runtime is unavailable.',
            },
          }, 409)
        }
        // 取消成功：专家与来源清空，技能与不可用原因保持空态
        expertState = { ...emptyExpertState }
        return json(expertState)
      }
      return json({})
    })

    await page.goto('/')
    await page.getByRole('button', { name: '添加', exact: true }).click()
    await page.getByRole('menuitem', { name: '专家', exact: true }).click()
    const panel = page.getByPlaceholder('搜索专家')
    await expect(panel).toBeVisible()
    await expect(page.getByRole('button', { name: /写作专家/ })).toBeVisible()
    await expect(page.getByRole('button', { name: /研究团队/ })).toBeVisible()

    await page.getByRole('button', { name: /写作专家/ }).click()
    const pill = page.locator('[data-expert-pill]')
    await expect(pill).toContainText('写作专家')

    failNextPost = true
    await pill.getByRole('button', { name: '写作专家', exact: true }).click()
    await page.getByRole('button', { name: /研究团队/ }).click()
    await expect(page.getByText(
      '选择专家失败：EXPERT_UNAVAILABLE：Expert was removed by another device.',
      { exact: true },
    )).toBeVisible()
    await expect(pill).toContainText('写作专家')

    await pill.getByRole('button', { name: '写作专家', exact: true }).click()
    await page.getByRole('button', { name: /研究团队/ }).click()
    await expect(pill).toContainText('研究团队')

    failNextDelete = true
    const failedDelete = page.waitForResponse((response) =>
      response.url().endsWith(`/api/sessions/${SESSION_ID}/expert`)
      && response.request().method() === 'DELETE'
      && response.status() === 409,
    )
    await page.getByRole('button', { name: '取消专家 研究团队', exact: true }).click()
    await failedDelete
    await expect(page.getByText(
      '取消专家失败：EXPERT_UNAVAILABLE：Expert runtime is unavailable.',
      { exact: true },
    )).toBeVisible()
    await expect(pill).toContainText('研究团队')

    await page.getByRole('button', { name: '取消专家 研究团队', exact: true }).click()
    await expect(pill).toHaveCount(0)
  })

  test('专家与专家团来自目录接口，支持领域筛选和搜索且不展示技能明细', async ({ page }) => {
    const expertRequests: string[] = []
    const legalCategories = [
      '合同审查', '法律研究', '文书生成', '合规咨询', '知识产权',
      '诉讼支持', '劳动用工', '公司治理', '法律援助',
    ]

    await page.route('**/api/**', async (route) => {
      const path = new URL(route.request().url()).pathname
      const json = (body: unknown) => route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify(body),
      })
      if (path === '/api/workspaces') {
        return json({ workspaces: [{ id: 'default', name: '默认工作区' }] })
      }
      if (path === '/api/sessions') return json({ items: [], has_more: false })
      if (path === '/api/skills' || path === '/api/skills/list') return json([])
      if (path === '/api/experts') {
        expertRequests.push(route.request().url())
        return json([
          {
            id: 'legal-document', expertType: 'agent',
            displayName: { en: 'AI Law', zh: 'AI 法律专家' },
            description: '提供人工智能治理与合规能力', avatarUrl: '',
            ability_categories: ['AI 治理'],
            category_id: 'compliance', category_name: '法律合规',
          },
          {
            id: 'psych-counseling', expertType: 'agent',
            displayName: { en: 'Psych Counseling', zh: '心理咨询专家' },
            description: '提供心理咨询支持', avatarUrl: '',
            ability_categories: [],
            category_id: 'wellness', category_name: '健康与心理',
          },
          {
            id: 'contract-dispute-team', expertType: 'team',
            displayName: { en: 'Legal Team', zh: '法务专家团队' },
            description: '协同处理综合法律事务', avatarUrl: '',
            ability_categories: legalCategories,
            category_id: 'legal-service', category_name: '法律援助与实训',
          },
        ])
      }
      return json({})
    })

    await page.goto('/')
    await page.waitForLoadState('networkidle')
    const requestsBeforePanel = expertRequests.length
    await page.getByRole('button', { name: /专家·技能/ }).click()
    await expect(page.getByRole('button', { name: /AI 法律专家/ })).toBeVisible()
    await expect(page.getByRole('button', { name: /心理咨询专家/ })).toBeVisible()
    await expect(page.getByRole('button', { name: /法务专家团队/ })).toHaveCount(0)
    // 只断言「本面板触发过目录请求」，不断言绝对次数：并发 worker 下
    // 其它用例的请求会串进来，绝对计数是固有脆弱的。
    expect(expertRequests.length).toBeGreaterThan(requestsBeforePanel)

    await page.getByRole('button', { name: '法律合规', exact: true }).click()
    await expect(page.getByRole('button', { name: /AI 法律专家/ })).toBeVisible()
    await expect(page.getByRole('button', { name: /心理咨询专家/ })).toHaveCount(0)
    const search = page.getByPlaceholder('搜索专家')
    await search.fill('不存在的专家')
    await expect(page.getByText('暂无专家', { exact: true })).toBeVisible()
    await search.fill('AI 法律')
    await expect(page.getByRole('button', { name: /AI 法律专家/ })).toBeVisible()
    await search.fill('')

    // 点卡片改为弹窗详情（不再有二级页 / 返回按钮）
    await page.getByRole('button', { name: /AI 法律专家/ }).click()
    const dialog = page.getByRole('dialog')
    await expect(dialog).toBeVisible()
    await expect(dialog).toContainText('AI 法律专家')
    await expect(dialog).toContainText('AI 治理')
    await expect(page.getByRole('button', { name: '返回', exact: true })).toHaveCount(0)
    await expect(page.getByText('nda-review', { exact: true })).toHaveCount(0)
    await page.getByRole('button', { name: '关闭', exact: true }).click()
    await expect(dialog).toHaveCount(0)

    await page.getByRole('button', { name: '健康与心理', exact: true }).click()
    await page.getByRole('button', { name: /心理咨询专家/ }).click()
    await expect(page.getByRole('dialog')).toContainText('提供心理咨询支持')
    await page.getByRole('button', { name: '关闭', exact: true }).click()

    await page.getByRole('button', { name: '专家团', exact: true }).click()
    await expect(page.getByRole('button', { name: /AI 法律专家/ })).toHaveCount(0)
    await page.getByRole('button', { name: /法务专家团队/ }).click()
    const teamDialog = page.getByRole('dialog')
    for (const category of legalCategories) {
      await expect(teamDialog.getByText(category, { exact: true })).toBeVisible()
    }
    await expect(page.getByText('legal-document-playbook', { exact: true })).toHaveCount(0)
  })

  test('详情弹窗「召唤」与快捷示例图标都跳新建对话并选中专家', async ({ page }) => {
    const expertPosts: string[] = []
    const summonPrompt = '帮我审一份 SaaS 订阅合同的续约条款'

    await page.addInitScript((sessionId) => {
      // 先停在一个历史会话上，用来证明点「召唤」后确实离开了它
      localStorage.setItem('prismclaw-active-conv', sessionId)
    }, SESSION_ID)

    await page.route('**/api/**', async (route) => {
      const request = route.request()
      const path = new URL(request.url()).pathname
      const json = (body: unknown) => route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify(body),
      })
      if (path === '/api/workspaces') {
        return json({ workspaces: [{ id: 'default', name: '默认工作区' }] })
      }
      if (path === '/api/sessions') {
        return json({
          items: [{ id: SESSION_ID, title: '历史会话', created_at: '2026-01-01T00:00:00Z' }],
          has_more: false,
        })
      }
      if (path === '/api/skills' || path === '/api/skills/list') return json([])
      if (path === '/api/experts') {
        return json([
          {
            id: 'legal-document', expertType: 'agent',
            displayName: { en: 'AI Law', zh: 'AI 法律专家' },
            profession: { en: 'Counsel', zh: '资深律师' },
            description: '提供人工智能治理与合规能力',
            avatarUrl: '',
            ability_categories: ['AI 治理'],
            category_id: 'compliance', category_name: '法律合规',
            members: [],
            quickPrompts: [{ en: 'p', zh: summonPrompt }],
          },
        ])
      }
      if (path === `/api/sessions/${SESSION_ID}/expert` && request.method() === 'POST') {
        expertPosts.push(request.postData() ?? '')
        return json({ ...emptyExpertState, expert_id: 'legal-document', source: 'user' })
      }
      if (path === `/api/sessions/${SESSION_ID}`) {
        return json({ id: SESSION_ID, message_count: 0, expert_state: emptyExpertState })
      }
      if (path === `/api/sessions/${SESSION_ID}/messages`) return json([])
      return json({})
    })

    await page.goto('/')
    await page.waitForLoadState('networkidle')
    await page.getByRole('button', { name: /专家·技能/ }).click()

    // ① 「召唤」→ 落到新建对话（landing）+ 草稿态选中专家
    await page.getByRole('button', { name: /AI 法律专家/ }).click()
    await page.getByRole('dialog').getByRole('button', { name: '召唤', exact: true }).click()
    await expect(page.locator('[data-expert-pill]')).toContainText('AI 法律专家')
    // 已离开历史会话：新建对话不留 activeConvId
    expect(await page.evaluate(() => localStorage.getItem('prismclaw-active-conv'))).toBeNull()
    // 关键：不能再向历史会话 PUT 专家（那正是本次要消除的行为）
    expect(expertPosts).toHaveLength(0)

    // ② 快捷示例右侧图标 → 召唤专家 + 预填输入框 + 仍是新建对话
    // 整条文字区域不是按钮（只有右侧图标可点）：每行恰好一个 button。
    await page.getByRole('button', { name: /专家·技能/ }).click()
    await page.getByRole('button', { name: /AI 法律专家/ }).click()
    const promptRows = page.getByRole('dialog').getByRole('listitem')
    await expect(promptRows).toHaveCount(1)
    await expect(promptRows.first().locator('button')).toHaveCount(1)
    await page
      .getByRole('dialog')
      .getByRole('button', { name: new RegExp(`召唤并填入：${summonPrompt}`) })
      .click()
    await expect(page.getByRole('textbox', { name: /发消息/ })).toContainText(summonPrompt)
    await expect(page.locator('[data-expert-pill]')).toContainText('AI 法律专家')
    expect(await page.evaluate(() => localStorage.getItem('prismclaw-active-conv'))).toBeNull()
    expect(expertPosts).toHaveLength(0)
  })

  test('技能弹窗「去使用」跳新建对话并勾选技能', async ({ page }) => {
    const skillPuts: string[] = []

    await page.addInitScript((sessionId) => {
      localStorage.setItem('prismclaw-active-conv', sessionId)
    }, SESSION_ID)

    await page.route('**/api/**', async (route) => {
      const request = route.request()
      const path = new URL(request.url()).pathname
      const json = (body: unknown) => route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify(body),
      })
      if (path === '/api/workspaces') {
        return json({ workspaces: [{ id: 'default', name: '默认工作区' }] })
      }
      if (path === '/api/sessions') {
        return json({
          items: [{ id: SESSION_ID, title: '历史会话', created_at: '2026-01-01T00:00:00Z' }],
          has_more: false,
        })
      }
      if (path === '/api/experts') return json([])
      if (path === '/api/skills' || path === '/api/skills/list') {
        return json([
          { id: SKILL_ID, name: 'draft', description: '起草技能', source: 'system' },
        ])
      }
      if (path === `/api/skills/${SKILL_ID}`) {
        return json({ id: SKILL_ID, name: 'draft', description: '起草技能', body: '技能正文' })
      }
      if (path === `/api/sessions/${SESSION_ID}/skills` && request.method() === 'PUT') {
        skillPuts.push(request.postData() ?? '')
        return json({ selected_skill_ids: [] })
      }
      if (path === `/api/sessions/${SESSION_ID}`) {
        return json({ id: SESSION_ID, message_count: 0, expert_state: emptyExpertState })
      }
      if (path === `/api/sessions/${SESSION_ID}/messages`) return json([])
      return json({})
    })

    await page.goto('/')
    await page.waitForLoadState('networkidle')
    await page.getByRole('button', { name: /专家·技能/ }).click()
    // 一级 tab 精确匹配「技能」（专家 / 专家团 也含"专家"字样，不能用正则）
    await page.getByRole('button', { name: '技能', exact: true }).click()

    // 技能卡是 role=button 的整卡；用可见文本定位，避开与 tab 的重名
    await page.getByRole('button').filter({ hasText: 'draft' }).first().click()
    await page.getByRole('dialog').getByRole('button', { name: '去使用', exact: true }).click()

    // 跳到新建对话 + 输入框出现技能 chip
    expect(await page.evaluate(() => localStorage.getItem('prismclaw-active-conv'))).toBeNull()
    await expect(page.locator('[data-chip-kind="skill"], .input-chip[data-kind="skill"]').first())
      .toBeVisible()
    // 不能再向历史会话 PUT 技能
    expect(skillPuts).toHaveLength(0)
  })

  test('双端专家切换通过 WS 通知回读完整专家与勾选状态', async ({ browser }) => {
    const contextA = await browser.newContext()
    const contextB = await browser.newContext()
    const sockets: Record<'a' | 'b', TestSocket | null> = { a: null, b: null }
    const detailReads = { a: 0, b: 0 }
    const bDetailAuthorization: Array<string | undefined> = []
    let expertState = { ...emptyExpertState, selected_skill_ids: [SKILL_ID] }

    const setup = async (side: 'a' | 'b', page: Page) => {
      await page.addInitScript((sessionId) => {
        localStorage.setItem(
          'prismclaw.auth',
          JSON.stringify({ token: 'e2e-token', userId: 'e2e-user', nickname: '测试用户' }),
        )
        localStorage.setItem('prismclaw-active-conv', sessionId)
      }, SESSION_ID)
      await page.routeWebSocket('**/api/ws', (ws) => {
        sockets[side] = ws
        setTimeout(() => ws.send(frame('hello')), 50)
        ws.onMessage((message) => {
          if (String(message).includes('"identify"')) {
            ws.send(frame('ready', { conversations: [], protocol_version: 1 }))
          }
        })
      })
      await page.route('**/api/**', async (route) => {
        const request = route.request()
        const path = new URL(request.url()).pathname
        const json = (body: unknown) => route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify(body),
        })
        if (path === '/api/workspaces') {
          return json({ workspaces: [{ id: 'default', name: '默认工作区' }] })
        }
        if (path === '/api/sessions') {
          return json({
            items: [{ id: SESSION_ID, title: '双端专家同步', created_at: '2026-01-01T00:00:00Z' }],
            has_more: false,
          })
        }
        if (path === `/api/conversations/${SESSION_ID}/sync`) {
          return json({ settled_seq: 0, run_state: 'idle', messages: [], has_more: false })
        }
        if (path === `/api/sessions/${SESSION_ID}` && request.method() === 'GET') {
          detailReads[side] += 1
          if (side === 'b') bDetailAuthorization.push(request.headers().authorization)
          return json({ id: SESSION_ID, message_count: 0, expert_state: expertState })
        }
        if (path === `/api/sessions/${SESSION_ID}/messages`) return json([])
        if (path === '/api/experts') {
          return json([{
            id: 'writer', expertType: 'agent',
            displayName: { en: 'Writing Expert', zh: '写作专家' },
            profession: { en: 'Writer', zh: '写作' }, description: '生成文稿',
            avatarUrl: '', members: [],
          }])
        }
        if (path === '/api/skills') {
          return json([{
            expert_name: 'writer', expert_description: '写作技能包',
            skills: [
              { id: SKILL_ID, name: 'draft', name_zh: '草稿', description: '生成草稿' },
              { id: 'writer:review', name: 'review', name_zh: '复核', description: '复核文稿' },
            ],
          }])
        }
        if (path === '/api/skills/list') return json([])
        if (path === `/api/sessions/${SESSION_ID}/expert` && request.method() === 'POST') {
          expertState = {
            ...emptyExpertState,
            expert_id: request.postDataJSON().expert_id,
            source: 'user',
            selected_skill_ids: [SKILL_ID, 'writer:review'],
          }
          await json(expertState)
          // 与后端一致：通知只携带 session_id，不携带可写入 store 的专家状态。
          sockets.b?.send(userFrame('expert.state_changed', { session_id: SESSION_ID }))
          return
        }
        return json({})
      })
      await page.goto('/')
    }

    try {
      const pageA = await contextA.newPage()
      const pageB = await contextB.newPage()
      await Promise.all([setup('a', pageA), setup('b', pageB)])
      await expect.poll(() => Boolean(sockets.a && sockets.b)).toBe(true)

      const editorA = pageA.getByRole('textbox', { name: /发消息/ })
      const editorB = pageB.getByRole('textbox', { name: /发消息/ })
      await expect(editorB.locator('[data-chip][data-kind="skill"]')).toHaveCount(1)
      await expect(pageB.locator('[data-expert-pill]')).toHaveCount(0)
      const initialBReads = detailReads.b

      await pageA.getByRole('button', { name: '添加', exact: true }).click()
      await pageA.getByRole('menuitem', { name: '专家', exact: true }).click()
      await pageA.getByRole('button', { name: /写作专家/ }).click()

      await expect(pageA.locator('[data-expert-pill]')).toContainText('写作专家')
      await expect.poll(() => detailReads.b).toBeGreaterThan(initialBReads)
      await expect(pageB.locator('[data-expert-pill]')).toContainText('写作专家')
      await expect(editorA.locator('[data-chip][data-kind="skill"]')).toHaveCount(2)
      await expect(editorB.locator('[data-chip][data-kind="skill"]')).toHaveCount(2)
      await expect(editorB.locator(`[data-value="${SKILL_ID}"]`)).toHaveCount(1)
      await expect(editorB.locator('[data-value="writer:review"]')).toHaveCount(1)
      expect(bDetailAuthorization[bDetailAuthorization.length - 1]).toBe('Bearer e2e-token')
    } finally {
      await Promise.all([contextA.close(), contextB.close()])
    }
  })

  test('连续专家通知的较旧回读不会覆盖较新完整状态', async ({ page }) => {
    let socket = null as TestSocket | null
    let raceMode = false
    let raceReadCount = 0
    let releaseFirstRead = () => {}
    const firstReadBlocked = new Promise<void>((resolve) => { releaseFirstRead = resolve })
    const staleState = {
      ...emptyExpertState,
      expert_id: 'writer',
      source: 'user',
      selected_skill_ids: [SKILL_ID],
    }
    const latestState = {
      ...emptyExpertState,
      expert_id: 'research-team',
      source: 'user',
      selected_skill_ids: ['writer:review'],
      unavailable_reason: 'EXPERT_UNAVAILABLE',
    }

    await page.routeWebSocket('**/api/ws', (ws) => {
      socket = ws
      setTimeout(() => ws.send(frame('hello')), 50)
      ws.onMessage((message) => {
        if (String(message).includes('"identify"')) {
          ws.send(frame('ready', { conversations: [], protocol_version: 1 }))
        }
      })
    })
    await page.route('**/api/**', async (route) => {
      const request = route.request()
      const path = new URL(request.url()).pathname
      const json = (body: unknown) => route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify(body),
      })
      if (path === '/api/workspaces') {
        return json({ workspaces: [{ id: 'default', name: '默认工作区' }] })
      }
      if (path === '/api/sessions') {
        return json({
          items: [{ id: SESSION_ID, title: '专家回读竞态', created_at: '2026-01-01T00:00:00Z' }],
          has_more: false,
        })
      }
      if (path === `/api/conversations/${SESSION_ID}/sync`) {
        return json({ settled_seq: 0, run_state: 'idle', messages: [], has_more: false })
      }
      if (path === `/api/sessions/${SESSION_ID}` && request.method() === 'GET') {
        if (!raceMode) {
          return json({
            id: SESSION_ID,
            message_count: 0,
            expert_state: { ...emptyExpertState, selected_skill_ids: [SKILL_ID] },
          })
        }
        const read = ++raceReadCount
        if (read === 1) await firstReadBlocked
        return json({
          id: SESSION_ID,
          message_count: 0,
          expert_state: read === 1 ? staleState : latestState,
        })
      }
      if (path === `/api/sessions/${SESSION_ID}/messages`) return json([])
      if (path === '/api/experts') {
        return json([
          {
            id: 'writer', expertType: 'agent',
            displayName: { en: 'Writing Expert', zh: '写作专家' },
            profession: { en: 'Writer', zh: '写作' }, description: '生成文稿',
            avatarUrl: '', members: [],
          },
          {
            id: 'research-team', expertType: 'team',
            displayName: { en: 'Research Team', zh: '研究团队' },
            profession: { en: 'Research', zh: '研究' }, description: '协作研究',
            avatarUrl: '', members: [],
          },
        ])
      }
      if (path === '/api/skills') {
        return json([{
          expert_name: 'writer', expert_description: '写作技能包',
          skills: [
            { id: SKILL_ID, name: 'draft', name_zh: '草稿', description: '生成草稿' },
            { id: 'writer:review', name: 'review', name_zh: '复核', description: '复核文稿' },
          ],
        }])
      }
      if (path === '/api/skills/list') return json([])
      return json({})
    })

    await page.goto('/')
    const editor = page.getByRole('textbox', { name: /发消息/ })
    await expect(editor.locator('[data-chip][data-kind="skill"]')).toHaveCount(1)
    await expect.poll(() => socket !== null).toBe(true)

    raceMode = true
    socket!.send(userFrame('expert.state_changed', { session_id: SESSION_ID }))
    await expect.poll(() => raceReadCount).toBe(1)
    socket!.send(userFrame('expert.state_changed', { session_id: SESSION_ID }))
    await expect.poll(() => raceReadCount).toBe(2)

    const pill = page.locator('[data-expert-pill]')
    await expect(pill).toContainText('研究团队')
    await expect(pill).toHaveAttribute('data-unavailable', '')
    await expect(editor.locator('[data-chip][data-kind="skill"]')).toHaveCount(1)
    await expect(editor.locator('[data-value="writer:review"]')).toHaveCount(1)

    const staleResponse = page.waitForResponse((response) =>
      new URL(response.url()).pathname === `/api/sessions/${SESSION_ID}`
      && response.request().method() === 'GET',
    )
    releaseFirstRead()
    await staleResponse
    await page.evaluate(() => new Promise<void>((resolve) => {
      requestAnimationFrame(() => requestAnimationFrame(() => resolve()))
    }))

    await expect(pill).toContainText('研究团队')
    await expect(pill).toHaveAttribute('data-unavailable', '')
    await expect(editor.locator('[data-chip][data-kind="skill"]')).toHaveCount(1)
    await expect(editor.locator('[data-value="writer:review"]')).toHaveCount(1)
    await expect(editor.locator(`[data-value="${SKILL_ID}"]`)).toHaveCount(0)
  })

  test('较新的 WS 回读失败时仍保留本端成功响应', async ({ page }) => {
    let socket = null as TestSocket | null
    let postStarted = false
    let wsReadFailed = false
    let releasePost = () => {}
    const postBlocked = new Promise<void>((resolve) => { releasePost = resolve })
    const previousState = { ...emptyExpertState, expert_id: 'writer', source: 'user' }
    const nextState = {
      ...emptyExpertState,
      expert_id: 'research-team',
      source: 'user',
      selected_skill_ids: [SKILL_ID],
    }

    await page.routeWebSocket('**/api/ws', (ws) => {
      socket = ws
      setTimeout(() => ws.send(frame('hello')), 50)
      ws.onMessage((message) => {
        if (String(message).includes('"identify"')) {
          ws.send(frame('ready', { conversations: [], protocol_version: 1 }))
        }
      })
    })
    await page.route('**/api/**', async (route) => {
      const request = route.request()
      const path = new URL(request.url()).pathname
      const json = (body: unknown, status = 200) => route.fulfill({
        status,
        contentType: 'application/json',
        body: JSON.stringify(body),
      })
      if (path === '/api/workspaces') {
        return json({ workspaces: [{ id: 'default', name: '默认工作区' }] })
      }
      if (path === '/api/sessions') {
        return json({
          items: [{ id: SESSION_ID, title: 'WS 失败竞态', created_at: '2026-01-01T00:00:00Z' }],
          has_more: false,
        })
      }
      if (path === `/api/conversations/${SESSION_ID}/sync`) {
        return json({ settled_seq: 0, run_state: 'idle', messages: [], has_more: false })
      }
      if (path === `/api/sessions/${SESSION_ID}` && request.method() === 'GET') {
        if (postStarted) {
          wsReadFailed = true
          return json({ detail: 'temporary read failure' }, 500)
        }
        return json({ id: SESSION_ID, message_count: 0, expert_state: previousState })
      }
      if (path === `/api/sessions/${SESSION_ID}/messages`) return json([])
      if (path === '/api/experts') {
        return json([
          {
            id: 'writer', expertType: 'agent',
            displayName: { en: 'Writing Expert', zh: '写作专家' },
            profession: { en: 'Writer', zh: '写作' }, description: '生成文稿',
            avatarUrl: '', members: [],
          },
          {
            id: 'research-team', expertType: 'team',
            displayName: { en: 'Research Team', zh: '研究团队' },
            profession: { en: 'Research', zh: '研究' }, description: '协作研究',
            avatarUrl: '', members: [],
          },
        ])
      }
      if (path === '/api/skills') {
        return json([{
          expert_name: 'writer', expert_description: '写作技能包',
          skills: [{ id: SKILL_ID, name: 'draft', name_zh: '草稿', description: '生成草稿' }],
        }])
      }
      if (path === '/api/skills/list') return json([])
      if (path === `/api/sessions/${SESSION_ID}/expert` && request.method() === 'POST') {
        postStarted = true
        await postBlocked
        return json(nextState)
      }
      return json({})
    })

    await page.goto('/')
    const pill = page.locator('[data-expert-pill]')
    await expect(pill).toContainText('写作专家')
    await expect.poll(() => socket !== null).toBe(true)

    await pill.getByRole('button', { name: '写作专家', exact: true }).click()
    await page.getByRole('button', { name: /研究团队/ }).click()
    await expect.poll(() => postStarted).toBe(true)
    socket!.send(userFrame('expert.state_changed', { session_id: SESSION_ID }))
    await expect.poll(() => wsReadFailed).toBe(true)
    releasePost()

    await expect(pill).toContainText('研究团队')
    await expect(
      page.getByRole('textbox', { name: /发消息/ }).locator(`[data-value="${SKILL_ID}"]`),
    ).toHaveCount(1)
  })

  test('失败恢复的旧回读不会覆盖较新的 WS 完整状态', async ({ page }) => {
    let socket = null as TestSocket | null
    let recoveryMode = false
    let recoveryStarted = false
    let releaseRecovery = () => {}
    const recoveryBlocked = new Promise<void>((resolve) => { releaseRecovery = resolve })
    const staleState = {
      ...emptyExpertState,
      expert_id: 'writer',
      source: 'user',
      selected_skill_ids: [SKILL_ID],
    }
    const latestState = {
      ...emptyExpertState,
      expert_id: 'research-team',
      source: 'user',
      selected_skill_ids: ['writer:review'],
    }

    await page.routeWebSocket('**/api/ws', (ws) => {
      socket = ws
      setTimeout(() => ws.send(frame('hello')), 50)
      ws.onMessage((message) => {
        if (String(message).includes('"identify"')) {
          ws.send(frame('ready', { conversations: [], protocol_version: 1 }))
        }
      })
    })
    await page.route('**/api/**', async (route) => {
      const request = route.request()
      const path = new URL(request.url()).pathname
      const json = (body: unknown, status = 200) => route.fulfill({
        status,
        contentType: 'application/json',
        body: JSON.stringify(body),
      })
      if (path === '/api/workspaces') {
        return json({ workspaces: [{ id: 'default', name: '默认工作区' }] })
      }
      if (path === '/api/sessions') {
        return json({
          items: [{ id: SESSION_ID, title: '失败恢复竞态', created_at: '2026-01-01T00:00:00Z' }],
          has_more: false,
        })
      }
      if (path === `/api/conversations/${SESSION_ID}/sync`) {
        return json({ settled_seq: 0, run_state: 'idle', messages: [], has_more: false })
      }
      if (path === `/api/sessions/${SESSION_ID}` && request.method() === 'GET') {
        if (recoveryMode && !recoveryStarted) {
          recoveryStarted = true
          await recoveryBlocked
          return json({ id: SESSION_ID, message_count: 0, expert_state: staleState })
        }
        return json({
          id: SESSION_ID,
          message_count: 0,
          expert_state: recoveryMode ? latestState : staleState,
        })
      }
      if (path === `/api/sessions/${SESSION_ID}/messages`) return json([])
      if (path === '/api/experts') {
        return json([
          {
            id: 'writer', expertType: 'agent',
            displayName: { en: 'Writing Expert', zh: '写作专家' },
            profession: { en: 'Writer', zh: '写作' }, description: '生成文稿',
            avatarUrl: '', members: [],
          },
          {
            id: 'research-team', expertType: 'team',
            displayName: { en: 'Research Team', zh: '研究团队' },
            profession: { en: 'Research', zh: '研究' }, description: '协作研究',
            avatarUrl: '', members: [],
          },
        ])
      }
      if (path === '/api/skills') {
        return json([{
          expert_name: 'writer', expert_description: '写作技能包',
          skills: [
            { id: SKILL_ID, name: 'draft', name_zh: '草稿', description: '生成草稿' },
            { id: 'writer:review', name: 'review', name_zh: '复核', description: '复核文稿' },
          ],
        }])
      }
      if (path === '/api/skills/list') return json([])
      if (path === `/api/sessions/${SESSION_ID}/expert` && request.method() === 'POST') {
        return json({ detail: { code: 'EXPERT_UNAVAILABLE', message: '模拟失败' } }, 409)
      }
      return json({})
    })

    await page.goto('/')
    const pill = page.locator('[data-expert-pill]')
    await expect(pill).toContainText('写作专家')
    await expect.poll(() => socket !== null).toBe(true)

    recoveryMode = true
    await pill.getByRole('button', { name: '写作专家', exact: true }).click()
    await page.getByRole('button', { name: /研究团队/ }).click()
    await expect.poll(() => recoveryStarted).toBe(true)

    socket!.send(userFrame('expert.state_changed', { session_id: SESSION_ID }))
    await expect(pill).toContainText('研究团队')
    const editor = page.getByRole('textbox', { name: /发消息/ })
    await expect(editor.locator('[data-value="writer:review"]')).toHaveCount(1)

    const staleResponse = page.waitForResponse((response) =>
      new URL(response.url()).pathname === `/api/sessions/${SESSION_ID}`
      && response.request().method() === 'GET',
    )
    releaseRecovery()
    await staleResponse
    await page.evaluate(() => new Promise<void>((resolve) => {
      requestAnimationFrame(() => requestAnimationFrame(() => resolve()))
    }))

    await expect(pill).toContainText('研究团队')
    await expect(editor.locator('[data-value="writer:review"]')).toHaveCount(1)
    await expect(editor.locator(`[data-value="${SKILL_ID}"]`)).toHaveCount(0)
  })

  test('技能 tab 默认请求 15 个资产技能，并按列表 id 隔离详情响应', async ({ page }) => {
    const detailRequests: string[] = []
    const skillListRequests: URL[] = []
    let releaseFirstResponse = () => {}
    const firstResponseBlocked = new Promise<void>((resolve) => {
      releaseFirstResponse = resolve
    })
    const baseSkills = Array.from({ length: 15 }, (_, index) => {
      const name = index === 0 ? 'pdf' : index === 1 ? 'docx' : `asset-${index}`
      return {
        id: name,
        name,
        description: `${name.toUpperCase()} 资产技能`,
        origin: 'bundled',
        category: '文档处理',
      }
    })

    await page.route('**/api/**', async (route) => {
      const url = new URL(route.request().url())
      const path = url.pathname
      const json = (body: unknown) => route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify(body),
      })
      if (path === '/api/workspaces') {
        return json({ workspaces: [{ id: 'default', name: '默认工作区' }] })
      }
      if (path === '/api/sessions') return json({ items: [], has_more: false })
      if (path === '/api/experts' || path === '/api/skills') return json([])
      if (path === '/api/skills/list') {
        skillListRequests.push(url)
        if (url.searchParams.get('scope') === 'all') {
          return json([...baseSkills, {
            id: 'writer:shared', name: 'shared', description: '不应显示的专家技能',
            origin: 'expert', expert_name: 'writer', expert_type: 'agent',
          }])
        }
        return json(baseSkills)
      }
      if (path.startsWith('/api/skills/')) {
        const skillId = decodeURIComponent(path.slice('/api/skills/'.length))
        detailRequests.push(skillId)
        if (skillId === 'pdf') await firstResponseBlocked
        return json({
          name: skillId,
          description: `${skillId} 详情`,
          body: `${skillId.toUpperCase()}_BODY`,
          origin: 'bundled',
          editable: false,
        })
      }
      return json({})
    })

    await page.goto('/')
    await page.getByRole('button', { name: /专家·技能/ }).click()
    await page.getByRole('button', { name: '技能', exact: true }).click()
    const skillCards = page.locator('.app-card[role="button"]')
    await expect(skillCards).toHaveCount(15)
    await expect(page.getByText('不应显示的专家技能', { exact: true })).toHaveCount(0)
    expect(skillListRequests).toHaveLength(1)
    expect(skillListRequests[0].searchParams.get('scope')).toBeNull()
    expect(skillListRequests[0].searchParams.get('workspace_id')).toBe('default')

    await skillCards.filter({ hasText: 'PDF 资产技能' }).click()
    await expect.poll(() => detailRequests.length).toBe(1)
    await page.getByRole('button', { name: '关闭', exact: true }).click()
    await skillCards.filter({ hasText: 'DOCX 资产技能' }).click()
    await expect(page.getByText('DOCX_BODY', { exact: true })).toBeVisible()

    const firstResponse = page.waitForResponse((response) =>
      new URL(response.url()).pathname === '/api/skills/pdf',
    )
    releaseFirstResponse()
    await firstResponse

    expect(detailRequests).toEqual(['pdf', 'docx'])
    await expect(page.getByText('DOCX_BODY', { exact: true })).toBeVisible()
    await expect(page.getByText('PDF_BODY', { exact: true })).toHaveCount(0)
  })
})
