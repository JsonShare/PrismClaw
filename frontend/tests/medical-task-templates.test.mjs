import assert from 'node:assert/strict'
import test from 'node:test'
import { build } from 'esbuild'

const entry = new URL('../subpackages/medical/src/lib/taskTemplates.ts', import.meta.url)
const result = await build({
  entryPoints: [entry.pathname],
  bundle: true,
  write: false,
  platform: 'node',
  format: 'esm',
})
const {
  DEFAULT_RECORD_SETTINGS,
  DEFAULT_TRANSLATION_SETTINGS,
  buildRecordTaskText,
  buildTranslationTaskText,
  loadRecordSettings,
  loadTranslationSettings,
  saveTranslationSettings,
  normalizeStoredRecordSettings,
  normalizeStoredTranslationSettings,
  resolveRecordDelivery,
} = await import(`data:text/javascript;base64,${Buffer.from(result.outputFiles[0].text).toString('base64')}`)

const handoffEntry = new URL('../src/domains/handoff.ts', import.meta.url)
const handoffResult = await build({
  entryPoints: [handoffEntry.pathname],
  bundle: true,
  write: false,
  platform: 'node',
  format: 'esm',
})
const {
  isHandoffContextCurrent,
  submitHandoff,
} = await import(`data:text/javascript;base64,${Buffer.from(handoffResult.outputFiles[0].text).toString('base64')}`)

const attachmentsEntry = new URL('../src/lib/chat/attachments.ts', import.meta.url)
const attachmentsResult = await build({
  entryPoints: [attachmentsEntry.pathname],
  bundle: true,
  write: false,
  platform: 'node',
  format: 'esm',
})
const { attachmentBlockReason, missingAttachmentIds } = await import(
  `data:text/javascript;base64,${Buffer.from(attachmentsResult.outputFiles[0].text).toString('base64')}`
)

const record = (kind, bodyText = '') => buildRecordTaskText({
  settings: DEFAULT_RECORD_SETTINGS,
  kind,
  fileNames: kind === 'file' ? ['出院记录.docx', '化验单.pdf'] : [],
  bodyText,
})
const translation = (kind, bodyText = '') => buildTranslationTaskText({
  settings: DEFAULT_TRANSLATION_SETTINGS,
  kind,
  fileNames: kind === 'file' ? ['研究摘要.pdf'] : [],
  bodyText,
})

test('病历文件模板包含来源、HTML 默认值、医学事实纪律和补充文本', () => {
  const text = record('file', '补充：病理尚未回报。')
  for (const expected of [
    '请整理我上传的病历资料。',
    '输入方式：文件',
    '出院记录.docx；化验单.pdf',
    '交付形式：全景病历 HTML',
    '不得补造诊断',
    '冲突与缺失',
    '【补充说明 / 粘贴内容】\n补充：病理尚未回报。',
  ]) assert.ok(text.includes(expected), expected)
  assert.ok(!text.includes('【原始病历文本】'))
})

test('病历文本模板包含原文且默认文字稿，不声称已上传', () => {
  const text = record('text', '3月2日门诊，胸片未见异常。')
  assert.ok(text.includes('输入方式：粘贴文本'))
  assert.ok(text.includes('交付形式：可核对文字稿'))
  assert.ok(text.includes('【原始病历文本】\n3月2日门诊，胸片未见异常。'))
  assert.ok(text.includes('不要把粘贴文本说成已经上传的文件'))
  assert.equal(resolveRecordDelivery(DEFAULT_RECORD_SETTINGS, 'text'), 'text')
})

test('翻译文件与文本模板保留语言、双语和数字核对要求', () => {
  const fileText = translation('file')
  assert.ok(fileText.includes('研究摘要.pdf'))
  assert.ok(fileText.includes('源语言：自动识别'))
  assert.ok(fileText.includes('目标语言：English（英语）'))
  assert.ok(fileText.includes('交付形式：双语对照'))
  assert.ok(fileText.includes('数字、单位、缩写、图表编号'))
  assert.ok(fileText.includes('原文与English（英语）双语对照'))
  const text = translation('text', '目的：验证方案。')
  assert.ok(text.includes('【原始文本】\n目的：验证方案。'))
  assert.ok(text.includes('不要把粘贴文本描述为已上传文件'))
})

test('仅译文与术语表设置改变最终交付指令', () => {
  const only = buildTranslationTaskText({
    settings: { ...DEFAULT_TRANSLATION_SETTINGS, delivery: 'translation' },
    kind: 'text', fileNames: [], bodyText: '摘要',
  })
  assert.ok(only.includes('只输出译文'))
  assert.ok(!only.includes('双语对照'))
  const glossary = buildTranslationTaskText({
    settings: { ...DEFAULT_TRANSLATION_SETTINGS, delivery: 'glossary' },
    kind: 'file', fileNames: ['a.pdf'], bodyText: '',
  })
  assert.ok(glossary.includes('在译文后附必要的术语对照'))
})

test('损坏或非法的本地设置回退默认值，空整理重点不会清空', () => {
  assert.deepEqual(normalizeStoredRecordSettings({ delivery: 'bad', focus: [], patient: 42 }), DEFAULT_RECORD_SETTINGS)
  assert.deepEqual(normalizeStoredTranslationSettings({ targetLang: '', delivery: 'bad' }), DEFAULT_TRANSLATION_SETTINGS)
  const oneFocus = normalizeStoredRecordSettings({ focus: ['metrics', 'bad'] })
  assert.deepEqual(oneFocus.focus, ['metrics'])
  assert.equal(normalizeStoredTranslationSettings({ sourceLang: 'bogus' }).sourceLang, 'auto')
  assert.equal(normalizeStoredTranslationSettings({ scene: 'bogus' }).scene, 'auto')
})

test('MDT 文件与文本模板只要求摘要，不再声称可同时选择 HTML', () => {
  const settings = { ...DEFAULT_RECORD_SETTINGS, delivery: 'mdt' }
  for (const kind of ['file', 'text']) {
    const text = buildRecordTaskText({
      settings, kind, fileNames: kind === 'file' ? ['a.pdf'] : [], bodyText: '病程记录',
    })
    assert.ok(text.includes('进展 / 风险 / 待核实项'))
    assert.ok(!text.includes('如同时选择 HTML'))
  }
})

test('附件上限按核心真实规则计算：10 个文件、4 张内联图，大图片降级', () => {
  const file = (name, type = 'application/pdf', size = 1) => ({
    name, type, size, lastModified: 1,
  })
  assert.equal(attachmentBlockReason(Array.from({ length: 10 }, (_, i) => file(`f${i}.pdf`))), null)
  assert.ok(attachmentBlockReason(Array.from({ length: 11 }, (_, i) => file(`f${i}.pdf`))))
  assert.equal(attachmentBlockReason(Array.from({ length: 4 }, (_, i) => file(`i${i}.png`, 'image/png'))), null)
  assert.ok(attachmentBlockReason(Array.from({ length: 5 }, (_, i) => file(`i${i}.png`, 'image/png'))))
  const largeImages = Array.from(
    { length: 5 },
    (_, i) => file(`large${i}.png`, 'image/png', 5 * 1024 * 1024 + 1),
  )
  assert.equal(attachmentBlockReason(largeImages), null)
  const duplicates = Array.from({ length: 11 }, () => file('same.pdf'))
  assert.equal(attachmentBlockReason(duplicates), null)
})

test('submitHandoff 在没有消费者前也拒绝超限附件', () => {
  const files = Array.from({ length: 11 }, (_, i) => new File(['x'], `f${i}.pdf`, {
    type: 'application/pdf', lastModified: i + 1,
  }))
  const result = submitHandoff({ domainKey: 'medical', text: '整理资料', files })
  assert.equal(result.accepted, false)
  assert.match(result.reason, /最多 10 个文件/)
})

test('自动发送前能发现未被接收的附件，同时认可原有待发区和成功加入项', () => {
  const files = [
    new File(['a'], 'a.pdf', { type: 'application/pdf', lastModified: 1 }),
    new File(['b'], 'b.pdf', { type: 'application/pdf', lastModified: 2 }),
  ]
  const id = (file) => `${file.name}:${file.size}:${file.lastModified}`
  assert.deepEqual(missingAttachmentIds(files, new Set(), new Set([id(files[0])])), [id(files[1])])
  assert.deepEqual(missingAttachmentIds(files, new Set([id(files[0]), id(files[1])]), new Set()), [])
})

test('交接上下文覆盖切页、重复点击、切工作区和切会话', () => {
  const initial = {
    activeSection: 'domain:medical',
    activeWorkspaceId: 'ws1',
    activeConvId: 'conv1',
    domainKey: 'medical',
    domainPage: 'record',
    domainNavNonce: 3,
  }
  assert.equal(isHandoffContextCurrent(initial, { ...initial }), true)
  for (const patch of [
    { activeSection: 'chat' },
    { activeWorkspaceId: 'ws2' },
    { activeConvId: 'conv2' },
    { domainPage: 'translate' },
    { domainNavNonce: 4 },
  ]) assert.equal(isHandoffContextCurrent(initial, { ...initial, ...patch }), false)
})

test('设置加载只恢复枚举选项并擦除旧版本自由文本', () => {
  const values = new Map()
  globalThis.localStorage = {
    getItem: (key) => values.get(key) ?? null,
    setItem: (key, value) => values.set(key, value),
  }
  values.set('prismclaw.medical.record.task_settings.v1', JSON.stringify({
    delivery: 'mdt', focus: ['timeline'], patient: '患者张三', scope: '全部病历',
    timeRange: '2026', special: '隐私补充',
  }))
  values.set('prismclaw.medical.translation.task_settings.v1', JSON.stringify({
    sourceLang: 'auto', targetLang: 'English', scene: 'paper', delivery: 'glossary',
    scope: '第二章', specialty: '肿瘤', special: '内部术语',
  }))
  const record = loadRecordSettings()
  const translation = loadTranslationSettings()
  assert.equal(record.patient, '')
  assert.equal(record.scope, '')
  assert.equal(record.timeRange, '')
  assert.equal(record.special, '')
  assert.equal(record.delivery, 'mdt')
  assert.equal(translation.scope, '')
  assert.equal(translation.specialty, '')
  assert.equal(translation.special, '')
  assert.equal(translation.scene, 'paper')
  assert.deepEqual(JSON.parse(values.get('prismclaw.medical.record.task_settings.v1')), {
    delivery: 'mdt', focus: ['timeline'],
  })
  assert.deepEqual(JSON.parse(values.get('prismclaw.medical.translation.task_settings.v1')), {
    sourceLang: 'auto', targetLang: 'English', scene: 'paper', delivery: 'glossary',
  })
  saveTranslationSettings({ ...DEFAULT_TRANSLATION_SETTINGS, targetLang: '用户误填的隐私文本' })
  assert.equal(
    JSON.parse(values.get('prismclaw.medical.translation.task_settings.v1')).targetLang,
    undefined,
  )
  assert.equal(normalizeStoredTranslationSettings({ targetLang: '自定义语种' }).targetLang, 'English')
  delete globalThis.localStorage
})
