import { expect, test } from '@playwright/test'
import { CASE_ID, stubCaseApi } from './case-stub'

// v9.3 四区重构新增面：四区路由 / 概述三块与 15 字段 / 手动待办 /
// 时间线完成-撤销 / 材料文件管理器（树、重命名、移动、导入）/
// v3.10 案件 AI 助手按钮 + 快捷任务弹层（8 chips + 可编辑输入）。

function legalPatch(page: import('@playwright/test').Page) {
  return page.waitForRequest(
    (req) => req.method() === 'PATCH' && new URL(req.url()).pathname.startsWith('/api/legal/case/'),
  )
}

test.describe('v9.3 四区与概述', () => {
  test('四个 tab 为 概述/材料/时间线/成果；概述三块 + 15 字段', async ({ page }) => {
    await stubCaseApi(page)
    await page.goto(`/?domain=legal&page=case&caseId=${CASE_ID}&area=overview`)

    await expect(page.locator('[aria-label="案件区域"] button')).toHaveText([
      '概述',
      '材料',
      '时间线',
      '成果',
    ])

    for (const title of ['案件基本信息', '案件待办', '办案时间轴']) {
      await expect(page.getByText(title, { exact: true })).toBeVisible()
    }
    for (const label of [
      '审判案号',
      '执行案号',
      '案件类型',
      '受理法院/承办机关',
      '当前程序阶段',
      '案件状态',
      '案由',
      '委托人',
      '对方当事人',
      '立案日期',
      '预计结案日期',
      '备注',
      '我方代理立场',
      '诉讼金额',
      '承办法官',
    ]) {
      await expect(page.getByText(label, { exact: true })).toBeVisible()
    }

    // 旧 5 区时代的概述区块不再出现
    await expect(page.getByText('案件会话')).toHaveCount(0)
    await expect(page.getByText('标为待补材料')).toHaveCount(0)
    // 案件状态默认空：未归档不显示「办理中」标签（信封仍为 active，不影响归档/写锁）
    const statusValue = page
      .locator('dl > div')
      .filter({ has: page.locator('dt').filter({ hasText: '案件状态' }) })
      .locator('dd')
    await expect(statusValue).toHaveText('—')

    // 最近 5 条（fixture timeline 2 条）
    await expect(page.locator('time')).toHaveCount(2)
    await expect(page.getByRole('button', { name: /全部 2 条/ })).toBeVisible()
  })

  test('手动待办：增（日期归一）/ 勾选 / 删，PATCH todos 整体替换', async ({ page }) => {
    await stubCaseApi(page)
    await page.goto(`/?domain=legal&page=case&caseId=${CASE_ID}&area=overview`)

    await page.getByLabel('待办内容').fill('E2E 手动待办')
    await page.getByLabel('待办截止日期').fill('12-31')
    const addRequest = legalPatch(page)
    await page.getByRole('button', { name: '添加', exact: true }).click()
    const addBody = (await addRequest).postDataJSON() as { patch: { todos: Array<Record<string, any>> } }
    expect(addBody.patch.todos).toHaveLength(1)
    expect(addBody.patch.todos[0]).toMatchObject({ id: 'T1', text: 'E2E 手动待办', done: false })
    expect(addBody.patch.todos[0].due).toMatch(/^\d{4}-12-31$/)

    const row = page.locator('li').filter({ hasText: 'E2E 手动待办' })
    await expect(row).toContainText('12-31')

    // 勾选完成（行进入已完成分组）
    await page.getByRole('button', { name: '完成待办 E2E 手动待办' }).click()
    await expect(page.getByRole('button', { name: '恢复待办 E2E 手动待办' })).toBeVisible()

    // 删除
    await page.getByRole('button', { name: '删除待办 E2E 手动待办' }).click()
    await expect(page.getByText('E2E 手动待办')).toHaveCount(0)
  })

  test('非法日期拦截：不发 PATCH', async ({ page }) => {
    const state = await stubCaseApi(page)
    await page.goto(`/?domain=legal&page=case&caseId=${CASE_ID}&area=overview`)

    await page.getByLabel('待办内容').fill('坏日期')
    await page.getByLabel('待办截止日期').fill('下周三')
    await page.getByRole('button', { name: '添加', exact: true }).click()
    await expect(page.getByText('日期格式应为 YYYY-MM-DD 或 MM-DD')).toBeVisible()
    expect(state.calls.patch ?? 0).toBe(0)
    await expect(page.getByText('坏日期')).toHaveCount(0)
  })
})

test.describe('v9.3 时间线与案件 AI 助手', () => {
  test('期限完成 ↔ 撤销；案件 AI 助手 → 时间轴梳理 chip → 弹层', async ({ page }) => {
    await stubCaseApi(page)
    await page.goto(`/?domain=legal&page=case&caseId=${CASE_ID}&area=timeline`)

    // 期限 D1：完成 → 撤销
    await page.getByRole('button', { name: '完成', exact: true }).click()
    const undo = page.getByRole('button', { name: '已完成', exact: true })
    await expect(undo).toBeVisible()
    await undo.click()
    await expect(page.getByRole('button', { name: '完成', exact: true })).toBeVisible()

    // 案件头「案件 AI 助手」→ 时间轴梳理 chip → 弹层预填草稿
    await page.getByRole('button', { name: '案件 AI 助手' }).click()
    const dialog = page.getByRole('dialog', { name: '案件 AI 助手' })
    await dialog.getByRole('button', { name: '时间轴梳理' }).click()
    await expect(dialog).toBeVisible()
    await expect(dialog.getByLabel('任务内容')).toHaveValue(/补全本案时间线/)
    await dialog.getByRole('button', { name: '关闭' }).click()
    await expect(dialog).toHaveCount(0)
    await expect(page.locator('[aria-label="案件区域"] button')).toHaveCount(4)
  })
})

test.describe('v9.3 成果页', () => {
  test('成果页无模板弹层；案件 AI 助手 → 生成证据目录 chip → 弹层', async ({ page }) => {
    await stubCaseApi(page)
    await page.goto(`/?domain=legal&page=case&caseId=${CASE_ID}&area=results`)

    // 运行记录折叠在下方（fixture 1 条）
    await expect(page.getByText('运行记录（1）')).toBeVisible()
    // 成果页不再有「生成新文书」按钮/模板弹层
    await expect(page.getByRole('button', { name: '生成新文书' })).toHaveCount(0)

    await page.getByRole('button', { name: '案件 AI 助手' }).click()
    const dialog = page.getByRole('dialog', { name: '案件 AI 助手' })
    await dialog.getByRole('button', { name: '生成证据目录' }).click()
    await expect(dialog).toBeVisible()
    await expect(dialog.getByLabel('任务内容')).toHaveValue(/证据目录/)
  })
})

test.describe('v9.3 材料文件管理器', () => {
  test('树导航 + 文件重命名 + 移动到根（真实文件管理端点）', async ({ page }) => {
    const state = await stubCaseApi(page)
    await page.goto(`/?domain=legal&page=case&caseId=${CASE_ID}&area=materials`)

    // 统一树：根节点 + stub 目录「合同」+ 两个文件行（服务合同在合同下、往来邮件在根）
    const tree = page.getByRole('tree')
    await expect(tree.getByText('全部材料', { exact: true })).toBeVisible()
    await expect(tree.getByText('合同', { exact: true })).toBeVisible()
    await expect(page.locator('[data-file-row]')).toHaveCount(2)
    await expect(page.getByRole('tree')).toContainText('服务合同.pdf')
    await expect(page.getByRole('tree')).toContainText('往来邮件.pdf')

    // 文件重命名（内联 input + Enter）
    await page.getByRole('button', { name: /^重命名 合同/ }).click()
    const input = page.locator('[data-file-row] input[aria-label="文件新名称"]')
    await input.fill('服务合同_签署版.pdf')
    const renameRequest = page.waitForRequest(
      (req) => req.method() === 'POST' && req.url().includes('/M001/rename'),
    )
    await input.press('Enter')
    await renameRequest
    expect(state.calls.renameFile).toBe(1)
    await expect(page.getByRole('tree')).toContainText('服务合同_签署版.pdf')

    // 移动到根（弹层等价路径）
    await page.getByRole('button', { name: /^移动 合同/ }).click()
    const moveDialog = page.getByRole('dialog', { name: '移动文件' })
    await moveDialog.getByLabel('目标目录').selectOption('')
    const moveRequest = page.waitForRequest(
      (req) => req.method() === 'POST' && req.url().includes('/M001/move'),
    )
    await moveDialog.getByRole('button', { name: '确认移动' }).click()
    await moveRequest
    expect(state.calls.moveFile).toBe(1)
    // 移动后文件仍可见（统一树常驻全部文件）
    await expect(page.locator('[data-file-row]')).toHaveCount(2)
    await expect(page.getByRole('tree')).toContainText('服务合同_签署版.pdf')
  })

  test('新建文件夹：同级重名 409 拦截，创建后进入空目录', async ({ page }) => {
    const state = await stubCaseApi(page)
    await page.goto(`/?domain=legal&page=case&caseId=${CASE_ID}&area=materials`)

    await page.getByRole('button', { name: '新建文件夹' }).click()
    const dialog = page.getByRole('dialog', { name: '新建文件夹' })
    // 位置跟随当前选中（根）
    await expect(dialog).toContainText('位置：全部材料')
    await dialog.getByLabel('文件夹名称').fill('合同')
    await dialog.getByRole('button', { name: '创建' }).click()
    // stub 同名 → 409
    await expect(page.getByText('目录已存在：合同')).toBeVisible()
    expect(state.calls.createDir).toBe(1)
    await expect(dialog).toBeVisible()

    await dialog.getByLabel('文件夹名称').fill('庭审材料')
    await dialog.getByRole('button', { name: '创建' }).click()
    await expect(dialog).toHaveCount(0)
    await expect(page.getByRole('tree').getByText('庭审材料', { exact: true })).toBeVisible()
  })

  test('增量导入：选择文件 → upload + reconcile → 计数更新', async ({ page }) => {
    const state = await stubCaseApi(page)
    await page.goto(`/?domain=legal&page=case&caseId=${CASE_ID}&area=materials`)
    await expect(page.locator('[data-file-row]')).toHaveCount(2)

    await page.getByRole('button', { name: '导入文件' }).click()
    const dialog = page.getByRole('dialog', { name: '导入文件' })
    await dialog.locator('input[type="file"]').setInputFiles({
      name: '新证据.pdf',
      mimeType: 'application/pdf',
      buffer: Buffer.from('demo'),
    })
    await dialog.getByRole('button', { name: '开始导入' }).click()

    await expect(page.getByText('已导入 1 份新材料')).toBeVisible()
    expect(state.calls.upload).toBe(1)
    expect(state.calls.reconcile).toBe(1)
    await expect(page.locator('[data-file-row]')).toHaveCount(3)
    await expect(page.getByRole('tree')).toContainText('新证据.pdf')
  })
})

test.describe('v3.10 案件 AI 助手', () => {
  test('快捷任务列出 8 项 chips；旧 consult 参数不再生效', async ({ page }) => {
    await stubCaseApi(page)
    await page.goto(
      `/?domain=legal&page=case&caseId=${CASE_ID}&area=materials&consultFrom=materials&consultTpl=evlist`,
    )
    // 旧咨询深链参数已移除：直接落在工作区（4 个 tab），不出现咨询页
    await expect(page.locator('[aria-label="案件区域"] button')).toHaveCount(4)

    await page.getByRole('button', { name: '案件 AI 助手' }).click()
    const dialog = page.getByRole('dialog', { name: '案件 AI 助手' })
    await expect(dialog).toBeVisible()
    await expect(dialog.locator('button[aria-pressed]')).toHaveText([
      '资料整理',
      '争点梳理',
      '时间轴梳理',
      '待办与状态梳理',
      '生成证据目录',
      '生成质证意见',
      '生成工作汇报',
      '案件咨询',
    ])
  })
})

test.describe('§5.6 案件类别与专家动态绑定', () => {
  test('新建空案件选类别 → 原子写入并显示', async ({ page }) => {
    await stubCaseApi(page)
    await page.goto('/?domain=legal&page=case')
    await page.getByRole('button', { name: '新建空案件' }).click()
    const dialog = page.getByRole('dialog', { name: '新建空案件' })
    await dialog.getByLabel('案件名').fill('类别断言案件')
    await dialog.getByLabel('案件类型').selectOption('劳动争议')
    await dialog.getByRole('button', { name: '创建案件' }).click()
    await expect(dialog).toContainText('导入完成')
    await dialog.getByRole('button', { name: '进入案件' }).click()
    // 信息网格显示类别（桩：create body.caseType → data.caseType）
    await expect(page.getByText('劳动争议', { exact: true })).toBeVisible()
  })

  test('编辑案件信息：案件类型为类别 select，保存落 patch', async ({ page }) => {
    const state = await stubCaseApi(page)
    await page.goto(`/?domain=legal&page=case&caseId=${CASE_ID}&area=overview`)
    await page.getByRole('button', { name: '编辑', exact: true }).click()
    const dialog = page.getByRole('dialog', { name: '编辑案件信息' })
    const selector = dialog.getByLabel('案件类型')
    await expect(selector).toBeVisible()
    await selector.selectOption('股权纠纷')
    const patchRequest = legalPatch(page)
    await dialog.getByRole('button', { name: '保存' }).click()
    const body = (await patchRequest).postDataJSON() as { patch: Record<string, unknown> }
    expect(body.patch.caseType).toBe('股权纠纷')
    await expect(dialog).toHaveCount(0)
    await expect(page.getByText('股权纠纷', { exact: true })).toBeVisible()
    expect(state.lastPatch?.caseType).toBe('股权纠纷')
  })

  test('类别→专家绑定随交接落到建会话（家事 → family-team）', async ({ page }) => {
    const state = await stubCaseApi(page) // fixture caseType=家事 → family-team
    await page.goto(`/?domain=legal&page=case&caseId=${CASE_ID}&area=results`)
    await page.getByRole('button', { name: '案件 AI 助手' }).click()
    const dialog = page.getByRole('dialog', { name: '案件 AI 助手' })
    await dialog.getByRole('button', { name: '生成证据目录' }).click()
    await expect(dialog).toBeVisible()

    await dialog.getByLabel('任务内容').fill('绑定断言任务')
    await dialog.getByRole('button', { name: '发送' }).click()

    // 建会话请求必须带 expert_id（桩回显 → validateHandoffExpert 放行 → committed）
    await expect.poll(() => state.lastSessionBody?.expert_id).toBe('family-team')
    expect(state.calls.handoff).toBe(1)
    // D1 成功终态闭环：核心 settle committed 后必须 POST complete（只补一次）
    await expect.poll(() => state.calls.complete).toBe(1)
  })

  test('待办与状态梳理、案件咨询：快捷任务 chip → 弹层草稿', async ({ page }) => {
    await stubCaseApi(page)
    await page.goto(`/?domain=legal&page=case&caseId=${CASE_ID}&area=overview`)

    // 待办与状态梳理（§5.5 新任务）
    await page.getByRole('button', { name: '案件 AI 助手' }).click()
    const todosDialog = page.getByRole('dialog', { name: '案件 AI 助手' })
    await todosDialog.getByRole('button', { name: '待办与状态梳理' }).click()
    await expect(todosDialog.getByLabel('任务内容')).toHaveValue(/期限、待办与办理状态/)
    await todosDialog.getByRole('button', { name: '关闭' }).click()

    // 案件咨询（全案问答）
    await page.getByRole('button', { name: '案件 AI 助手' }).click()
    const askDialog = page.getByRole('dialog', { name: '案件 AI 助手' })
    await askDialog.getByRole('button', { name: '案件咨询' }).click()
    await expect(askDialog.getByLabel('任务内容')).toHaveValue(/回答我的问题/)
  })
})
