import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import vm from 'node:vm'
import ts from 'typescript'

function loadSkillsService(response) {
  const source = readFileSync(new URL('../src/services/skills.ts', import.meta.url), 'utf8')
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  })
  const module = { exports: {} }
  vm.runInNewContext(outputText, {
    module,
    exports: module.exports,
    require(id) {
      if (id === './request') return { http: { get: async () => response } }
      throw new Error(`Unexpected import: ${id}`)
    },
  })
  return module.exports
}

test('listSkills preserves backend qualified ids', async () => {
  const { listSkills } = loadSkillsService([
    { id: 'pdf', name: 'pdf', name_zh: 'PDF 处理' },
    { id: 'writer:draft', name: 'draft', name_zh: '草稿' },
  ])

  const items = await listSkills()

  assert.deepEqual(
    JSON.parse(JSON.stringify(items.map((item) => ({ id: item.id, name: item.name })))),
    [
      { id: 'pdf', name: 'pdf' },
      { id: 'writer:draft', name: 'draft' },
    ],
  )
})
