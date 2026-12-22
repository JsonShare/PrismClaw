import { expect, test } from '@playwright/test'
import { CASE_ID, stubCaseApi } from './case-stub'

// 案件工作区（v9.3 四区）：删除四分支、案件 AI 助手弹层（D1 时序）、
// 归档确认、归档只读、跨案回填校验。

test.describe('案件工作区', () => {
  test('删除：逐字输入案件名才可确认，全成功后回看板', async ({ page }) => {
    const state = await stubCaseApi(page)
    await page.goto(`/?domain=legal&page=case&caseId=${CASE_ID}&area=overview`)

    await page.getByRole('button', { name: '删除案件' }).click()
    const dialog = page.getByRole('dialog', { name: '删除案件' })
    await expect(dialog).toBeVisible()
    // 会话数现查（stub 返回 2 条）
    await expect(dialog.getByText('2 个会话（运行中的任务会被阻止删除）')).toBeVisible()

    const confirm = dialog.getByRole('button', { name: '确认删除' })
    await expect(confirm).toBeDisabled()
    await dialog.getByPlaceholder('逐字输入案件名').fill('错误名称')
    await expect(dialog.getByText('与案件名不一致')).toBeVisible()
    await expect(confirm).toBeDisabled()

    await dialog.getByPlaceholder('逐字输入案件名').fill('测试案件服务合同纠纷')
    await expect(confirm).toBeEnabled()
    await confirm.click()

    // 提示在切回看板前先出现（工作区卸载会带走 toast，故先断言提示）
    await expect(page.getByText('案件已删除，核心侧栏将在下次刷新时更新')).toBeVisible()
    await expect(dialog).toHaveCount(0)
    expect(state.calls.delete).toBe(1)
    await expect(page.getByRole('heading', { name: '案件看板' })).toBeVisible()
  })

  test('删除 ok:false 分支：弹层不关、错误可见、可重试', async ({ page }) => {
    const state = await stubCaseApi(page, { deleteMode: 'okFalse' })
    await page.goto(`/?domain=legal&page=case&caseId=${CASE_ID}&area=overview`)

    await page.getByRole('button', { name: '删除案件' }).click()
    const dialog = page.getByRole('dialog', { name: '删除案件' })
    await dialog.getByPlaceholder('逐字输入案件名').fill('测试案件服务合同纠纷')
    await dialog.getByRole('button', { name: '确认删除' }).click()

    await expect(dialog.getByText('删除未完成，请重试')).toBeVisible()
    await expect(dialog).toBeVisible()
    expect(state.calls.delete).toBe(1)
    await expect(page.getByRole('heading', { name: '测试案件服务合同纠纷' })).toBeVisible()
  })

  test('删除 409 分支：在途任务阻止删除，弹层不关', async ({ page }) => {
    const state = await stubCaseApi(page, { deleteMode: 'running' })
    await page.goto(`/?domain=legal&page=case&caseId=${CASE_ID}&area=overview`)

    await page.getByRole('button', { name: '删除案件' }).click()
    const dialog = page.getByRole('dialog', { name: '删除案件' })
    await dialog.getByPlaceholder('逐字输入案件名').fill('测试案件服务合同纠纷')
    await dialog.getByRole('button', { name: '确认删除' }).click()

    await expect(dialog.getByText('请先停止进行中的任务')).toBeVisible()
    await expect(dialog).toBeVisible()
    expect(state.calls.delete).toBe(1)
  })

  test('删除部分失败分支：提示部分会话清理失败并回到看板', async ({ page }) => {
    const state = await stubCaseApi(page, { deleteMode: 'partial' })
    await page.goto(`/?domain=legal&page=case&caseId=${CASE_ID}&area=overview`)

    await page.getByRole('button', { name: '删除案件' }).click()
    const dialog = page.getByRole('dialog', { name: '删除案件' })
    await dialog.getByPlaceholder('逐字输入案件名').fill('测试案件服务合同纠纷')
    await dialog.getByRole('button', { name: '确认删除' }).click()

    await expect(page.getByText('工作区已删除，但部分会话清理失败')).toBeVisible()
    await expect(dialog).toHaveCount(0)
    expect(state.calls.delete).toBe(1)
    await expect(page.getByRole('heading', { name: '案件看板' })).toBeVisible()
  })

  test('案件 AI 助手弹层：先分配 runRecordId 再 submitHandoff', async ({ page }) => {
    const state = await stubCaseApi(page)
    await page.goto(`/?domain=legal&page=case&caseId=${CASE_ID}&area=materials`)

    // 案件头「案件 AI 助手」→ 资料整理 chip → 弹层（预填草稿）
    await page.getByRole('button', { name: '案件 AI 助手' }).click()
    const dialog = page.getByRole('dialog', { name: '案件 AI 助手' })
    await dialog.getByRole('button', { name: '资料整理' }).click()
    await expect(dialog).toBeVisible()
    await expect(dialog.getByLabel('任务内容')).toHaveValue(/已上传的资料/)

    await dialog.getByLabel('任务内容').fill('分析我方证据缺口')
    const handoffRequest = page.waitForRequest(
      (req) => req.method() === 'POST' && req.url().includes('/handoff') && !req.url().includes('/complete'),
    )
    await dialog.getByRole('button', { name: '发送' }).click()
    const request = await handoffRequest
    expect((request.postDataJSON() as { task: string }).task).toBe('ai_organize')
    expect(state.calls.handoff).toBe(1)
    await expect(dialog).toHaveCount(0)

    // D1 时序：legal handoff（分配 R + pending）必须先于核心建会话
    await expect.poll(() => state.order.includes('core-session-create')).toBe(true)
    expect(state.order.indexOf('legal-handoff')).toBeLessThan(state.order.indexOf('core-session-create'))
  })

  test('任务失败终态：建会话失败 → complete 记 failed 并给出提示', async ({ page }) => {
    const state = await stubCaseApi(page, { sessionCreateFail: true })
    await page.goto(`/?domain=legal&page=case&caseId=${CASE_ID}&area=materials`)

    await page.getByRole('button', { name: '案件 AI 助手' }).click()
    const dialog = page.getByRole('dialog', { name: '案件 AI 助手' })
    await dialog.getByRole('button', { name: '资料整理' }).click()
    await dialog.getByLabel('任务内容').fill('分析我方证据缺口')
    await dialog.getByRole('button', { name: '发送' }).click()

    // 核心建会话失败 → legal 终态补全 status=failed（D1：pending 必补终态）
    const completeRequest = page.waitForRequest(
      (req) =>
        req.method() === 'POST' && /\/handoff\/R\d+\/complete$/.test(new URL(req.url()).pathname),
    )
    const body = (await completeRequest).postDataJSON() as { status: string; reason: string }
    expect(body.status).toBe('failed')
    expect(body.reason).toBe('session-create-failed')
    await expect(page.getByText('任务失败（session-create-failed）')).toBeVisible()
    expect(state.calls.complete).toBe(1)
    expect(state.calls.handoff).toBe(1)
  })

  test('归档：确认弹层 → 归档成功并进入只读态', async ({ page }) => {
    const state = await stubCaseApi(page)
    await page.goto(`/?domain=legal&page=case&caseId=${CASE_ID}&area=overview`)

    await page.getByRole('button', { name: '归档' }).click()
    const dialog = page.getByRole('dialog', { name: '归档确认' })
    await expect(dialog).toBeVisible()
    await dialog.getByRole('button', { name: '确认归档' }).click()

    await expect(page.getByText('已归档（只读，可恢复）')).toBeVisible()
    await expect(dialog).toHaveCount(0)
    expect(state.calls.archive).toBe(1)
    await expect(page.getByText('案件已归档：只读展示，业务写入已禁用')).toBeVisible()
    await expect(page.getByRole('button', { name: '恢复办理' })).toBeVisible()
  })

  test('AI 建议入口已移除：材料页顶部直接是案件材料，运行记录无拉取按钮', async ({ page }) => {
    await stubCaseApi(page)
    await page.goto(`/?domain=legal&page=case&caseId=${CASE_ID}&area=materials`)

    await expect(page.getByText('案件材料')).toBeVisible()
    await expect(page.getByText('暂无待确认的 AI 建议')).toHaveCount(0)
    await expect(page.getByRole('button', { name: '拉取新建议' })).toHaveCount(0)
    await expect(page.getByRole('button', { name: '逐条确认' })).toHaveCount(0)

    await page.getByRole('button', { name: '成果' }).click()
    const outer = page.locator('details').filter({ hasText: '运行记录' }).first()
    await outer.locator(':scope > summary').click()
    await expect(page.getByRole('button', { name: '拉取建议' })).toHaveCount(0)
  })

  test('归档态：编辑案件信息 / 新建争点 / 选入证据 写入口不可用', async ({ page }) => {
    await stubCaseApi(page, { status: 'archived' })
    await page.goto(`/?domain=legal&page=case&caseId=${CASE_ID}&area=overview`)

    await expect(page.getByText('案件已归档：只读展示，业务写入已禁用')).toBeVisible()

    // 编辑案件信息：禁用（概述三块之首）
    await expect(page.getByRole('button', { name: '编辑', exact: true })).toBeDisabled()

    // 案件 AI 助手唯一入口同口径禁用（归档态 handoff 被后端 _assert_writable 拒为 409）
    await expect(page.getByRole('button', { name: '案件 AI 助手' })).toBeDisabled()

    // 新建争点：禁用；争点编辑入口不出现（材料区）
    await page.getByRole('button', { name: '材料' }).click()
    await expect(page.getByRole('button', { name: '新建争点' })).toBeDisabled()
    await expect(page.getByRole('button', { name: '编辑', exact: true })).toHaveCount(0)

    // 选入证据目录：入口不出现
    await page.locator('[data-file-row="M002"]').click()
    await expect(page.getByRole('dialog', { name: /M002/ })).toBeVisible()
    await expect(page.getByRole('button', { name: '选入证据目录' })).toHaveCount(0)
  })

  test('complete 跨案校验：异案 detail 不回填当前案件', async ({ page }) => {
    const state = await stubCaseApi(page, { completeOtherCase: true, sessionCreateFail: true })
    await page.goto(`/?domain=legal&page=case&caseId=${CASE_ID}&area=materials`)

    await page.getByRole('button', { name: '案件 AI 助手' }).click()
    const dialog = page.getByRole('dialog', { name: '案件 AI 助手' })
    await dialog.getByRole('button', { name: '资料整理' }).click()
    await dialog.getByLabel('任务内容').fill('分析我方证据缺口')
    await dialog.getByRole('button', { name: '发送' }).click()

    // complete 已回包（失败终态提示出现即证明回填已走完），但内容是异案 detail
    await expect(page.getByText('任务失败（session-create-failed）')).toBeVisible()
    await expect.poll(() => state.calls.complete).toBe(1)

    // 异案 detail 被丢弃：当前案件视图不被污染
    await expect(page.getByRole('heading', { name: '异案数据' })).toHaveCount(0)
    await expect(page.getByText('异案案由')).toHaveCount(0)
    await expect(page.getByRole('heading', { name: '测试案件服务合同纠纷' })).toBeVisible()
  })
})
