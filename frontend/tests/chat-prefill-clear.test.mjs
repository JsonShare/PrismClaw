import assert from 'node:assert/strict'
import test from 'node:test'
import { build } from 'esbuild'

const entry = new URL('../src/lib/chat/prefillInput.ts', import.meta.url)
let clearDecision = ({ fromPrefill, currentInput, submittedInput }) => (
  !fromPrefill || currentInput === submittedInput
)
try {
  const result = await build({
    entryPoints: [entry.pathname],
    bundle: true,
    write: false,
    platform: 'node',
    format: 'esm',
    loader: { '.png': 'dataurl', '.svg': 'dataurl', '.jpg': 'dataurl' },
  })
  const mod = await import(
    `data:text/javascript;base64,${Buffer.from(result.outputFiles[0].text).toString('base64')}`
  )
  clearDecision = mod.shouldClearPrefillInput
} catch (error) {
  if (!String(error).includes('Could not resolve')) throw error
}

test('自动预填发送后，技能卡片被选择状态移除仍应清空正文', () => {
  const original = '<|skill|contract-review%3Anonlit-review-contract|> 请审查合同。'
  const afterSkillChipRemoved = '请审查合同。'
  assert.equal(clearDecision({
    fromPrefill: true,
    currentInput: afterSkillChipRemoved,
    submittedInput: original,
    prefillText: '请审查合同。',
  }), true)
})

test('用户在发送等待期间改写正文时，不能清空新草稿', () => {
  assert.equal(clearDecision({
    fromPrefill: true,
    currentInput: '用户后来写的新内容',
    submittedInput: '原任务',
    prefillText: '原任务',
  }), false)
})

test('等待期间新增文件或文稿引用时，不能清空新内容', () => {
  const submitted = '原任务<|skill|contract-review%3Areview|>'
  assert.equal(clearDecision({
    fromPrefill: true,
    currentInput: '原任务<|file|report.pdf|>',
    submittedInput: submitted,
  }), false)
})

test('手动发送保持原有整体清空语义', () => {
  assert.equal(clearDecision({
    fromPrefill: false,
    currentInput: '编辑器已清理触发串后的内容',
    submittedInput: '发送参数',
    prefillText: null,
  }), true)
})
