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
      { id: 'contract-review:nonlit-review-contract' },
      { id: 'equity-dispute:nonlit-corporate-governance' },
    ],
  },
]

test('handoff keeps all explicitly requested skills that are available', () => {
  assert.deepEqual(
    validateHandoffSkillIds([
      'contract-review:nonlit-review-contract',
      'equity-dispute:nonlit-corporate-governance',
    ], catalog),
    {
      valid: true,
      skillIds: [
        'contract-review:nonlit-review-contract',
        'equity-dispute:nonlit-corporate-governance',
      ],
    },
  )
})

test('handoff rejects missing requested skill instead of silently dropping it', () => {
  assert.deepEqual(
    validateHandoffSkillIds([
      'equity-dispute:nonlit-corporate-governance',
      'due-diligence-team:nonlit-review-contract',
    ], catalog),
    {
      valid: false,
      missingSkillIds: ['due-diligence-team:nonlit-review-contract'],
    },
  )
})

test('handoff deduplicates requested ids without hiding missing entries', () => {
  assert.deepEqual(
    validateHandoffSkillIds([
      'contract-review:nonlit-review-contract',
      'contract-review:nonlit-review-contract',
      'missing:skill',
      'missing:skill',
    ], catalog),
    { valid: false, missingSkillIds: ['missing:skill'] },
  )
})

test('handoff accepts only the exact requested and available expert', () => {
  assert.deepEqual(validateHandoffExpert('legal-document', {
    expert_id: 'legal-document', unavailable_reason: null,
  }), { valid: true })
  assert.deepEqual(validateHandoffExpert(null, undefined), { valid: true })
  assert.deepEqual(validateHandoffExpert('equity-dispute', {
    expert_id: null, unavailable_reason: null,
  }), {
    valid: false, actualExpertId: null, reason: null,
  })
  assert.deepEqual(validateHandoffExpert('due-diligence-team', {
    expert_id: 'due-diligence-team', unavailable_reason: 'EXPERT_UNAVAILABLE',
  }), {
    valid: false,
    actualExpertId: 'due-diligence-team',
    reason: 'EXPERT_UNAVAILABLE',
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
      .map((name) => name.trim().replace(/^["']|["']$/g, ''))
      .filter(Boolean)
    assert.ok(leadSkills.includes(route.skill), `${route.page}: lead does not declare ${route.skill}`)

    await readFile(
      new URL(`${route.expertId}/skills/${route.skill}/SKILL.md`, expertsRoot),
      'utf8',
    )
  }
})

test('medical recommended queries carry only source text and explicit skill routes', async () => {
  const raw = await readFile(
    new URL('../subpackages/medical/recommended-queries.json', import.meta.url),
    'utf8',
  )
  const groups = JSON.parse(raw).groups
  const items = groups.flatMap((group) => group.items)
  assert.equal(items.length, 8)
  const routesByExpert = new Map(medicalRoutes.map((route) => [route.expertId, route]))
  for (const item of items) {
    const route = routesByExpert.get(item.expertId)
    assert.ok(route, `${item.title}: unexpected expertId ${item.expertId}`)
    assert.deepEqual(item.skillIds, [route.skillId], item.title)
    assert.ok(!/^(中文|English|自动识别)翻译成|^整理病历：/.test(item.prompt), item.title)
    assert.ok(!item.prompt.includes('\n\n'), `${item.title}: delivery note must not be embedded`)
  }

  const queries = await loadMedicalTs('../subpackages/medical/src/data/queries.ts')
  const recordQueries = await loadMedicalTs('../subpackages/medical/src/data/recordQueries.ts')
  assert.deepEqual(queries.QUERIES.map((q) => q.source), groups[1].items.map((i) => i.prompt))
  assert.deepEqual(recordQueries.RECORD_QUERIES.map((q) => q.source), groups[0].items.map((i) => i.prompt))
})
