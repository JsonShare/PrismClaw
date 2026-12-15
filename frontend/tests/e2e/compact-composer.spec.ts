import { expect, test, type Page } from '@playwright/test'

// 定时任务「执行内容」精简咨询框回归：三按钮布局、工具面板互斥、portal 不被裁切。
// 用桩 API，无需后端。

test.describe('执行内容精简咨询框', () => {
  test.beforeEach(async ({ page }) => {
    await page.addInitScript(() => {
      localStorage.setItem(
        'prismclaw.auth.v1',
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
      const json = (body: unknown) => route.fulfill({
        status: 200, contentType: 'application/json', body: JSON.stringify(body),
      })
      if (path === '/api/ws') return route.continue()
      if (path === '/api/workspaces') {
        return json({ workspaces: [{ id: 'default', name: '默认工作区' }] })
      }
      if (path === '/api/sessions') return json({ items: [], has_more: false })
      if (path === '/api/scheduled-tasks' && route.request().method() === 'GET') return json([])
      return json({})
    })
  })

  const openCreate = async (page: Page) => {
    await page.goto('/')
    await page.locator('.sidebar-nav-row').filter({ hasText: '定时任务' }).first().click()
    await page.getByRole('button', { name: '新建任务' }).first().click()
    await page.getByRole('button', { name: '自定义创建' }).click()
    await expect(page.getByText('新建定时任务')).toBeVisible()
  }

  test('底部三按钮齐全，无呼吸灯 / 润色 / 发送', async ({ page }) => {
    await openCreate(page)
    const modal = page.getByText('新建定时任务').locator('xpath=ancestor::div[contains(@class,"overlay-panel")][1]')

    await expect(page.getByRole('button', { name: '默认工作区', exact: true })).toBeVisible()
    await expect(page.getByLabel('选择专家或技能')).toBeVisible()
    await expect(page.getByLabel('语音输入')).toBeVisible()
    await expect(page.getByLabel('发送', { exact: true })).toHaveCount(0)
    await expect(page.getByLabel('优化输入')).toHaveCount(0)

    await expect(modal.locator('.rich-input').first()).toBeVisible()
    // 呼吸灯定义在 .input-surface 上，本组件刻意不用
    await expect(modal.locator('.input-surface')).toHaveCount(0)
  })

  test('➕ 只显示专家 / 技能，且面板 portal 到 body 不被裁切', async ({ page }) => {
    await openCreate(page)
    await page.getByLabel('选择专家或技能').click()
    const menu = page.locator('[data-floating-panel]').first()
    await expect(menu).toBeVisible()
    await expect(menu.getByText('专家')).toBeVisible()
    await expect(menu.getByText('技能')).toBeVisible()
    await expect(menu.getByText('上传文件')).toHaveCount(0)
    await expect(menu.getByText('引用文件')).toHaveCount(0)
    await expect(menu.getByText('连接器')).toHaveCount(0)
    // portal 后是 body 直接子节点，不在弹窗滚动容器内
    expect(await menu.evaluate((el) => Boolean(el.closest('.overflow-y-auto')))).toBe(false)
  })

  test('展开专家子面板时主菜单保持可见，两个浮层互不覆盖', async ({ page }) => {
    await openCreate(page)
    await page.getByLabel('选择专家或技能').click()
    const menu = page.getByRole('menu')
    await expect(menu).toBeVisible()
    await menu.getByText('专家', { exact: true }).hover()
    const expertSearch = page.getByPlaceholder('搜索专家')
    await expect(expertSearch).toBeVisible()
    await expect(menu.getByRole('menuitem', { name: /专家/ })).toBeVisible()
    const menuBox = await menu.boundingBox()
    const panelBox = await expertSearch.locator('xpath=ancestor::div[contains(@class,"overlay-panel")][1]').boundingBox()
    expect(menuBox).not.toBeNull()
    expect(panelBox).not.toBeNull()
    expect(menuBox!.x + menuBox!.width).toBeLessThanOrEqual(panelBox!.x)
  })
})
