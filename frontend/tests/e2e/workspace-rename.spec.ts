import { expect, test, type Page } from '@playwright/test'

// G1 工作区改名：菜单项重命名按钮 → rename 面板（预填当前名称）→ PATCH /api/workspaces/{id}
// → 列表刷新显示新名称；失败在面板内显示错误。用桩 API，无需后端。

const WS_ID = 'ws-demo'
const WS_NAME = '演示工作区'
const NEW_NAME = '改名后工作区'

interface StubOptions {
  /** true 时 PATCH 返回 500，模拟后端改名失败 */
  failRename?: boolean
}

/** 组装桩 API：workspaces 列表随改名联动，PATCH 行为可按用例定制。 */
async function stubApi(page: Page, opts: StubOptions = {}) {
  const calls = { patchCount: 0 }
  let list = [
    { id: 'default', name: '默认工作区' },
    { id: WS_ID, name: WS_NAME },
  ]
  await page.addInitScript(() => {
    localStorage.setItem(
      'prismclaw.auth',
      JSON.stringify({ token: 'e2e-token', userId: 'e2e-user', nickname: '测试用户' }),
    )
  })
  await page.routeWebSocket('**/api/ws', (ws) => {
    setTimeout(() => ws.send(JSON.stringify({
      type: 'hello', conversation_id: null, seq: 0, ts: Date.now(), data: {},
    })), 50)
  })
  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname
    const json = (body: unknown, status = 200) => route.fulfill({
      status, contentType: 'application/json', body: JSON.stringify(body),
    })
    if (path === '/api/ws') return route.continue()
    if (path === `/api/workspaces/${WS_ID}` && route.request().method() === 'PATCH') {
      calls.patchCount += 1
      if (opts.failRename) return json({ detail: '改名被后端拒绝' }, 500)
      const body = JSON.parse(route.request().postData() || '{}') as { name?: string }
      list = list.map((w) => (w.id === WS_ID ? { ...w, name: body.name ?? w.name } : w))
      return json({ workspace: { id: WS_ID, name: body.name, sandbox_tier: 'standard' } })
    }
    if (path === '/api/workspaces') return json({ workspaces: list })
    if (path === '/api/sessions') return json({ items: [], has_more: false })
    return json({})
  })
  return calls
}

const openMenu = async (page: Page) => {
  await page.goto('/')
  // 落地页工作区切换入口（菜单关闭时只有触发按钮命中该名称）
  await page.getByRole('button', { name: '默认工作区', exact: true }).first().click()
  await expect(page.getByRole('menu')).toBeVisible()
}

test.describe('工作区改名（G1）', () => {
  test('打开菜单 → 点重命名 → 面板预填当前名 → 提交后列表显示新名称', async ({ page }) => {
    const calls = await stubApi(page)
    await openMenu(page)

    await page.getByRole('button', { name: '重命名', exact: true }).click()
    const input = page.getByPlaceholder('请输入工作区名称')
    await expect(page.getByText('重命名工作区')).toBeVisible()
    await expect(input).toHaveValue(WS_NAME)

    await input.fill(NEW_NAME)
    await input.press('Enter')
    expect(calls.patchCount).toBe(1)

    // 提交成功后面板与菜单关闭；重新打开菜单，列表显示新名称、旧名称消失
    await expect(page.getByRole('menu')).toHaveCount(0)
    await page.getByRole('button', { name: '默认工作区', exact: true }).first().click()
    await expect(page.getByRole('menu')).toBeVisible()
    await expect(page.getByRole('menu').getByText(NEW_NAME)).toBeVisible()
    await expect(page.getByRole('menu').getByText(WS_NAME)).toHaveCount(0)
  })

  test('改名失败错误显示在面板内，取消后返回菜单', async ({ page }) => {
    const calls = await stubApi(page, { failRename: true })
    await openMenu(page)

    await page.getByRole('button', { name: '重命名', exact: true }).click()
    await page.getByPlaceholder('请输入工作区名称').fill(NEW_NAME)
    await page.getByRole('button', { name: '保存', exact: true }).click()

    // 失败不关闭面板，错误文案可见
    await expect(page.getByText('重命名工作区')).toBeVisible()
    await expect(page.getByText('改名被后端拒绝')).toBeVisible()
    expect(calls.patchCount).toBe(1)

    // 取消返回菜单，工作区仍是原名
    await page.getByRole('button', { name: '取消', exact: true }).click()
    await expect(page.getByRole('menu').getByText(WS_NAME)).toBeVisible()
  })
})
