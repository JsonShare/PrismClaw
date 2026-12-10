import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'
import { build } from 'esbuild'

const entry = new URL('../src/domains/handoff.ts', import.meta.url)
const result = await build({
  entryPoints: [entry.pathname],
  bundle: true,
  write: false,
  platform: 'node',
  format: 'esm',
})
const code = result.outputFiles[0].text
const { validateHandoffExpert, validateHandoffSkillIds } = await import(
  `data:text/javascript;base64,${Buffer.from(code).toString('base64')}`
)

const catalog = [
  {
    skills: [
      { id: 'contract-law:commercial-review-workflow' },
      { id: 'corporate-law:commercial-review-workflow' },
    ],
  },
]

test('handoff keeps all explicitly requested skills that are available', () => {
  assert.deepEqual(
    validateHandoffSkillIds([
      'contract-law:commercial-review-workflow',
      'corporate-law:commercial-review-workflow',
    ], catalog),
    {
      valid: true,
      skillIds: [
        'contract-law:commercial-review-workflow',
        'corporate-law:commercial-review-workflow',
      ],
    },
  )
})

test('handoff rejects missing requested skill instead of silently dropping it', () => {
  assert.deepEqual(
    validateHandoffSkillIds([
      'corporate-law:commercial-review-workflow',
      'ma-transaction-law:commercial-review-workflow',
    ], catalog),
    {
      valid: false,
      missingSkillIds: ['ma-transaction-law:commercial-review-workflow'],
    },
  )
})

test('handoff deduplicates requested ids without hiding missing entries', () => {
  assert.deepEqual(
    validateHandoffSkillIds([
      'contract-law:commercial-review-workflow',
      'contract-law:commercial-review-workflow',
      'missing:skill',
      'missing:skill',
    ], catalog),
    { valid: false, missingSkillIds: ['missing:skill'] },
  )
})

test('handoff accepts only the exact requested and available expert', () => {
  assert.deepEqual(validateHandoffExpert('legal-drafting', {
    expert_id: 'legal-drafting', unavailable_reason: null,
  }), { valid: true })
  assert.deepEqual(validateHandoffExpert(null, undefined), { valid: true })
  assert.deepEqual(validateHandoffExpert('corporate-law', {
    expert_id: null, unavailable_reason: null,
  }), {
    valid: false, actualExpertId: null, reason: null,
  })
  assert.deepEqual(validateHandoffExpert('ma-transaction-law', {
    expert_id: 'ma-transaction-law', unavailable_reason: 'MODULE_DISABLED',
  }), {
    valid: false,
    actualExpertId: 'ma-transaction-law',
    reason: 'MODULE_DISABLED',
  })
})

async function loadMedicalTs(relativePath) {
  const entry = new URL(relativePath, import.meta.url)
  const built = await build({
    entryPoints: [entry.pathname],
    bundle: true,
    write: false,
    platform: 'node',
    format: 'esm',
  })
  const code = built.outputFiles[0].text
  return import(`data:text/javascript;base64,${Buffer.from(code).toString('base64')}`)
}

const medicalExpert = await loadMedicalTs('../subpackages/medical/src/data/expert.ts')
const recordText = await loadMedicalTs('../subpackages/medical/src/lib/recordText.ts')

const medicalRoutes = [
  {
    page: 'translate',
    expertId: medicalExpert.MEDICAL_TRANSLATION_EXPERT_ID,
    skillId: medicalExpert.MEDICAL_TRANSLATION_SKILL,
    skill: 'medical-translation',
  },
  {
    page: 'record',
    expertId: medicalExpert.RECORD_EXPERT_ID,
    skillId: medicalExpert.RECORD_SKILL,
    skill: 'panoramic-record-html',
  },
]

test('medical workbench routes resolve to shipped, lead-declared skills', async () => {
  const expertsRoot = new URL('../../backend/.prismclaw/experts/', import.meta.url)
  for (const route of medicalRoutes) {
    assert.equal(route.skillId, `${route.expertId}:${route.skill}`, route.page)
    const manifest = JSON.parse(
      await readFile(new URL(`${route.expertId}/.plugin/plugin.json`, expertsRoot), 'utf8'),
    )
    assert.equal(manifest.name, route.expertId, route.page)
    const declaredSkills = manifest.skills.map((path) => path.replace(/\/+$/, '').split('/').at(-1))
    assert.ok(declaredSkills.includes(route.skill), `${route.page}: manifest missing ${route.skillId}`)

    const agentPath = manifest.agents
      .find((path) => path.endsWith(`/${manifest.agentName}.md`))
      .replace(/^\.\//, '')
    const agentText = await readFile(
      new URL(`${route.expertId}/${agentPath}`, expertsRoot),
      'utf8',
    )
    const skillsLine = agentText.match(/^skills:\s*\[(.*)\]\s*$/m)
    const leadSkills = (skillsLine?.[1] ?? '')
      .split(',')
      .map((name) => name.trim())
      .filter(Boolean)
    assert.ok(leadSkills.includes(route.skill), `${route.page}: lead does not declare ${route.skill}`)

    await readFile(
      new URL(`${route.expertId}/skills/${route.skill}/SKILL.md`, expertsRoot),
      'utf8',
    )
  }
})

test('medical recommended queries only select existing workbench experts', async () => {
  const raw = await readFile(
    new URL('../subpackages/medical/recommended-queries.json', import.meta.url),
    'utf8',
  )
  const items = JSON.parse(raw).groups.flatMap((group) => group.items)
  assert.equal(items.length, 8)
  const allowed = new Set(medicalRoutes.map((route) => route.expertId))
  for (const item of items) {
    assert.ok(allowed.has(item.expertId), `${item.title}: unexpected expertId ${item.expertId}`)
  }
})

const recordModes = ['panorama', 'timeline', 'mdt', 'medication']

test('record text-only handoff asks for prose instead of a conflicting HTML page', () => {
  for (const mode of recordModes) {
    const text = recordText.buildRecordText(
      { mode, materials: [], sortOrder: 'desc', extra: '' },
      { kind: 'text', name: '粘贴病历.md' },
    )
    assert.match(text, /整理形态：.*文字稿/, mode)
    assert.match(text, /以粘贴内容为准/, mode)
    assert.match(text, /直接在回复中给出结果，默认不生成文件/, mode)
    assert.doesNotMatch(text, /HTML|三视图齐全/, mode)
  }
})

test('record file handoff keeps the selected HTML deliverable', () => {
  for (const mode of recordModes) {
    const text = recordText.buildRecordText(
      { mode, materials: [], sortOrder: 'desc', extra: '' },
      { kind: 'file', name: '出院记录.pdf' },
    )
    assert.match(text, /以附件内容为准/, mode)
    assert.match(text, /交付方式：随附.*HTML/, mode)
    if (mode === 'panorama') assert.match(text, /全景病历页（三视图齐全）/, mode)
  }
})
