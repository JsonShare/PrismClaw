import { expect, test, type Page } from '@playwright/test'

const frame = (type: string, data: Record<string, unknown> = {}) =>
  JSON.stringify({ type, conversation_id: null, seq: 0, ts: Date.now(), data })

async function openPreferences(page: Page) {
  await page.goto('/')
  await page.getByRole('button', { name: /测试用户/ }).first().click()
  await page.getByRole('button', { name: '设置', exact: true }).click()
  await page.getByRole('button', { name: '偏好设置', exact: true }).click()
}

test.describe('偏好设置下拉框', () => {
  test.beforeEach(async ({ page }) => {
    await page.addInitScript(() => {
      localStorage.setItem('prismclaw.auth.v1', JSON.stringify({
        token: 'e2e-token', userId: 'e2e-user', nickname: '测试用户',
      }))
      localStorage.setItem('prismclaw-theme', 'dark')
      localStorage.removeItem('prismclaw-active-conv')
    })
    await page.routeWebSocket('**/api/ws', (ws) => {
      setTimeout(() => ws.send(frame('hello')), 30)
      ws.onMessage((message) => {
        if (String(message).includes('"identify"')) {
          ws.send(frame('ready', { conversations: [], protocol_version: 1 }))
        }
      })
    })
    await page.route('**/api/**', async (route) => {
      const path = new URL(route.request().url()).pathname
      const json = (body: unknown) => route.fulfill({
        status: 200, contentType: 'application/json', body: JSON.stringify(body),
      })
      if (path === '/api/workspaces') {
        return json({ workspaces: [{ id: 'default', name: '默认工作区' }] })
      }
      if (path === '/api/sessions') return json({ items: [], has_more: false })
      if (path === '/api/experts' || path === '/api/skills' || path === '/api/skills/list') {
        return json([])
      }
      return json({})
    })
  })

  test('对话宽度的全部选项不被设置卡片裁切，选择后值更新', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 })
    await openPreferences(page)
    const trigger = page.getByRole('button', { name: '对话宽度', exact: true })
    await trigger.click()
    const option = page.getByRole('option', { name: '加宽', exact: true })
    await option.waitFor()

    const fullyVisible = await option.evaluate((el) => {
      const rect = el.getBoundingClientRect()
      let node = el.parentElement
      while (node) {
        const style = getComputedStyle(node)
        if (/(hidden|clip|auto|scroll)/.test(`${style.overflow}${style.overflowY}`)) {
          const bounds = node.getBoundingClientRect()
          if (rect.top < bounds.top - 0.5 || rect.bottom > bounds.bottom + 0.5) {
            return false
          }
        }
        node = node.parentElement
      }
      return [rect.top + 3, rect.top + rect.height / 2, rect.bottom - 3].every((y) => {
        const hit = document.elementFromPoint(rect.left + rect.width / 2, y)
        return hit === el || el.contains(hit)
      })
    })
    expect(fullyVisible).toBe(true)

    await option.click()
    await expect(trigger).toContainText('加宽')
    await expect(page.getByRole('listbox', { name: '对话宽度' })).toHaveCount(0)
  })
})
