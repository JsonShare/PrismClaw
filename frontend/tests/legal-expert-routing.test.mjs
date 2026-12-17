import assert from 'node:assert/strict'
import { readFile, readdir } from 'node:fs/promises'
import test from 'node:test'
import { build } from 'esbuild'

const dataRoot = new URL('../subpackages/legal/src/data/', import.meta.url)
const built = new Map()

async function loadTs(name) {
  if (built.has(name)) return built.get(name)
  const entry = new URL(name, dataRoot)
  const result = await build({
    entryPoints: [entry.pathname],
    bundle: true,
    write: false,
    platform: 'node',
    format: 'esm',
  })
  const code = result.outputFiles[0].text
  const module = await import(`data:text/javascript;base64,${Buffer.from(code).toString('base64')}`)
  built.set(name, module)
  return module
}

const routing = await loadTs('expert.ts')
const traditional = await loadTs('traditional.ts')
const templates = await loadTs('templates.ts')
const element = await loadTs('element.ts')
const contractReview = await loadTs('contractReviewExpert.ts')

const expertsRoot = new URL('../../backend/.prismclaw/experts/', import.meta.url)

async function loadExpertSkills() {
  const manifests = new Map()
  for (const entry of await readdir(expertsRoot, { withFileTypes: true })) {
    if (!entry.isDirectory()) continue
    const manifest = JSON.parse(
      await readFile(new URL(`${entry.name}/.plugin/plugin.json`, expertsRoot), 'utf8'),
    )
    const skills = new Map()
    for (const rawPath of manifest.skills ?? []) {
      const skillPath = rawPath.replace(/^\.\//, '').replace(/\/+$/, '')
      skills.set(skillPath.split('/').at(-1), skillPath)
    }
    manifests.set(entry.name, skills)
  }
  return manifests
}

const expertSkills = await loadExpertSkills()
const leadSkillsCache = new Map()

async function assertSkillDeclaredByLead(owner, skill, label) {
  if (!leadSkillsCache.has(owner)) {
    const manifest = JSON.parse(
      await readFile(new URL(`${owner}/.plugin/plugin.json`, expertsRoot), 'utf8'),
    )
    const agentPath = (
      manifest.agents?.find((path) => path.endsWith(`/${manifest.agentName}.md`))
      ?? manifest.agents?.[0]
    )?.replace(/^\.\//, '')
    assert.ok(agentPath, `${owner}: missing lead agent declaration`)
    const agentText = await readFile(new URL(`${owner}/${agentPath}`, expertsRoot), 'utf8')
    const skillsLine = agentText.match(/^skills:\s*\[(.*)\]\s*$/m)
    leadSkillsCache.set(owner, new Set(
      (skillsLine?.[1] ?? '').split(',').map((name) => name.trim()).filter(Boolean),
    ))
  }
  assert.ok(
    leadSkillsCache.get(owner).has(skill),
    `${label}: ${owner} lead agent does not declare ${skill}; scope would hide it`,
  )
}

async function assertContractReviewRoute(contractType, expectedExpert) {
  const route = contractReview.contractReviewRoute(contractType)
  const label = contractType || '未指定'
  assert.equal(route.expertId, expectedExpert, label)
  assert.deepEqual(
    route.skillIds,
    [`${expectedExpert}:nonlit-review-contract`],
    label,
  )
  for (const skillId of route.skillIds) {
    const [owner, skill] = skillId.split(':')
    assert.equal(owner, route.expertId, `${label}: skill owner mismatch`)
    const skillPath = expertSkills.get(owner)?.get(skill)
    assert.ok(skillPath, `${label}: missing ${skillId}`)
    await assertSkillDeclaredByLead(owner, skill, label)
    const skillText = await readFile(
      new URL(`${owner}/${skillPath}/SKILL.md`, expertsRoot),
      'utf8',
    )
    assert.match(
      skillText,
      /^\s*-\s*submit_document_review\s*$/m,
      `${label}: ${skillId} must explicitly allow submit_document_review`,
    )
    const profileUrl = new URL(`${owner}/${skillPath}/review_profile.json`, expertsRoot)
    const profile = JSON.parse(await readFile(profileUrl, 'utf8'))
    assert.equal(profile.schema, 'document-review-profile-v1', label)
    assert.ok(profile.report?.filename_suffix?.endsWith('.md'), label)
  }
}

const formCases = [
  ['婚前财产协议', 'family-team', 'family-team:lit-case-intake'],
  ['自书遗嘱', 'family-team', 'family-team:lit-case-intake'],
  ['劳动仲裁申请书', 'labor-dispute-team', 'labor-dispute-team:lit-labor-dispute'],
  ['解除劳动关系通知书', 'labor-dispute-team', 'labor-dispute-team:lit-labor-dispute'],
  ['借据（借条）', 'contract-review', 'contract-review:nonlit-review-contract'],
  ['借款合同', 'contract-review', 'contract-review:nonlit-review-contract'],
  ['买卖合同', 'contract-review', 'contract-review:nonlit-review-contract'],
  ['律师函', 'contract-dispute-team', 'contract-dispute-team:lit-draft-complaint'],
  ['征信异议申请书', 'legal-document', 'legal-document:lit-draft-complaint'],
  ['行政起诉状', 'legal-document', 'legal-document:lit-draft-complaint'],
  ['刑事自诉状', 'legal-document', 'legal-document:lit-draft-complaint'],
  ['民事起诉状', 'legal-document', 'legal-document:lit-draft-complaint'],
]

test('traditional document routes match the owning delivery capability', () => {
  for (const [docType, expertId, skillId] of formCases) {
    assert.equal(routing.expertIdFor(docType), expertId, docType)
    assert.deepEqual(routing.skillIdsFor('traditional', docType), [skillId], docType)
  }
})

test('element routing uses case type instead of treating every complaint as commercial litigation', () => {
  const cases = [
    [{ caseType: '离婚纠纷', subType: '起诉状' }, 'family-team', 'family-team:lit-analyze-claim-basis'],
    [{ caseType: '劳动争议纠纷', subType: '答辩状' }, 'labor-dispute-team', 'labor-dispute-team:lit-labor-dispute'],
    [{ caseType: '民间借贷纠纷', subType: '起诉状' }, 'legal-document', 'legal-document:lit-draft-complaint'],
    [{ caseType: '买卖合同纠纷', subType: '起诉状' }, 'legal-document', 'legal-document:lit-draft-complaint'],
    [{ caseType: '证券虚假陈述责任纠纷', subType: '起诉状' }, 'contract-dispute-team', 'contract-dispute-team:lit-draft-complaint'],
    [{ caseType: '侵害商标权纠纷', subType: '起诉状' }, 'legal-document', 'legal-document:lit-draft-complaint'],
    [{ caseType: '侮辱案', subType: '自诉状' }, 'legal-document', 'legal-document:lit-draft-complaint'],
  ]
  for (const [pick, expertId, skillId] of cases) {
    assert.equal(routing.expertIdFor(null, 'element', pick), expertId, pick.caseType)
    assert.deepEqual(routing.skillIdsFor('element', null, pick), [skillId], pick.caseType)
  }
})

test('free drafting and unclassified opinions do not force a skill', () => {
  assert.deepEqual(routing.skillIdsFor('traditional', null), [])
  for (const docType of ['自由起草', '法律意见书（民事）', '法律意见书（非诉）']) {
    assert.equal(routing.expertIdFor(docType), 'legal-document')
    assert.deepEqual(routing.skillIdsFor('traditional', docType), [])
  }
})

test('contract review routes every selectable type to an executable delivery skill', async () => {
  const expected = new Map([
    ['股权转让协议', 'equity-dispute'],
    ['股东协议', 'equity-dispute'],
    ['增资协议', 'equity-dispute'],
    ['收购协议', 'due-diligence-team'],
    ['投资入股协议', 'due-diligence-team'],
  ])
  const options = contractReview.CONTRACT_TYPE_GROUPS.flatMap((group) => group.options)
  assert.equal(options.length, 15)
  for (const contractType of ['', ...options]) {
    await assertContractReviewRoute(
      contractType,
      expected.get(contractType) ?? 'contract-review',
    )
  }
  for (const contractType of ['公司章程', '股东会决议', '董事会决议', '出资协议', '并购协议']) {
    await assertContractReviewRoute(
      contractType,
      /并购|收购|投资入股/.test(contractType) ? 'due-diligence-team' : 'equity-dispute',
    )
  }
})

test('recommended queries only select experts that exist in the current catalog', async () => {
  const raw = await readFile(
    new URL('../subpackages/legal/recommended-queries.json', import.meta.url),
    'utf8',
  )
  const recommendations = JSON.parse(raw)
  const items = recommendations.groups.flatMap((group) => group.items)
  assert.equal(items.length, 20)
  for (const item of items) {
    assert.ok(expertSkills.has(item.expertId), `${item.title}: missing ${item.expertId}`)
  }
})

test('recommended query ownership matches the reviewed task boundaries', async () => {
  const raw = await readFile(
    new URL('../subpackages/legal/recommended-queries.json', import.meta.url),
    'utf8',
  )
  const recommendations = JSON.parse(raw)
  const byTitle = new Map(
    recommendations.groups
      .flatMap((group) => group.items)
      .map((item) => [item.title, item]),
  )

  assert.equal(byTitle.get('生成咨询提纲')?.expertId, 'legal-document')
  assert.equal(byTitle.get('生成风险提示')?.expertId, 'legal-document')
  assert.equal(byTitle.get('起草股东合作协议')?.expertId, 'equity-dispute')
  assert.match(byTitle.get('起草股东合作协议')?.prompt ?? '', /股权安排|股东会/)
  assert.equal(byTitle.has('起草合作协议'), false)

  for (const title of ['生成争议沟通函件', '生成争议答复草案']) {
    const item = byTitle.get(title)
    assert.equal(item?.expertId, 'contract-dispute-team')
    assert.match(item?.prompt ?? '', /律师函|催告|答辩|争议/)
    assert.match(item?.prompt ?? '', /不属于本推荐项/)
  }
})

const NON_DEFAULT_TRADITIONAL_ROUTES = {
  律师函: ['contract-dispute-team', 'contract-dispute-team:lit-draft-complaint'],
  婚前财产协议: ['family-team', 'family-team:lit-case-intake'],
  婚内财产协议: ['family-team', 'family-team:lit-case-intake'],
  抚养权变更协议: ['family-team', 'family-team:lit-case-intake'],
  自书遗嘱: ['family-team', 'family-team:lit-case-intake'],
  劳动仲裁申请书: ['labor-dispute-team', 'labor-dispute-team:lit-labor-dispute'],
  解除劳动关系通知书: ['labor-dispute-team', 'labor-dispute-team:lit-labor-dispute'],
  买卖合同: ['contract-review', 'contract-review:nonlit-review-contract'],
  借款合同: ['contract-review', 'contract-review:nonlit-review-contract'],
  '借据（借条）': ['contract-review', 'contract-review:nonlit-review-contract'],
}

// 每个案由在每个 subType 下的路由都必须稳定；未列出的案由显式使用
// legal-document + lit-draft-complaint，不允许“测试只覆盖代表样例”。
const FAMILY_PROCEDURE_ROUTES = Object.fromEntries([
  '离婚纠纷', '抚养纠纷', '探望权纠纷', '监护权纠纷', '分家析产纠纷', '继承纠纷', '遗嘱继承纠纷',
].map((caseType) => [caseType, ['family-team', 'family-team:lit-analyze-claim-basis']]))

const NON_DEFAULT_ELEMENT_ROUTES = {
  ...FAMILY_PROCEDURE_ROUTES,
  民间借贷纠纷: ['legal-document', 'legal-document:lit-draft-complaint'],
  劳动争议纠纷: ['labor-dispute-team', 'labor-dispute-team:lit-labor-dispute'],
  融资租赁合同纠纷: ['contract-dispute-team', 'contract-dispute-team:lit-draft-complaint'],
  建设工程施工合同纠纷: ['contract-dispute-team', 'contract-dispute-team:lit-draft-complaint'],
  证券虚假陈述责任纠纷: ['contract-dispute-team', 'contract-dispute-team:lit-draft-complaint'],
  财产损失保险合同纠纷: ['contract-dispute-team', 'contract-dispute-team:lit-draft-complaint'],
  责任保险合同纠纷: ['contract-dispute-team', 'contract-dispute-team:lit-draft-complaint'],
  保证保险合同纠纷: ['contract-dispute-team', 'contract-dispute-team:lit-draft-complaint'],
  人身保险合同纠纷: ['contract-dispute-team', 'contract-dispute-team:lit-draft-complaint'],
  侵害商业秘密纠纷: ['contract-dispute-team', 'contract-dispute-team:lit-draft-complaint'],
  技术合同纠纷: ['contract-dispute-team', 'contract-dispute-team:lit-draft-complaint'],
  船舶碰撞损害责任纠纷: ['contract-dispute-team', 'contract-dispute-team:lit-draft-complaint'],
  海上通海水域人身损害责任纠纷: ['contract-dispute-team', 'contract-dispute-team:lit-draft-complaint'],
  海上通海水域货运代理合同纠纷: ['contract-dispute-team', 'contract-dispute-team:lit-draft-complaint'],
  环境污染民事公益诉讼: ['contract-dispute-team', 'contract-dispute-team:lit-draft-complaint'],
  生态破坏民事公益诉讼: ['contract-dispute-team', 'contract-dispute-team:lit-draft-complaint'],
  生态环境损害赔偿诉讼: ['contract-dispute-team', 'contract-dispute-team:lit-draft-complaint'],
}

test('every traditional card has a stable approved route', () => {
  for (const { name } of traditional.TRADITIONAL_DOC_TYPES) {
    const expected = NON_DEFAULT_TRADITIONAL_ROUTES[name]
      ?? (NO_SKILL_DOC_TYPES.has(name)
        ? ['legal-document', null]
        : ['legal-document', 'legal-document:lit-draft-complaint'])
    assert.equal(routing.expertIdFor(name), expected[0], name)
    assert.deepEqual(
      routing.skillIdsFor('traditional', name),
      expected[1] ? [expected[1]] : [],
      name,
    )
  }
})

test('every element case/subtype has a stable approved route', () => {
  let combinations = 0
  for (const { caseType, subTypes } of element.ELEMENT_CASE_TYPES) {
    for (const subType of subTypes) {
      const expected = NON_DEFAULT_ELEMENT_ROUTES[caseType]
        ?? ['legal-document', 'legal-document:lit-draft-complaint']
      assert.equal(routing.expertIdFor(null, 'element', { caseType, subType }), expected[0], `${caseType}/${subType}`)
      assert.deepEqual(
        routing.skillIdsFor('element', null, { caseType, subType }),
        [expected[1]],
        `${caseType}/${subType}`,
      )
      combinations += 1
    }
  }
  assert.equal(combinations, 77)
})

const NO_SKILL_DOC_TYPES = new Set(['自由起草', '法律意见书（民事）', '法律意见书（非诉）'])

test('all document cards and element cases resolve to a lead-visible package skill', async () => {
  const manifests = new Map(
    [...expertSkills].map(([expertId, skills]) => [expertId, new Set(skills.keys())]),
  )

  assert.equal(traditional.TRADITIONAL_DOC_TYPES.length, 45)
  assert.equal(Object.keys(templates.DOC_TEMPLATES).length, 44)
  assert.equal(element.ELEMENT_CASE_TYPES.length, 43)

  for (const { name } of traditional.TRADITIONAL_DOC_TYPES) {
    const expertId = routing.expertIdFor(name)
    const skillIds = routing.skillIdsFor('traditional', name)
    assert.ok(manifests.has(expertId), `${name}: missing expert ${expertId}`)
    for (const skillId of skillIds) {
      const [owner, skill] = skillId.split(':')
      assert.equal(owner, expertId, `${name}: skill owner mismatch`)
      assert.ok(manifests.get(owner)?.has(skill), `${name}: missing ${skillId}`)
      await assertSkillDeclaredByLead(owner, skill, name)
    }
  }

  for (const { caseType, subTypes } of element.ELEMENT_CASE_TYPES) {
    for (const subType of subTypes) {
      const pick = { caseType, subType }
      const expertId = routing.expertIdFor(null, 'element', pick)
      const skillIds = routing.skillIdsFor('element', null, pick)
      assert.ok(manifests.has(expertId), `${caseType}: missing expert ${expertId}`)
      for (const skillId of skillIds) {
        const [owner, skill] = skillId.split(':')
        assert.equal(owner, expertId, `${caseType}: skill owner mismatch`)
        assert.ok(manifests.get(owner)?.has(skill), `${caseType}: missing ${skillId}`)
        await assertSkillDeclaredByLead(owner, skill, `${caseType}/${subType}`)
      }
    }
  }
})
