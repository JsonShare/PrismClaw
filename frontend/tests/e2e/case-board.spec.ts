import { expect, test } from '@playwright/test'
import { CASE_ID, stubCaseApi } from './case-stub'

// 案件看板（列表层）：深链往返恢复、案件名非法字符拦截、导入中断→续传。

test.describe('案件看板', () => {
  test('深链往返恢复：卸载只清 domain/page，回案件看板恢复原案件原区域', async ({ page }) => {
    await stubCaseApi(page)
    await page.goto(`/?domain=legal&page=case&caseId=${CASE_ID}&area=results`)

    // 深链直达工作区：案件名 + 成果区激活（v9.3 四区；旧 area=issues/documents/records 回落 overview）
    await expect(page.getByRole('heading', { name: '测试案件服务合同纠纷' })).toBeVisible()
    await expect(page.getByRole('button', { name: '成果' })).toHaveAttribute('aria-current', 'page')

    // 切到会话侧（点「新建对话」）→ 域卸载：URL 只清 domain/page，caseId/area 保留
    await page.getByRole('button', { name: '新建对话' }).click()
    const unloaded = new URL(page.url())
    expect(unloaded.searchParams.get('domain')).toBeNull()
    expect(unloaded.searchParams.get('page')).toBeNull()
    expect(unloaded.searchParams.get('caseId')).toBe(CASE_ID)
    expect(unloaded.searchParams.get('area')).toBe('results')

    // 回侧栏「案件看板」→ 原案件原区域原样恢复
    await page.getByRole('button', { name: '案件看板' }).click()
    await expect(page.getByRole('heading', { name: '测试案件服务合同纠纷' })).toBeVisible()
    await expect(page.getByRole('button', { name: '成果' })).toHaveAttribute('aria-current', 'page')
    const restored = new URL(page.url())
    expect(restored.searchParams.get('caseId')).toBe(CASE_ID)
    expect(restored.searchParams.get('area')).toBe('results')
  })

  test('清 URL 刷新：sessionStorage 快照兜底恢复原案件原区域', async ({ page }) => {
    await stubCaseApi(page)
    await page.goto(`/?domain=legal&page=case&caseId=${CASE_ID}&area=timeline`)
    await expect(page.getByRole('button', { name: '时间线' })).toHaveAttribute(
      'aria-current',
      'page',
    )

    // 地址栏坐标被清掉（刷新/手改 URL）：URL 无 caseId/area → 走 sessionStorage 兜底
    await page.goto('/?domain=legal&page=case')
    await expect(page.getByRole('heading', { name: '测试案件服务合同纠纷' })).toBeVisible()
    await expect(page.getByRole('button', { name: '时间线' })).toHaveAttribute(
      'aria-current',
      'page',
    )
    // 恢复后坐标写回 URL
    const restored = new URL(page.url())
    expect(restored.searchParams.get('caseId')).toBe(CASE_ID)
    expect(restored.searchParams.get('area')).toBe('timeline')
  })

  test('旧 area 深链（issues/records）无兼容层：回落概述', async ({ page }) => {
    await stubCaseApi(page)
    await page.goto(`/?domain=legal&page=case&caseId=${CASE_ID}&area=issues`)
    await expect(page.getByRole('button', { name: '概述' })).toHaveAttribute('aria-current', 'page')
  })

  test('案件名非法字符拦截：·（）等字符报错且禁用提交', async ({ page }) => {
    await stubCaseApi(page)
    await page.goto('/?domain=legal&page=case')

    await page.getByRole('button', { name: '导入案件' }).click()
    await page.getByPlaceholder('例如：合成演示案件服务合同纠纷').fill('合成·案件（一）')

    await expect(page.getByText('含非法字符（只允许中文/字母/数字/空格/_/-）')).toBeVisible()
    await expect(page.getByRole('button', { name: '开始导入' })).toBeDisabled()
  })

  test('导入中断→续传：第③步失败给出放弃/续传，续传后进入案件', async ({ page }) => {
    const state = await stubCaseApi(page, { createCaseFailFirst: true })
    await page.goto('/?domain=legal&page=case')

    await page.getByRole('button', { name: '导入案件' }).click()
    await page.getByPlaceholder('例如：合成演示案件服务合同纠纷').fill('导入测试案件')
    await page.locator('input[type="file"]').first().setInputFiles({
      name: '服务合同.pdf',
      mimeType: 'application/pdf',
      buffer: Buffer.from('demo'),
    })
    await page.getByRole('button', { name: '开始导入' }).click()

    // 三步流水线：① 建工作区 → ② 上传 → ③ 写元数据失败 → 中断态
    await expect(page.getByText('第3步失败')).toBeVisible()
    await expect(page.getByText('磁盘满，元数据未写入')).toBeVisible()
    await expect(page.getByText('登记未完成，数据无损坏')).toBeVisible()
    expect(state.calls.createWorkspace).toBe(1)
    expect(state.calls.upload).toBe(1)
    expect(state.calls.createCase).toBe(1)

    // 续传：只重试第③步
    await page.getByRole('button', { name: /续传 · 从第3步重试/ }).click()
    await expect(page.getByText('导入完成')).toBeVisible()
    expect(state.calls.createCase).toBe(2)
    expect(state.calls.createWorkspace).toBe(1)
    expect(state.calls.upload).toBe(1)

    await page.getByRole('button', { name: '进入案件' }).click()
    await expect(page.getByRole('heading', { name: '导入测试案件' })).toBeVisible()
  })

  test('中断弹层不可逃避：遮罩点击不关闭，只留放弃 / 续传二选一', async ({ page }) => {
    const state = await stubCaseApi(page, { createCaseFailFirst: true })
    await page.goto('/?domain=legal&page=case')

    await page.getByRole('button', { name: '导入案件' }).click()
    await page.getByPlaceholder('例如：合成演示案件服务合同纠纷').fill('中断案件')
    await page.locator('input[type="file"]').first().setInputFiles({
      name: '服务合同.pdf',
      mimeType: 'application/pdf',
      buffer: Buffer.from('demo'),
    })
    await page.getByRole('button', { name: '开始导入' }).click()

    // 第③步失败 → 中断态
    const dialog = page.getByRole('dialog', { name: '导入案件' })
    await expect(dialog.getByText('第3步失败')).toBeVisible()
    await expect(dialog.getByRole('button', { name: /放弃/ })).toBeVisible()
    await expect(dialog.getByRole('button', { name: /续传/ })).toBeVisible()
    // 无关闭按钮、无取消
    await expect(dialog.getByRole('button', { name: '关闭' })).toHaveCount(0)
    await expect(dialog.getByRole('button', { name: '取消' })).toHaveCount(0)

    // 点遮罩（对话框外背景）不关闭弹层（设计 §5.1 中断弹层不可逃避）
    await page.mouse.click(6, 6)
    await expect(dialog).toBeVisible()
    await expect(dialog.getByRole('button', { name: /放弃/ })).toBeVisible()
    await expect(dialog.getByRole('button', { name: /续传/ })).toBeVisible()
    expect(state.calls.createCase).toBe(1)
  })
})
