/** 医学工作台的任务设置与四类发送模板。只持久化选项，不保存自由文本、正文或附件。 */

export type InputKind = 'file' | 'text'

export const MAX_BODY_CHARS = 200_000

export type RecordDelivery = 'auto' | 'html' | 'text' | 'mdt'
export type RecordFocus = 'timeline' | 'metrics' | 'medications' | 'conflicts'
export type TranslationDelivery = 'bilingual' | 'translation' | 'glossary'

export interface RecordSettings {
  delivery: RecordDelivery
  focus: RecordFocus[]
  patient: string
  scope: string
  timeRange: string
  special: string
}

export interface TranslationSettings {
  sourceLang: string
  targetLang: string
  scene: string
  delivery: TranslationDelivery
  scope: string
  specialty: string
  special: string
}

export const RECORD_FOCUS_OPTIONS: Array<{ value: RecordFocus; label: string }> = [
  { value: 'timeline', label: '病程时间轴' },
  { value: 'metrics', label: '指标趋势' },
  { value: 'medications', label: '用药情况' },
  { value: 'conflicts', label: '冲突与缺失' },
]

export const DEFAULT_RECORD_SETTINGS: RecordSettings = {
  delivery: 'auto',
  focus: RECORD_FOCUS_OPTIONS.map((option) => option.value),
  patient: '',
  scope: '',
  timeRange: '',
  special: '',
}

export const DEFAULT_TRANSLATION_SETTINGS: TranslationSettings = {
  sourceLang: 'auto',
  targetLang: 'English',
  scene: 'auto',
  delivery: 'bilingual',
  scope: '',
  specialty: '',
  special: '',
}

const RECORD_DELIVERIES = new Set<RecordDelivery>(['auto', 'html', 'text', 'mdt'])
const RECORD_FOCI = new Set<RecordFocus>(RECORD_FOCUS_OPTIONS.map((option) => option.value))
const TRANSLATION_DELIVERIES = new Set<TranslationDelivery>([
  'bilingual', 'translation', 'glossary',
])

export const LANGUAGE_OPTIONS = [
  { value: 'auto', label: '自动识别' },
  { value: '中文', label: '中文' },
  { value: 'English', label: 'English（英语）' },
  { value: '日本語', label: '日本語（日语）' },
  { value: '한국어', label: '한국어（韩语）' },
  { value: 'Deutsch', label: 'Deutsch（德语）' },
  { value: 'Français', label: 'Français（法语）' },
  { value: 'Español', label: 'Español（西班牙语）' },
  { value: 'Русский', label: 'Русский（俄语）' },
]

export const TRANSLATION_SCENES = [
  { value: 'auto', label: '自动判断' },
  { value: 'paper', label: '论文摘要' },
  { value: 'guideline', label: '临床指南' },
  { value: 'patient', label: '患者材料' },
  { value: 'ifu', label: '药品或器械说明' },
  { value: 'general', label: '通用医学' },
]

function objectValue(raw: unknown): Record<string, unknown> {
  return raw && typeof raw === 'object' && !Array.isArray(raw)
    ? raw as Record<string, unknown>
    : {}
}

function singleLineText(raw: unknown, maxLength: number): string {
  return typeof raw === 'string' ? raw.trim().replace(/\s+/g, ' ').slice(0, maxLength) : ''
}

export function normalizeStoredRecordSettings(raw: unknown): RecordSettings {
  const value = objectValue(raw)
  const delivery = RECORD_DELIVERIES.has(value.delivery as RecordDelivery)
    ? value.delivery as RecordDelivery
    : 'auto'
  const storedFocus = Array.isArray(value.focus)
    ? value.focus.filter((item): item is RecordFocus => RECORD_FOCI.has(item as RecordFocus))
    : []
  return {
    delivery,
    focus: storedFocus.length > 0 ? [...new Set(storedFocus)] : [...DEFAULT_RECORD_SETTINGS.focus],
    // 自由文本只属于当前页面会话；即使旧版本写过，也不重新加载。
    patient: '',
    scope: '',
    timeRange: '',
    special: '',
  }
}

export function normalizeStoredTranslationSettings(raw: unknown): TranslationSettings {
  const value = objectValue(raw)
  const sourceLang = singleLineText(value.sourceLang, 40)
  const scene = singleLineText(value.scene, 40)
  return {
    sourceLang: isKnownLanguage(sourceLang) ? sourceLang : 'auto',
    targetLang: (() => {
      const target = singleLineText(value.targetLang, 40)
      return isKnownLanguage(target) && target !== 'auto' ? target : 'English'
    })(),
    scene: TRANSLATION_SCENES.some((option) => option.value === scene) ? scene : 'auto',
    delivery: TRANSLATION_DELIVERIES.has(value.delivery as TranslationDelivery)
      ? value.delivery as TranslationDelivery
      : 'bilingual',
    scope: '',
    specialty: '',
    special: '',
  }
}

function loadSettings<T>(key: string, normalize: (raw: unknown) => T): T {
  try {
    const raw = globalThis.localStorage?.getItem(key)
    return normalize(raw ? JSON.parse(raw) : null)
  } catch {
    return normalize(null)
  }
}

const RECORD_OPTION_KEYS = ['delivery', 'focus'] as const
const isKnownLanguage = (value: string): boolean =>
  LANGUAGE_OPTIONS.some((option) => option.value === value)

/** 自定义目标语言可能是任意自由文本，只在当前页面保留，不写入 localStorage。 */
function persistableTranslationOptions(value: TranslationSettings): Record<string, unknown> {
  return {
    sourceLang: value.sourceLang,
    ...(isKnownLanguage(value.targetLang) && value.targetLang !== 'auto'
      ? { targetLang: value.targetLang }
      : {}),
    scene: value.scene,
    delivery: value.delivery,
  }
}

function saveSettings<T extends object>(key: string, value: T, optionKeys: readonly (keyof T & string)[]): void {
  try {
    const options = Object.fromEntries(optionKeys.map((name) => [name, value[name]]))
    globalThis.localStorage?.setItem(key, JSON.stringify(options))
  } catch {
    // 隐私模式或存储已满时，当前页面内的设置仍然有效。
  }
}

const RECORD_KEY = 'prismclaw.medical.record.task_settings.v1'
const TRANSLATION_KEY = 'prismclaw.medical.translation.task_settings.v1'

export function loadRecordSettings(): RecordSettings {
  const settings = loadSettings(RECORD_KEY, normalizeStoredRecordSettings)
  // 用白名单重写旧版本可能保存的患者称呼、范围和特殊要求。
  saveRecordSettings(settings)
  return settings
}
export const saveRecordSettings = (value: RecordSettings): void =>
  saveSettings(RECORD_KEY, value, RECORD_OPTION_KEYS)
export function loadTranslationSettings(): TranslationSettings {
  const settings = loadSettings(TRANSLATION_KEY, normalizeStoredTranslationSettings)
  saveTranslationSettings(settings)
  return settings
}
export function saveTranslationSettings(value: TranslationSettings): void {
  try {
    globalThis.localStorage?.setItem(
      TRANSLATION_KEY,
      JSON.stringify(persistableTranslationOptions(value)),
    )
  } catch {
    // 隐私模式或存储已满时，当前页面内的设置仍然有效。
  }
}

export function resolveRecordDelivery(settings: RecordSettings, kind: InputKind): Exclude<RecordDelivery, 'auto'> {
  if (settings.delivery !== 'auto') return settings.delivery
  return kind === 'file' ? 'html' : 'text'
}

const RECORD_DELIVERY_LABELS: Record<Exclude<RecordDelivery, 'auto'>, string> = {
  html: '全景病历 HTML',
  text: '可核对文字稿',
  mdt: 'MDT 摘要',
}

const TRANSLATION_DELIVERY_LABELS: Record<TranslationDelivery, string> = {
  bilingual: '双语对照',
  translation: '仅译文',
  glossary: '译文加术语表',
}

export function recordSummary(settings: RecordSettings, kind: InputKind): string {
  return `${RECORD_DELIVERY_LABELS[resolveRecordDelivery(settings, kind)]} · ${
    settings.focus.length === RECORD_FOCUS_OPTIONS.length
      ? '全病程'
      : settings.focus.map((item) => RECORD_FOCUS_OPTIONS.find((option) => option.value === item)?.label).filter(Boolean).join('、')
  }`
}

export function translationSummary(settings: TranslationSettings): string {
  const targetValue = settings.targetLang.trim()
  const target = LANGUAGE_OPTIONS.find((option) => option.value === targetValue)?.label
    ?? targetValue
  return `${target || '未设置目标语言'} · ${TRANSLATION_DELIVERY_LABELS[settings.delivery]}`
}

export interface TaskTextInput<TSettings> {
  settings: TSettings
  kind: InputKind
  fileNames: string[]
  bodyText: string
}

export function buildRecordTaskText({
  settings, kind, fileNames, bodyText,
}: TaskTextInput<RecordSettings>): string {
  const isFile = kind === 'file'
  const delivery = resolveRecordDelivery(settings, kind)
  const focus = settings.focus
    .map((item) => RECORD_FOCUS_OPTIONS.find((option) => option.value === item)?.label)
    .filter(Boolean)
    .join('、') || '全病程'
  const lines = [
    isFile ? '请整理我上传的病历资料。' : '请整理我在下方粘贴的病历文本。',
    '',
    '【任务设置】',
    '任务类型：全景病历整理',
    `输入方式：${isFile ? '文件' : '粘贴文本'}`,
    `来源名称：${fileNames.length > 0 ? fileNames.join('；') : isFile ? '未提供文件名' : '粘贴病历文本'}`,
    `资料范围：${settings.scope || (isFile ? '全部文件' : '全部记录')}`,
    `时间范围：${settings.timeRange || '全部就诊记录'}`,
    ...(settings.delivery === 'mdt' ? ['MDT 内容结构：按“进展 / 风险 / 待核实项”组织'] : []),
    `交付形式：${RECORD_DELIVERY_LABELS[delivery]}`,
    `整理重点：${settings.focus.length === RECORD_FOCUS_OPTIONS.length ? `全病程（${focus}）` : focus}`,
    `患者称呼：${settings.patient || '使用资料中的身份；无法确认时不推测'}`,
    `特殊要求：${settings.special || '无'}`,
    '',
    '【整理要求】',
    '1. 只依据我提供的资料整理，不得补造诊断、检查结果、数值、用药、就诊日期或随访事件。',
    '2. 每项关键事实尽量保留来源文件、日期、报告类型或页码；无法确认的内容标注“待确认”。',
    '3. 不同资料中的日期、诊断、数值或用药说法不一致时，单独列出冲突及各自出处，不要自行合并。',
    '4. 未提供的检查、用药、病理或随访信息列入“缺失资料”，不得视为已经确认无异常。',
    '5. 异常指标、危急值及需要医生优先复核的内容单独提示，但不替代医生诊断。',
    '6. 不根据文件名猜测患者姓名、性别、年龄、诊断或病情。',
  ]
  if (!isFile) {
    lines.push(
      '',
      '【原始病历文本】',
      bodyText.trim(),
      '',
      '【交付要求】',
      delivery === 'html'
        ? '按所选 HTML 形式生成可下载、可直接打开的单文件病历页；只有明确选择 HTML 时才生成网页。'
        : delivery === 'mdt'
        ? '按“进展 / 风险 / 待核实项”输出 MDT 摘要，不补造分期、病灶或治疗结论。'
        : '按“健康概览、病程时间轴、指标趋势”输出可核对文字稿；用药、冲突与缺失单独列清，不补造。',
      '不要把粘贴文本说成已经上传的文件；如文本存在乱码、省略或无法识别的内容，请明确指出，不要用示例病历代替。',
    )
  } else {
    lines.push(
      '',
      '【交付要求】',
      delivery === 'mdt'
        ? '按“进展 / 风险 / 待核实项”输出 MDT 摘要，不生成 HTML 病历页，不补造分期、病灶或治疗结论。'
        : '按所选交付形式输出。选择 HTML 时，生成可下载、可直接打开的单文件病历页；选择文字稿时，按“健康概览、病程时间轴、指标趋势”组织，用药、冲突与缺失单独列清。',
      '如文件无法读取或关键内容缺失，请明确指出具体文件、页码或解析失败原因，不要用示例病历代替。',
    )
    if (bodyText.trim()) {
      lines.push('', '【补充说明 / 粘贴内容】', bodyText.trim())
    }
  }
  return lines.join('\n')
}

export function buildTranslationTaskText({
  settings, kind, fileNames, bodyText,
}: TaskTextInput<TranslationSettings>): string {
  const isFile = kind === 'file'
  const source = LANGUAGE_OPTIONS.find((option) => option.value === settings.sourceLang)?.label
    ?? settings.sourceLang
  const targetValue = settings.targetLang.trim()
  const target = LANGUAGE_OPTIONS.find((option) => option.value === targetValue)?.label
    || targetValue
    || '未填写'
  const scene = TRANSLATION_SCENES.find((option) => option.value === settings.scene)?.label
    ?? settings.scene
  const delivery = TRANSLATION_DELIVERY_LABELS[settings.delivery]
  const lines = [
    isFile ? '请翻译我上传的医学资料。' : '请翻译我在下方粘贴的医学文本。',
    '',
    '【任务设置】',
    `输入方式：${isFile ? '文件' : '粘贴文本'}`,
    `来源名称：${fileNames.length > 0 ? fileNames.join('；') : isFile ? '未提供文件名' : '粘贴医学文本'}`,
    `源语言：${source}`,
    `目标语言：${target}`,
    `内容场景：${scene}`,
    `交付形式：${delivery}`,
    `翻译范围：${settings.scope || (isFile ? '全部内容' : '全部文本')}`,
    `专业方向：${settings.specialty || '自动判断'}`,
    `特殊要求：${settings.special || '无'}`,
    '',
    '【翻译要求】',
    '1. 忠实保留原文的医学含义、逻辑关系、数字、单位、缩写、图表编号、参考文献和不确定性语气。',
    '2. 统一医学术语；首次出现的关键缩写可保留原文并附必要说明，不得擅自改变缩写含义。',
    '3. 不补写原文没有的结论、剂量、适应证、研究结果或临床建议。',
    '4. 对扫描件、乱码、低置信 OCR、歧义术语或无法确认的数字保留标记，并列入“待医生确认”。',
    '5. 图表、图注、表格和参考文献按原文顺序处理；不要因当前文件未包含交叉引用内容而删除编号。',
    '6. 患者材料应在准确的前提下使用目标读者容易理解的表达，但不得弱化风险、禁忌、剂量或就医提醒。',
  ]
  if (!isFile) {
    lines.push('', '【原始文本】', bodyText.trim())
  }
  lines.push(
    '',
    '【交付要求】',
    settings.delivery === 'translation'
      ? '只输出译文，不额外添加前言、术语表、核对清单或健康建议。'
      : settings.delivery === 'glossary'
        ? '输出译稿，并在译文后附必要的术语对照。'
        : `按原段落、表格和图注顺序提供${settings.sourceLang === 'auto' ? '原文' : source}与${target}双语对照，保留原有标题与结构。`,
    isFile
      ? '输出可继续编辑的译稿；如遇无法读取的文件、页码或表格，请明确指出，不要猜测翻译缺失内容。'
      : '不要把粘贴文本描述为已上传文件，也不要声称读取了文本之外的附件、参考文献或图表。',
  )
  if (isFile && bodyText.trim()) {
    lines.push('', '【补充说明 / 粘贴内容】', bodyText.trim())
  }
  return lines.join('\n')
}
