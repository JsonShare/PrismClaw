import { expect, test, type Page, type Request } from '@playwright/test'
import { CASE_ID, stubCaseApi } from './case-stub'

// 案件创建面：选入证据目录 / 建争点 / 关联与移除 issueLinks /
// 标 duplicate / 案件信息编辑 / 期限与工作记录新增（v9.3 单页化：无子 tab）。
// 全部断言 PATCH 请求体（数组整体替换语义）与界面回显。

/** legal PATCH 请求（排除核心 /api/workspaces PATCH）。 */
function legalPatch(page: Page): Promise<Request> {
  return page.waitForRequest(
    (req) => req.method() === 'PATCH' && new URL(req.url()).pathname.startsWith('/api/legal/case/'),
  )
}

test.describe('案件创建面', () => {
  test('选入证据目录：E 编号定宽递增，关联后矩阵聚合出现', async ({ page }) => {
    const state = await stubCaseApi(page)
    await page.goto(`/?domain=legal&page=case&caseId=${CASE_ID}&area=materials`)

    // 打开 M002 详情弹层 → 选入证据目录
    await page.locator('[data-file-row="M002"]').click()
    const dialog = page.getByRole('dialog', { name: /M002/ })
    await expect(dialog).toBeVisible()
    await dialog.getByRole('button', { name: '选入证据目录' }).click()

    await dialog.getByLabel('要点标题').fill('邮件催告记录')
    await dialog.getByLabel('来源页码（可空）').fill('5')
    await dialog.getByLabel('证明目的').fill('证明催告到达')
    const patchRequest = legalPatch(page)
    await dialog.getByRole('button', { name: '创建' }).click()
    const body = (await patchRequest).postDataJSON() as { patch: { evidencePoints: Array<Record<string, any>> } }
    // E 编号 = 现有 max+1、定宽三位；数组全量 = 现有 + 新
    expect(body.patch.evidencePoints).toHaveLength(2)
    expect(body.patch.evidencePoints[1]).toMatchObject({
      id: 'E002',
      materialId: 'M002',
      kind: 'FACT',
      title: '邮件催告记录',
      sourcePage: 5,
      verifyStatus: '待核',
    })
    expect(state.lastPatch?.evidencePoints?.[0]?.id).toBe('E001')

    // 证据要点清单（单页常驻）出现 E002 → 关联到争点 I1（proves）
    await page.keyboard.press('Escape')
    const evRow = page.locator('[data-evidence-list] tr').filter({ hasText: 'E002' })
    await expect(evRow).toBeVisible()

    const linkRequest = legalPatch(page)
    await evRow.getByRole('button', { name: '关联到争点' }).click()
    const linkDialog = page.getByRole('dialog', { name: '关联争点' })
    await linkDialog.getByLabel('选择争点').selectOption('I1')
    await linkDialog.getByRole('button', { name: '关联' }).click()
    const linkBody = (await linkRequest).postDataJSON() as { patch: { issueLinks: Array<Record<string, any>> } }
    expect(linkBody.patch.issueLinks).toEqual(
      expect.arrayContaining([{ issueId: 'I1', evidenceId: 'E002', relation: 'proves' }]),
    )

    // 矩阵按 issueLinks 聚合（单页常驻）：I1 行出现 E002
    const matrixRow = page.locator('[data-matrix] tr').filter({ hasText: '对方是否构成逾期交付' })
    await expect(matrixRow).toContainText('E002')
  })

  test('建争点 → 列表出现；关联 issueLinks 后矩阵聚合，格内可移除', async ({ page }) => {
    const state = await stubCaseApi(page)
    await page.goto(`/?domain=legal&page=case&caseId=${CASE_ID}&area=materials`)

    // 新建争点：I 编号 max+1，issues 全量替换（争点区已并入材料页）
    await page.getByRole('button', { name: '新建争点' }).click()
    const dialog = page.getByRole('dialog', { name: '新建争点' })
    await dialog.getByLabel('争点标题').fill('违约金是否过高')
    await dialog.getByLabel('我方观点').fill('约定合理')
    await dialog.getByLabel('对方观点').fill('明显偏高')
    const issueRequest = legalPatch(page)
    await dialog.getByRole('button', { name: '创建' }).click()
    const issueBody = (await issueRequest).postDataJSON() as { patch: { issues: Array<Record<string, any>> } }
    expect(issueBody.patch.issues).toHaveLength(2)
    expect(issueBody.patch.issues[1]).toMatchObject({
      id: 'I2',
      title: '违约金是否过高',
      status: '待梳理',
    })
    await expect(page.getByText('违约金是否过高', { exact: true })).toBeVisible()

    // 证据要点行关联 E001 → I2（refutes）
    const linkRequest = legalPatch(page)
    const evRow = page.locator('[data-evidence-list] tr').filter({ hasText: 'E001' })
    await evRow.getByRole('button', { name: '关联到争点' }).click()
    const linkDialog = page.getByRole('dialog', { name: '关联争点' })
    await linkDialog.getByLabel('选择争点').selectOption('I2')
    await linkDialog.getByLabel('选择关系').selectOption('refutes')
    await linkDialog.getByRole('button', { name: '关联' }).click()
    const linkBody = (await linkRequest).postDataJSON() as { patch: { issueLinks: Array<Record<string, any>> } }
    expect(linkBody.patch.issueLinks).toHaveLength(2)
    expect(linkBody.patch.issueLinks[1]).toEqual({ issueId: 'I2', evidenceId: 'E001', relation: 'refutes' })

    // 矩阵：I2 行聚合出 E001 · 反驳削弱
    const issueRow = page.locator('[data-matrix] tr').filter({ hasText: '违约金是否过高' })
    await expect(issueRow).toContainText('E001')
    await expect(issueRow).toContainText('反驳削弱')

    // 格内移除关联（issueLinks 去掉该行）
    const removeRequest = legalPatch(page)
    await issueRow.getByRole('button', { name: '移除 E001 与 I2 的关联' }).click()
    const removeBody = (await removeRequest).postDataJSON() as { patch: { issueLinks: Array<Record<string, any>> } }
    expect(removeBody.patch.issueLinks).toEqual([{ issueId: 'I1', evidenceId: 'E001', relation: 'proves' }])
    await expect(page.getByLabel('移除 E001 与 I2 的关联')).toHaveCount(0)
    expect(state.lastPatch?.issueLinks).toHaveLength(1)
  })

  test('标 duplicate：状态变化且选入证据被禁用', async ({ page }) => {
    const state = await stubCaseApi(page)
    await page.goto(`/?domain=legal&page=case&caseId=${CASE_ID}&area=materials`)

    await page.locator('[data-file-row="M001"]').click()
    const dialog = page.getByRole('dialog', { name: /M001/ })
    await dialog.getByRole('button', { name: '标为重复' }).click()
    await dialog.getByLabel('选择原始资料').selectOption('M002')
    const patchRequest = legalPatch(page)
    await dialog.getByRole('button', { name: '标注重复' }).click()
    const body = (await patchRequest).postDataJSON() as { patch: { materials: Array<Record<string, any>> } }
    const marked = body.patch.materials.find((item) => item.id === 'M001')
    expect(marked).toMatchObject({ status: 'duplicate', duplicateOf: 'M002' })
    expect(body.patch.materials).toHaveLength(2)

    // 弹层回显 + 重复件选入被禁（M001 已入证据，禁用态仍在）
    await expect(dialog).toContainText(/重复于 M002/)
    await expect(dialog.getByRole('button', { name: '选入证据目录' })).toBeDisabled()
    expect(state.calls.patch).toBe(1)
  })

  test('案件信息编辑：标量字段与对方当事人落 PATCH 请求体', async ({ page }) => {
    const state = await stubCaseApi(page)
    await page.goto(`/?domain=legal&page=case&caseId=${CASE_ID}&area=overview`)

    const patchRequest = legalPatch(page)
    await page.getByRole('button', { name: '编辑', exact: true }).click()
    const dialog = page.getByRole('dialog', { name: '编辑案件信息' })
    await expect(dialog).toBeVisible()
    await dialog.getByLabel('案由').fill('买卖合同纠纷')
    await dialog.getByLabel('法院').fill('上海市浦东新区人民法院')
    await dialog.getByLabel('诉讼金额').fill('80 万元')

    // 对方当事人：新增一行（parties 数组整体替换）
    const nameInputs = dialog.getByLabel('名称', { exact: true })
    await dialog.getByRole('button', { name: '添加当事人' }).click()
    await expect(nameInputs).toHaveCount(2)
    await nameInputs.nth(1).fill('丙公司')
    await dialog.getByLabel('地位', { exact: true }).nth(1).fill('第三人')

    await dialog.getByRole('button', { name: '保存' }).click()

    const body = (await patchRequest).postDataJSON() as { patch: Record<string, any> }
    expect(body.patch.cause).toBe('买卖合同纠纷')
    expect(body.patch.court).toBe('上海市浦东新区人民法院')
    expect(body.patch.claimAmount).toBe('80 万元')
    // 未改动字段一并整体提交（标量 PATCH；v9.3 新增 6 标量同批提交）
    expect(body.patch.caseNo).toBe('（2026）沪01民初1号')
    expect(body.patch.judge).toBe('周某')
    expect(body.patch.parties).toEqual([
      { name: '乙公司', role: '被告' },
      { name: '丙公司', role: '第三人' },
    ])
    expect(state.lastPatch?.cause).toBe('买卖合同纠纷')

    // 界面回显
    await expect(dialog).toHaveCount(0)
    await expect(page.getByText('买卖合同纠纷', { exact: true })).toBeVisible()
    await expect(page.getByText('上海市浦东新区人民法院', { exact: true })).toBeVisible()
    await expect(page.getByText('丙公司（第三人）')).toBeVisible()
  })

  test('新增期限与工作记录：D 编号递增，workLogs 全量追加', async ({ page }) => {
    const state = await stubCaseApi(page)
    await page.goto(`/?domain=legal&page=case&caseId=${CASE_ID}&area=timeline`)

    // 期限：D 编号 max+1（现有 D1 → D2）
    const deadlineRequest = legalPatch(page)
    await page.getByRole('button', { name: '新增期限' }).click()
    const deadlineDialog = page.getByRole('dialog', { name: '新增期限' })
    await deadlineDialog.getByLabel('事项').fill('举证截止')
    await deadlineDialog.getByLabel('时间（可空）').fill('2026-12-30 09:00')
    await deadlineDialog.getByRole('button', { name: '创建' }).click()
    const deadlineBody = (await deadlineRequest).postDataJSON() as { patch: { deadlines: Array<Record<string, any>> } }
    expect(deadlineBody.patch.deadlines).toHaveLength(2)
    expect(deadlineBody.patch.deadlines[1]).toMatchObject({
      id: 'D2',
      title: '举证截止',
      due: '2026-12-30 09:00',
      status: '待办',
    })
    await expect(page.getByText('举证截止', { exact: true })).toBeVisible()

    // 工作记录：全量数组追加
    const logRequest = legalPatch(page)
    await page.getByRole('button', { name: '新增记录' }).click()
    const logDialog = page.getByRole('dialog', { name: '新增工作记录' })
    await logDialog.getByLabel('日期（可空）').fill('2026-12-20')
    await logDialog.getByLabel('内容').fill('整理证据清单')
    await logDialog.getByRole('button', { name: '创建' }).click()
    const logBody = (await logRequest).postDataJSON() as { patch: { workLogs: Array<Record<string, any>> } }
    expect(logBody.patch.workLogs).toHaveLength(2)
    expect(logBody.patch.workLogs[1]).toEqual({ date: '2026-12-20', text: '整理证据清单' })
    await expect(page.getByText('整理证据清单', { exact: true })).toBeVisible()
    expect(state.lastPatch?.workLogs).toHaveLength(2)
  })
})
