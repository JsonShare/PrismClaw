/**
 * 材料与证据区共用工具单测（编号分配护栏 + 缺口派生单一口径）。
 *
 * 跑法：cd frontend && node --test tests/unit/material-helpers.test.ts
 * （Node 22 type stripping 直跑 TS；materialHelpers.ts 零运行时依赖、仅 type import）
 */
import assert from 'node:assert/strict'
import { test } from 'node:test'

import {
  deriveGapIssueIds,
  nextSequenceId,
} from '../../subpackages/legal/src/pages/case/areas/materialHelpers.ts'
import type { CaseData } from '../../subpackages/legal/src/types/case.ts'

/* ── nextSequenceId：与 backend domain/case.py next_sequence_id 同口径 ── */

test('编号分配：空 → M001（宽度 3 补零）', () => {
  assert.equal(nextSequenceId([], 'M', 3), 'M001')
})

test('编号分配：[M001] → M002（读最大值 + 1，顺序无关）', () => {
  assert.equal(nextSequenceId(['M001'], 'M', 3), 'M002')
  assert.equal(nextSequenceId(['M003', 'M001'], 'M', 3), 'M004')
})

test('编号分配：[M999] → M1000（宽度只保下限，不截断高位）', () => {
  assert.equal(nextSequenceId(['M999'], 'M', 3), 'M1000')
})

test('编号分配：宽度 0（I/D/S/R）不补零；异前缀/脏值不参与；删除不复用', () => {
  assert.equal(nextSequenceId([], 'I'), 'I1')
  assert.equal(nextSequenceId(['I1', 'I9'], 'I'), 'I10')
  // 只认 `前缀+数字` 整串匹配，其余 id 忽略
  assert.equal(nextSequenceId(['I1', 'X99', 'I-x', ''], 'I'), 'I2')
  // 删除不回收：只按现存最大值递增
  assert.equal(nextSequenceId(['I3'], 'I'), 'I4')
})

/* ── deriveGapIssueIds：矩阵徽章与缺口清单的唯一缺口口径 ── */

function makeData(parts: Record<string, unknown>): CaseData {
  return { schemaVersion: 1, ...parts } as unknown as CaseData
}

const ISSUE = { id: 'I1', title: '是否逾期交付', claimantView: '', opponentView: '', status: '已梳理' }
const EVIDENCE = {
  id: 'E001',
  materialId: 'M001',
  sourcePage: null,
  kind: 'FACT',
  title: '交付期限',
  content: '',
  provePurpose: '',
  fact: '',
  verifyStatus: '待核',
}

test('缺口派生：无 proves 关系的争点进集合，有 proves 的不进', () => {
  const data = makeData({
    issues: [ISSUE, { ...ISSUE, id: 'I2' }],
    evidencePoints: [EVIDENCE],
    issueLinks: [{ issueId: 'I1', evidenceId: 'E001', relation: 'proves' }],
  })
  const gaps = deriveGapIssueIds(data)
  assert.ok(!gaps.has('I1'))
  assert.ok(gaps.has('I2'))
})

test('缺口派生：关系指向损坏证据不计入证明（统一排除 corrupt）', () => {
  const data = makeData({
    issues: [ISSUE],
    evidencePoints: [{ ...EVIDENCE, corrupt: true }],
    issueLinks: [{ issueId: 'I1', evidenceId: 'E001', relation: 'proves' }],
  })
  assert.ok(deriveGapIssueIds(data).has('I1'))
})

test('缺口派生：supports/refutes 不算证明；损坏争点不进集合', () => {
  const data = makeData({
    issues: [ISSUE, { ...ISSUE, id: 'I2', corrupt: true }],
    evidencePoints: [EVIDENCE],
    issueLinks: [
      { issueId: 'I1', evidenceId: 'E001', relation: 'supports' },
      { issueId: 'I2', evidenceId: 'E001', relation: 'proves' },
    ],
  })
  const gaps = deriveGapIssueIds(data)
  assert.ok(gaps.has('I1'))
  assert.ok(!gaps.has('I2')) // 损坏争点直接排除
})
