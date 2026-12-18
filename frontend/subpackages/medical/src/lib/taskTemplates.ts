/** 病历与翻译的内置任务文本；不提供用户配置，也不持久化正文或附件。 */

import { directionInstruction, type Direction } from '../data/directions'

export type InputKind = 'file' | 'text'

export const MAX_BODY_CHARS = 200_000

export interface TaskTextInput {
  kind: InputKind
  fileNames: string[]
  bodyText: string
}

export function buildRecordTaskText({ kind, fileNames, bodyText }: TaskTextInput): string {
  const isFile = kind === 'file'
  const lines = [
    isFile ? '请整理我上传的病历资料。' : '请整理我在下方粘贴的病历文本。',
    '',
    '【任务要求】',
    '任务类型：全景病历整理',
    `输入方式：${isFile ? '文件' : '粘贴文本'}`,
    `来源名称：${fileNames.length > 0 ? fileNames.join('；') : isFile ? '未提供文件名' : '粘贴病历文本'}`,
    isFile ? '资料范围：全部文件' : '资料范围：全部记录',
    '时间范围：全部就诊记录',
    `交付形式：${isFile ? '全景病历 HTML' : '可核对文字稿'}`,
    '整理重点：全病程（病程时间轴、指标趋势、用药情况、冲突与缺失）',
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
      '按“健康概览、病程时间轴、指标趋势”输出可核对文字稿；用药、冲突与缺失单独列清，不生成 HTML 病历页。',
      '不要把粘贴文本说成已经上传的文件；如文本存在乱码、省略或无法识别的内容，请明确指出，不要用示例病历代替。',
    )
  } else {
    lines.push(
      '',
      '【交付要求】',
      '生成可下载、可直接打开的单文件全景病历 HTML，包含健康概览、病程时间轴、指标趋势、冲突与缺失，并保留事实来源。',
      '如文件无法读取或关键内容缺失，请明确指出具体文件、页码或解析失败原因，不要用示例病历代替。',
    )
    if (bodyText.trim()) {
      lines.push('', '【补充说明 / 粘贴内容】', bodyText.trim())
    }
  }
  return lines.join('\n')
}

export function buildTranslationTaskText(
  { kind, fileNames, bodyText }: TaskTextInput,
  direction: Direction,
): string {
  const isFile = kind === 'file'
  const [, target] = direction.split(' → ')
  const lines = [
    directionInstruction(direction),
    isFile ? '请翻译我上传的医学资料。' : '请翻译我在下方粘贴的医学文本。',
    '',
    '【任务要求】',
    `输入方式：${isFile ? '文件' : '粘贴文本'}`,
    `来源名称：${fileNames.length > 0 ? fileNames.join('；') : isFile ? '未提供文件名' : '粘贴医学文本'}`,
    `目标语言：${target}`,
    '交付形式：分段双语对照（保留原文与译文）+ 完整译文全文',
    isFile ? '翻译范围：全部内容' : '翻译范围：全部文本',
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
    '按原段落、表格和图注顺序提供原文与译文对照，保留原有标题与结构，便于逐段核对。',
    '在全部对照之后另起“完整译文全文”章节，按原文顺序连续给出全部译文（仅目标语言，不夹带原文，不重复“原文 / Translation”逐段标签），供整体复制使用；全文须与上方各段译文逐字一致，不得漏段、重排或改写。',
    isFile
      ? '输出可继续编辑的译稿；如遇无法读取的文件、页码或表格，请明确指出，不要猜测翻译缺失内容。'
      : '不要把粘贴文本描述为已上传文件，也不要声称读取了文本之外的附件、参考文献或图表。',
  )
  if (isFile && bodyText.trim()) {
    lines.push('', '【补充说明 / 粘贴内容】', bodyText.trim())
  }
  return lines.join('\n')
}
