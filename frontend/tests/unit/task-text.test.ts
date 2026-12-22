/**
 * 任务文本契约单测（设计 §5.3 / §7 验收硬项："任务文本不含材料正文"）。
 *
 * 跑法：cd frontend && node --test tests/unit/task-text.test.ts
 * （Node 22 type stripping 直跑 TS；taskText.ts 零运行时依赖、仅 type import）
 */
import assert from 'node:assert/strict'
import { test } from 'node:test'

import { buildTaskText } from '../../subpackages/legal/src/pages/case/taskText.ts'
import type { CaseDetail } from '../../subpackages/legal/src/types/case.ts'

const DETAIL = {
  id: 'case-3f9a2c1b',
  name: '合成演示案件服务合同纠纷',
  status: 'active',
  schemaVersion: 1,
  owner: 'tester',
  createdAt: '2026-12-20 10:00',
  updatedAt: '2026-12-20 10:00',
  archivedAt: null,
  data: {
    schemaVersion: 1,
    cause: '服务合同纠纷',
    caseNo: '（2026）沪0105民初1234号',
    court: '上海市长宁区人民法院',
    partyRole: '原告',
    client: '合成委托人 A',
    parties: [{ name: '合成被告 B', role: '被告' }],
    stage: '一审',
    stageStatus: 'active',
    claimAmount: '120 万元',
    timeline: [],
    deadlines: [{ id: 'D1', due: '2026-12-25 14:00', title: '开庭', status: '待办' }],
    workLogs: [],
    materials: [
      { id: 'M001', path: 'materials/合同/服务合同.pdf', folder: '合同', status: 'organized' },
      { id: 'M002', path: 'materials/合同/服务合同 (1).pdf', folder: '合同', status: 'duplicate' },
      { id: 'M003', path: 'materials/坏条目.pdf', status: 'pending', corrupt: true },
    ],
    evidencePoints: [{ id: 'E001', materialId: 'M001', kind: 'FACT', title: '合同价款', content: '…', verifyStatus: '已核' }],
    issues: [{ id: 'I1', title: '是否逾期交付', claimantView: '我方按约', opponentView: '对方主张', status: '已梳理' }],
    issueLinks: [],
    searches: [],
    runRecords: [],
    corruptEntries: {},
  },
  derived: { counts: { materials: 3, evidence: 1, issues: 1 } },
} as unknown as CaseDetail

test('路径方言：materials/ 前缀转 project/，模型口径', () => {
  const text = buildTaskText(DETAIL, '分析证据缺口')
  assert.ok(text.includes('project/materials/合同/服务合同.pdf'))
  // 清单行用模型口径，不残留 API 口径的 materials/ 路径
  assert.ok(!text.includes('- M001 materials/'))
})

test('不含材料正文：清单行只有编号+路径，文本规模受摘要约束', () => {
  const text = buildTaskText(DETAIL, '分析证据缺口')
  assert.ok(text.includes('不随任务内嵌正文'))
  // duplicate 与损坏条目不进清单
  assert.ok(!text.includes('服务合同 (1).pdf'))
  assert.ok(!text.includes('materials/坏条目.pdf'))
  // 摘要+清单+任务的规模上限（正文内嵌必然远超）
  assert.ok(text.length < 2000, `任务文本过长：${text.length}`)
  // 摘要字段齐全
  assert.ok(text.includes('案由：服务合同纠纷'))
  assert.ok(text.includes('争点：I1 是否逾期交付'))
  assert.ok(text.includes('任务：分析证据缺口'))
})
