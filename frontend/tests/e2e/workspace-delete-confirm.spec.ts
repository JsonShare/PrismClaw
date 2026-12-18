import { expect, test, type Page } from '@playwright/test'

// G2 删除工作区二次确认：点垃圾桶只弹 ConfirmModal；取消不删除；确认才发 DELETE；
// 删除失败弹层不关闭并显示错误。用桩 API，无需后端。

const WS_ID = 'ws-demo'
const WS_NAME = '演示工作区'

interface StubOptions {
  /** true 时 DELETE 返回 500，模拟后端删除失败 */
  failDelete?: boolean
  /** true 时 DELETE 返回 200 + ok:false（rmtree 全失败，目录与 meta 保留可重试） */
  deleteOkFalse?: boolean
  /** DELETE 成功响应里的 failed_sessions（部分会话清理失败数） */
  failedSessions?: number
  /** DELETE 响应延迟毫秒数，模拟慢响应（断言删除在途状态） */
  slowDeleteMs?: number
}

/** 组装桩 API：workspaces 列表随删除联动（删除成功后条目消失），DELETE 行为可按用例定制。 */
async function stubApi(page: Page, opts: StubOptions = {}) {
  const calls = { deleteCount: 0 }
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
    if (path === `/api/workspaces/${WS_ID}` && route.request().method() === 'DELETE') {
      calls.deleteCount += 1
      if (opts.slowDeleteMs) {
        await new Promise((resolve) => { setTimeout(resolve, opts.slowDeleteMs) })
      }
      if (opts.failDelete) return json({ detail: '删除被后端拒绝' }, 500)
      if (opts.deleteOkFalse) {
        // 后端语义：rmtree（含复活复查）全部失败 → 200 + ok:false，目录与 meta 保留
        return json({ ok: false, deleted_sessions: 0, failed_sessions: 0 })
      }
      list = list.filter((w) => w.id !== WS_ID)
      return json({ ok: true, deleted_sessions: 0, failed_sessions: opts.failedSessions ?? 0 })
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

test.describe('删除工作区二次确认（G2）', () => {
  test('点删除图标先出确认弹层，取消后工作区仍在且不发删除请求', async ({ page }) => {
    const calls = await stubApi(page)
    await openMenu(page)

    await page.getByRole('button', { name: '删除目录' }).click()
    await expect(page.getByText('删除工作区？')).toBeVisible()
    await expect(
      page.getByText(`将永久删除工作区"${WS_NAME}"及其全部文件与该工作区的全部会话，且无法撤销。`),
    ).toBeVisible()

    await page.getByRole('button', { name: '取消', exact: true }).click()
    await expect(page.getByText('删除工作区？')).toHaveCount(0)
    // 菜单保持打开，工作区仍在
    await expect(page.getByRole('menu').getByText(WS_NAME)).toBeVisible()
    expect(calls.deleteCount).toBe(0)
  })

  test('确认后才发 DELETE，弹层关闭且工作区从列表消失', async ({ page }) => {
    const calls = await stubApi(page)
    await openMenu(page)

    await page.getByRole('button', { name: '删除目录' }).click()
    await expect(page.getByText('删除工作区？')).toBeVisible()
    await page.getByRole('button', { name: '删除', exact: true }).click()

    await expect(page.getByText('删除工作区？')).toHaveCount(0)
    expect(calls.deleteCount).toBe(1)
    // 菜单仍在，删除成功后列表刷新，工作区消失
    await expect(page.getByRole('menu').getByText(WS_NAME)).toHaveCount(0)
  })

  test('删除失败弹层不关闭，错误文案在弹层内可见', async ({ page }) => {
    const calls = await stubApi(page, { failDelete: true })
    await openMenu(page)

    await page.getByRole('button', { name: '删除目录' }).click()
    await page.getByRole('button', { name: '删除', exact: true }).click()

    await expect(page.getByText('删除工作区？')).toBeVisible()
    await expect(page.getByText('删除被后端拒绝')).toBeVisible()
    expect(calls.deleteCount).toBe(1)
    // 工作区仍在，取消后菜单里依旧可见
    await page.getByRole('button', { name: '取消', exact: true }).click()
    await expect(page.getByRole('menu').getByText(WS_NAME)).toBeVisible()
  })

  test('删除成功但部分会话清理失败时菜单顶部显示警告，菜单关闭后消失', async ({ page }) => {
    const calls = await stubApi(page, { failedSessions: 2 })
    await openMenu(page)

    await page.getByRole('button', { name: '删除目录' }).click()
    await page.getByRole('button', { name: '删除', exact: true }).click()

    // 删除完成：弹层关闭、工作区消失，但清理失败不静默
    await expect(page.getByText('删除工作区？')).toHaveCount(0)
    expect(calls.deleteCount).toBe(1)
    await expect(page.getByRole('menu').getByText(WS_NAME)).toHaveCount(0)
    await expect(
      page.getByRole('menu').getByText('工作区已删除，但部分会话清理失败'),
    ).toBeVisible()

    // 警告保留直到菜单关闭：关闭再开即消失
    await page.keyboard.press('Escape')
    await expect(page.getByRole('menu')).toHaveCount(0)
    await page.getByRole('button', { name: '默认工作区', exact: true }).first().click()
    await expect(page.getByRole('menu')).toBeVisible()
    await expect(page.getByText('工作区已删除，但部分会话清理失败')).toHaveCount(0)
  })

  test('DELETE 响应 ok:false：弹层不关、错误可见、工作区仍在', async ({ page }) => {
    const calls = await stubApi(page, { deleteOkFalse: true })
    await openMenu(page)

    await page.getByRole('button', { name: '删除目录' }).click()
    await page.getByRole('button', { name: '删除', exact: true }).click()

    // 删除未完成（目录与 meta 保留、可重试）：与 G2 失败语义一致，弹层不关、错误可见
    await expect(page.getByText('删除工作区？')).toBeVisible()
    await expect(page.getByText('删除未完成，请重试')).toBeVisible()
    expect(calls.deleteCount).toBe(1)
    // 工作区仍在（不当成功处理、列表不刷掉），取消后菜单里依旧可见
    await page.getByRole('button', { name: '取消', exact: true }).click()
    await expect(page.getByRole('menu').getByText(WS_NAME)).toBeVisible()
  })

  test('DELETE ok:false 且目标为激活工作区时不回落 default', async ({ page }) => {
    const calls = await stubApi(page, { deleteOkFalse: true })
    await openMenu(page)

    // 先选中 WS 成为激活工作区（选中后菜单关闭，触发按钮显示其名）
    await page.getByRole('button', { name: WS_NAME, exact: true }).click()
    await expect(page.getByRole('button', { name: WS_NAME, exact: true })).toBeVisible()

    // 在激活工作区上触发删除
    await page.getByRole('button', { name: WS_NAME, exact: true }).click()
    await expect(page.getByRole('menu')).toBeVisible()
    await page.getByRole('button', { name: '删除目录' }).click()
    await page.getByRole('button', { name: '删除', exact: true }).click()

    // 删除未完成：弹层不关、错误可见
    await expect(page.getByText('删除工作区？')).toBeVisible()
    await expect(page.getByText('删除未完成，请重试')).toBeVisible()
    expect(calls.deleteCount).toBe(1)

    // 不回落 default：关弹层与菜单后，切换按钮仍显示 WS 名而非「默认工作区」
    await page.getByRole('button', { name: '取消', exact: true }).click()
    await page.keyboard.press('Escape')
    await expect(page.getByRole('button', { name: WS_NAME, exact: true })).toBeVisible()
    await expect(page.getByRole('button', { name: '默认工作区', exact: true })).toHaveCount(0)
  })

  test('删除当前激活工作区后回落 default（G2 §2.2 验收项）', async ({ page }) => {
    await stubApi(page)
    await openMenu(page)

    // 先选中 WS 使其成为当前激活工作区（选中后菜单关闭，触发按钮显示其名）
    await page.getByRole('button', { name: WS_NAME, exact: true }).click()
    await expect(page.getByRole('button', { name: WS_NAME, exact: true })).toBeVisible()

    // 在激活工作区上删除
    await page.getByRole('button', { name: WS_NAME, exact: true }).click()
    await expect(page.getByRole('menu')).toBeVisible()
    await page.getByRole('button', { name: '删除目录' }).click()
    await page.getByRole('button', { name: '删除', exact: true }).click()
    await expect(page.getByText('删除工作区？')).toHaveCount(0)
    await expect(page.getByRole('menu').getByText(WS_NAME)).toHaveCount(0)

    // 回落 default：关闭菜单后触发按钮显示「默认工作区」（不回落会显示裸 id ws-demo）
    await page.keyboard.press('Escape')
    await expect(page.getByRole('button', { name: '默认工作区', exact: true })).toBeVisible()
  })

  test('弹层焦点陷阱：Tab/Shift+Tab 在弹层内循环，不落到底层菜单按钮', async ({ page }) => {
    await stubApi(page)
    await openMenu(page)

    await page.getByRole('button', { name: '删除目录' }).click()
    await expect(page.getByText('删除工作区？')).toBeVisible()

    const cancel = page.getByRole('button', { name: '取消', exact: true })
    const confirm = page.getByRole('button', { name: '删除', exact: true })
    // destructive 弹层初始焦点在「取消」
    await expect(cancel).toBeFocused()
    // Tab 循环：取消 → 删除 → 取消……始终在弹层内两个按钮间
    await page.keyboard.press('Tab')
    await expect(confirm).toBeFocused()
    await page.keyboard.press('Tab')
    await expect(cancel).toBeFocused()
    await page.keyboard.press('Shift+Tab')
    await expect(confirm).toBeFocused()
    await page.keyboard.press('Shift+Tab')
    await expect(cancel).toBeFocused()
    // 连续 Tab 也不会逃到底层菜单按钮
    for (let i = 0; i < 5; i += 1) {
      await page.keyboard.press('Tab')
    }
    const focusedInModal = await page.evaluate(
      () => !!document.activeElement?.closest('.overlay-panel'),
    )
    expect(focusedInModal).toBe(true)
  })

  test('删除在途：取消按钮禁用且确认按钮显示忙碌态', async ({ page }) => {
    const calls = await stubApi(page, { slowDeleteMs: 1500 })
    await openMenu(page)

    await page.getByRole('button', { name: '删除目录' }).click()
    await page.getByRole('button', { name: '删除', exact: true }).click()

    // 请求在途：忙碌文案可见、按钮禁用，取消不可点
    await expect(page.getByRole('button', { name: '删除中…' })).toBeVisible()
    const cancel = page.getByRole('button', { name: '取消', exact: true })
    await expect(cancel).toBeDisabled()
    // 弹层保持打开直至删除完成（取消在途无响应、失败错误有处可见）
    await expect(page.getByText('删除工作区？')).toBeVisible()
    expect(calls.deleteCount).toBe(1)

    await expect(page.getByText('删除工作区？')).toHaveCount(0, { timeout: 5000 })
    await expect(page.getByRole('menu').getByText(WS_NAME)).toHaveCount(0)
  })
})
