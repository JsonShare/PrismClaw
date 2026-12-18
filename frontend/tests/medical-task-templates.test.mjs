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
  buildRecordTaskText,
  buildTranslationTaskText,
} = await import(`data:text/javascript;base64,${Buffer.from(result.outputFiles[0].text).toString('base64')}`)

const directionsEntry = new URL('../subpackages/medical/src/data/directions.ts', import.meta.url)
const directionsResult = await build({
  entryPoints: [directionsEntry.pathname],
  bundle: true,
  write: false,
  platform: 'node',
  format: 'esm',
})
const { DIRECTIONS } = await import(
  `data:text/javascript;base64,${Buffer.from(directionsResult.outputFiles[0].text).toString('base64')}`
)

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
  kind,
  fileNames: kind === 'file' ? ['出院记录.docx', '化验单.pdf'] : [],
  bodyText,
})
const translation = (kind, bodyText = '', direction = '中文 → English') => buildTranslationTaskText({
  kind,
  fileNames: kind === 'file' ? ['研究摘要.pdf'] : [],
  bodyText,
}, direction)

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
  assert.ok(text.includes('资料范围：全部记录'))
  assert.ok(text.includes('全病程（病程时间轴、指标趋势、用药情况、冲突与缺失）'))
})

test('翻译文件与文本模板保留方向、双语对照、完整译文全文和数字核对要求', () => {
  const fileText = translation('file')
  assert.ok(fileText.startsWith('中文翻译成English：'))
  assert.ok(fileText.includes('研究摘要.pdf'))
  assert.ok(fileText.includes('目标语言：English'))
  assert.ok(fileText.includes('交付形式：分段双语对照（保留原文与译文）+ 完整译文全文'))
  assert.ok(fileText.includes('数字、单位、缩写、图表编号'))
  assert.ok(fileText.includes('原文与译文对照，保留原有标题与结构，便于逐段核对'))
  assert.ok(fileText.includes('另起“完整译文全文”章节'))
  assert.ok(fileText.includes('全文须与上方各段译文逐字一致'))
  const text = translation('text', '目的：验证方案。')
  assert.ok(text.includes('【原始文本】\n目的：验证方案。'))
  assert.ok(text.includes('不要把粘贴文本描述为已上传文件'))
  assert.ok(text.includes('另起“完整译文全文”章节'))
})

test('四个翻译方向生成对应指令，且不再读取任何任务设置', () => {
  const expected = {
    '中文 → English': '中文翻译成English：',
    'English → 中文': 'English翻译成中文：',
    '自动识别 → English': '翻译成English：',
    '自动识别 → 中文': '翻译成中文：',
  }
  assert.deepEqual(DIRECTIONS, Object.keys(expected))
  for (const [direction, prefix] of Object.entries(expected)) {
    const text = translation('text', '原文', direction)
    assert.ok(text.startsWith(prefix), `${direction}: ${text.slice(0, 40)}`)
    assert.ok(!text.includes('【任务设置】'))
  }
  const recordText = record('file')
  assert.ok(!recordText.includes('【任务设置】'))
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
