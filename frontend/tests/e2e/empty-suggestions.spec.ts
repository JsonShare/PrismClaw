import { expect, test, type Page } from '@playwright/test'

// 空态「试一试」按工作台（业务域）加载案例。
//
// 数据在构建期由 scripts/compile/domains-registry.mjs 从各子包
// `subpackages/<域>/suggestions.json` 注入 DOMAIN_SUGGESTIONS_MAP，
// 未选工作台或该域无案例时回落 src/data/defaultSuggestions.json。
//
// 登录态与接口 mock 复用 expert-input.spec.ts 的手法：写入 localStorage
// 鉴权，并把会话接口打桩成空会话，让中间栏落在空态。

const SESSION_ID = 'sess-suggestions-e2e'
const WORKBENCH_KEY = 'prismclaw.workbench-domain'

/** 空会话的专家状态，字段与 src/stores/session.ts 的 ExpertState 对齐。 */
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

interface TestSocket {
  send: (data: string) => void
}

const frame = (type: string, data: Record<string, unknown> = {}) =>
  JSON.stringify({ type, conversation_id: SESSION_ID, seq: 0, ts: Date.now(), data })

/** 打开空态首页：鉴权 + workspace 桩 + 新对话态（landing） */
async function openEmptyChat(page: Page, domain: string | null) {
  await page.addInitScript(
    ({ workbenchKey, domain }) => {
      localStorage.setItem(
        'prismclaw.auth.v1',
        JSON.stringify({ token: 'e2e-token', userId: 'e2e-user', nickname: '测试用户' }),
      )
      // 不设 prismclaw-active-conv：只有「新对话」态才是 landing 布局，
      // 才会渲染「试一试」；打开历史会话会落到另一套空态。
      localStorage.removeItem('prismclaw-active-conv')
      if (domain) localStorage.setItem(workbenchKey, domain)
      else localStorage.removeItem(workbenchKey)
    },
    { workbenchKey: WORKBENCH_KEY, domain },
  )

  await page.routeWebSocket('**/api/ws', (ws) => {
    setTimeout(() => ws.send(frame('hello')), 50)
    ws.onMessage((message) => {
      if (String(message).includes('"identify"')) {
        ws.send(frame('ready', { conversations: [], protocol_version: 1 }))
      }
    })
  })

  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname
    const json = (body: unknown) =>
      route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) })
    if (path === '/api/workspaces') {
      return json({ workspaces: [{ id: 'default', name: '默认工作区' }] })
    }
    if (path === '/api/sessions') {
      return json({
        items: [{ id: SESSION_ID, title: '空态测试', created_at: '2026-01-01T00:00:00Z' }],
        has_more: false,
      })
    }
    if (path === `/api/sessions/${SESSION_ID}`) {
      return json({ id: SESSION_ID, message_count: 0, expert_state: emptyExpertState })
    }
    if (path === `/api/sessions/${SESSION_ID}/messages`) return json([])
    if (path === '/api/domains/manifests') {
      return json([
        { key: 'medical', label: '医疗工作台', icon: '', path: '', menus: [], pages: [] },
        { key: 'legal', label: '法律工作台', icon: '', path: '', menus: [], pages: [] },
      ])
    }
    if (path === '/api/experts' || path === '/api/skills' || path === '/api/skills/list') {
      return json([])
    }
    return json({})
  })

  await page.goto('/')
}

/** 读取「试一试」下方分组 tab 的全部文案（不含案例行） */
async function readGroupTabs(page: Page): Promise<string[]> {
  const rail = page.locator('div.relative.mt-2 > div[class*="overflow-x-auto"]').first()
  await expect(rail).toBeVisible()
  return rail.locator('button').allInnerTexts()
}

test.describe('空态「试一试」按工作台加载案例', () => {
  test('未选工作台时展示默认池，且不再有一级场景 tab', async ({ page }) => {
    await openEmptyChat(page, null)

    await expect(page.getByText('试一试', { exact: true })).toBeVisible()

    // 默认池分组：全部 + 5 组（顺序即 DOM 顺序）
    expect(await readGroupTabs(page)).toEqual([
      '全部',
      '创作文档',
      '沟通协作',
      '分析数据',
      '制作PPT',
      '定期帮你做',
    ])

    // 一级场景 tab 已删除
    for (const label of ['医疗场景', '法律场景', '办公场景', '科研场景']) {
      await expect(page.getByText(label, { exact: true })).toHaveCount(0)
    }

    // 最多 3 条案例 + 「换一换」
    await expect(page.getByRole('button', { name: '换一换' })).toBeVisible()
  })

  test('选中医疗工作台后展示医疗域分组', async ({ page }) => {
    await openEmptyChat(page, 'medical')

    expect(await readGroupTabs(page)).toEqual([
      '全部',
      '病历整理',
      '临床决策',
      '文献检索',
      '数据分析',
      '标书课题',
    ])
  })

  test('选中法律工作台后展示法律域分组', async ({ page }) => {
    await openEmptyChat(page, 'legal')

    expect(await readGroupTabs(page)).toEqual([
      '全部',
      '合同风险审查',
      '合同修订',
      '违约责任核查',
      '付款条款核查',
      '外贸合同',
    ])
  })

  test('工作台 key 已被裁剪时回落默认池', async ({ page }) => {
    // 模拟 localStorage 残留一个当前构建不存在的域 key
    await openEmptyChat(page, 'not-a-real-domain')

    expect(await readGroupTabs(page)).toEqual([
      '全部',
      '创作文档',
      '沟通协作',
      '分析数据',
      '制作PPT',
      '定期帮你做',
    ])
  })

  test('切换工作台后分组筛选重置为「全部」', async ({ page }) => {
    await openEmptyChat(page, 'medical')

    // 先选中一个非「全部」的分组
    await page.getByRole('button', { name: '临床决策', exact: true }).click()
    await expect(page.getByRole('button', { name: '临床决策', exact: true })).toHaveAttribute(
      'aria-pressed',
      'true',
    )

    // 走真实切换器：点胶囊 → 选「法律工作台」
    await page.getByTitle('切换工作台').click()
    await page.getByRole('option', { name: /法律工作台/ }).click()

    expect(await readGroupTabs(page)).toEqual([
      '全部',
      '合同风险审查',
      '合同修订',
      '违约责任核查',
      '付款条款核查',
      '外贸合同',
    ])
    // 分组筛选被重置：新域的第一个 tab「全部」处于选中态
    await expect(page.getByRole('button', { name: '全部', exact: true })).toHaveAttribute(
      'aria-pressed',
      'true',
    )
  })
})
