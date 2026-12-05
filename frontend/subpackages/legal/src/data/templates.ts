/**
 * 文书起草前置模板。
 *
 * 保持原来的自然语言句式：一句完整的话里嵌入短填空块，只补全起草所需信息；
 * 不展示法律模板文件名、不写额外约束，也不把输入区改成字段清单。
 * 段落之间用单换行分隔，由 CSS 的 pre-wrap 显示；不额外空一整行。
 */
interface SlotSpec {
  /** 占位提示（视觉层），同时作为无障碍标签 */
  label: string
  /** 长文本：多行输入 */
  long?: boolean
  /** 关键要素：为空时发送前阻断 */
  required?: boolean
}

type TemplatePart = string | SlotSpec

export interface DocTemplate {
  docType: string
  parts: TemplatePart[]
}

const BREAK = '\n'
const DEFAULT_TEXT_MAX = 60
const DEFAULT_LONG_MAX = 800

/** 所有补全槽位都按必填处理，避免信息不足仍进入起草。 */
const slot = (label: string, long = false): SlotSpec => ({ label, long, required: true })

/** 正文组装与校验共用的槽位元数据（由 `parts` 下标推导 id） */
export interface SlotMeta {
  id: string
  label: string
  long: boolean
  required: boolean
  maxLength: number
}

export function templateSlots(template: DocTemplate): SlotMeta[] {
  const slots: SlotMeta[] = []
  template.parts.forEach((part, index) => {
    if (typeof part === 'string') return
    slots.push({
      id: `s${index}`,
      label: part.label,
      long: part.long ?? false,
      required: part.required ?? false,
      maxLength: part.long ? DEFAULT_LONG_MAX : DEFAULT_TEXT_MAX,
    })
  })
  return slots
}

type ExpandedPart =
  | { kind: 'text'; text: string }
  | { kind: 'slot'; slot: SlotMeta }

export function expandTemplate(template: DocTemplate): ExpandedPart[] {
  const slots = templateSlots(template)
  let cursor = 0
  return template.parts.map((part): ExpandedPart => {
    if (typeof part === 'string') return { kind: 'text', text: part }
    const current = slots[cursor]
    cursor += 1
    return { kind: 'slot', slot: current }
  })
}

const t = (docType: string, parts: TemplatePart[]): DocTemplate => ({ docType, parts })

export const DOC_TEMPLATES: Record<string, DocTemplate> = Object.fromEntries(
  [
    t('民事起诉状', [
      '我是', slot('姓名或名称'), '，身份信息是', slot('身份信息', true), '。',
      BREAK,
      '现起诉被告', slot('姓名或名称'), '，被告信息是', slot('被告信息', true), '。',
      BREAK,
      '本案的案件背景是：', slot('请介绍案件背景', true), '，诉讼请求是：', slot('请列举诉讼请求', true), '。',
      BREAK,
      '事实与理由、证据及依据是：', slot('事实理由与证据', true), '，受理法院是', slot('受理法院全称'), '，落款日期是', slot('日期'), '。',
      BREAK,
      '请基于上述信息，起草一份民事起诉状。',
    ]),

    t('民事答辩状（一审）', [
      '我是被告', slot('姓名或名称'), '，身份信息是', slot('身份信息', true), '。',
      BREAK,
      '因', slot('请介绍案件背景', true), '被起诉，原告是', slot('原告姓名或名称'), '，案由及案号为', slot('案由及案号'), '。',
      BREAK,
      '我的答辩意见是：', slot('请阐述答辩意见', true), '，事实与法律依据是：', slot('事实与法律依据', true), '。',
      BREAK,
      '受理法院是', slot('受理法院全称'), '，相关证据有', slot('证据名称', true), '。',
      BREAK,
      '请结合上传的起诉状等文件，起草一份民事答辩状。',
    ]),

    t('民事代理词（一审）', [
      '我是', slot('请说明立场', true), '的代理人，代理方是', slot('当事人姓名或名称'), '，对方是', slot('对方当事人'), '。',
      BREAK,
      '本案的基本事实是：', slot('请说明案件基本事实', true), '，案由是', slot('案由'), '。',
      BREAK,
      '我方的核心代理观点是：', slot('请说明核心观点', true), '，事实与法律依据是：', slot('事实与法律依据', true), '。',
      BREAK,
      '受理法院是', slot('受理法院全称'), '，证据有', slot('证据名称', true), '。',
      BREAK,
      '请基于上述信息起草一份民事代理词（一审）。',
    ]),

    t('民事反诉状', [
      '我是本诉被告', slot('姓名或名称'), '，身份信息是', slot('身份信息', true), '。',
      BREAK,
      '现反诉本诉原告', slot('姓名或名称'), '，原告信息是', slot('原告信息', true), '。',
      BREAK,
      '本案的案件背景是：', slot('请介绍案件背景', true), '，反诉请求是：', slot('请列举诉讼请求', true), '。',
      BREAK,
      '反诉事实、牵连关系与法律依据是：', slot('事实理由与依据', true), '，受理法院是', slot('受理法院全称'), '。',
      BREAK,
      '请结合上传的起诉状等文件，起草一份民事反诉状。',
    ]),

    t('行政起诉状', [
      '我是', slot('姓名或名称'), '，身份信息是', slot('身份信息', true), '。',
      BREAK,
      '现起诉被告', slot('行政机关全称'), '，机关信息是', slot('机关信息', true), '。',
      BREAK,
      '本案的案件背景是：', slot('请介绍案件背景', true), '，被诉行政行为是：', slot('请描述具体行政行为', true), '，受损权益是：', slot('请说明受损权益', true), '。',
      BREAK,
      '诉讼请求是：', slot('请列举诉讼请求', true), '，事实与法律依据是：', slot('事实与法律依据', true), '。',
      BREAK,
      '受理法院是', slot('受理法院全称'), '，证据有', slot('证据名称', true), '。',
      BREAK,
      '请基于上述信息，起草一份行政起诉状。',
    ]),

    t('行政复议申请书', [
      '我是申请人', slot('姓名或名称'), '，身份信息是', slot('身份信息', true), '。',
      BREAK,
      '现就被申请人', slot('行政机关全称'), '做出的', slot('具体行政行为', true), '申请复议。',
      BREAK,
      '本案的案件背景是：', slot('请介绍案件背景', true), '，复议请求是：', slot('请列举具体请求', true), '。',
      BREAK,
      '事实、程序、法律适用与受损权益是：', slot('事实理由与依据', true), '，证据有', slot('证据名称', true), '。',
      BREAK,
      '复议机关是', slot('复议机关全称'), '，申请日期是', slot('日期'), '。',
      BREAK,
      '请基于上述信息，起草一份行政复议申请书。',
    ]),

    t('刑事自诉状', [
      '我是自诉人', slot('姓名或名称'), '，身份信息是', slot('身份信息', true), '。',
      BREAK,
      '现指控', slot('被告人姓名'), '，被告人信息是', slot('被告人信息', true), '，指控罪名是：', slot('具体罪名'), '。',
      BREAK,
      '犯罪事实是：', slot('请简述犯罪事实', true), '，自诉案件范围及依据是：', slot('自诉依据', true), '。',
      BREAK,
      '掌握证据有：', slot('请列举相关证据', true), '，诉讼请求是：', slot('请列举诉讼请求', true), '。',
      BREAK,
      '受理法院是', slot('受理法院全称'), '，落款日期是', slot('日期'), '。',
      BREAK,
      '请据此起草一份刑事自诉状。',
    ]),

    t('管辖权异议申请书', [
      '我是被告', slot('姓名或名称'), '，身份信息是', slot('身份信息', true), '。',
      BREAK,
      '因', slot('请介绍案件背景', true), '被起诉，原受理法院是', slot('原受理法院全称'), '，案号是', slot('案号'), '。',
      BREAK,
      '我认为该院对本案没有管辖权，理由是：', slot('请说明异议理由', true), '。',
      BREAK,
      '申请将本案移送', slot('拟移送法院全称'), '管辖，依据是：', slot('移送依据', true), '。',
      BREAK,
      '请据此起草一份管辖权异议申请书。',
    ]),

    t('延期举证申请书', [
      '我是', slot('主体信息', true), '，对方当事人是', slot('对方当事人'), '，案由是', slot('案由'), '。',
      BREAK,
      '本案的案件背景：', slot('请介绍案件背景', true), '，案号及原举证期限是', slot('案号及举证期限'), '。',
      BREAK,
      '现因', slot('延期原因', true), '，需要申请延期至', slot('申请延至日期'), '。',
      BREAK,
      '拟补充证据及待证事实是：', slot('证据及待证事实', true), '，受理法院是', slot('受理法院全称'), '。',
      BREAK,
      '请结合以上信息和上传的文件生成一份延期举证申请书。',
    ]),

    t('证据清单', [
      '我是', slot('主体信息', true), '，对方当事人是', slot('对方当事人'), '，案由是', slot('案由'), '。',
      BREAK,
      '本案的案件背景是：', slot('请介绍案件背景', true), '，我希望证明：', slot('证明目的', true), '。',
      BREAK,
      '现有证据名称、来源及证明事项是：', slot('证据信息', true), '，受理法院是', slot('受理法院全称'), '。',
      BREAK,
      '请基于以上信息及附件，梳理一份证据清单。',
    ]),

    t('民事答辩状（二审）', [
      '我是被上诉人', slot('姓名或名称'), '，身份信息是', slot('身份信息', true), '。',
      BREAK,
      '一审经过是：', slot('请介绍一审案件背景', true), '，原审案号是', slot('原审案号'), '。',
      BREAK,
      '现上诉人不服裁判结果，以', slot('请阐述上诉理由', true), '提起上诉。',
      BREAK,
      '我的答辩意见是：', slot('答辩意见', true), '，事实与法律依据是：', slot('事实与法律依据', true), '。',
      BREAK,
      '请结合上传的一审判决书、上诉状等文件，起草一份民事答辩状（二审）。',
    ]),

    t('民事上诉状', [
      '我是', slot('主体信息', true), '，原审对方是', slot('原审对方'), '。',
      BREAK,
      '因不服', slot('原审法院及案号'), '作出的判决决定上诉。',
      BREAK,
      '上诉请求是：', slot('请列明上诉请求', true), '，上诉理由是：', slot('请阐述上诉理由', true), '。',
      BREAK,
      '一审认定及争议焦点是：', slot('一审认定及焦点', true), '，新证据有', slot('证据名称', true), '。',
      BREAK,
      '请结合上传的一审判决书等文件，帮我撰写一份民事上诉状。',
    ]),

    t('民事代理词（二审）', [
      '我是', slot('请说明立场', true), '的代理人，代理方是', slot('当事人姓名或名称'), '，对方是', slot('对方当事人'), '。',
      BREAK,
      '本案的基本事实是：', slot('请简述案情与争议焦点', true), '，原审案号是', slot('原审案号'), '。',
      BREAK,
      '我方的核心代理观点是：', slot('请说明核心观点', true), '，事实与法律依据是：', slot('事实与法律依据', true), '。',
      BREAK,
      '受理法院是', slot('受理法院全称'), '，证据有', slot('证据名称', true), '。',
      BREAK,
      '请基于上述信息起草一份民事代理词（二审）。',
    ]),

    t('行政上诉状', [
      '我是上诉人', slot('姓名或名称'), '，身份信息是', slot('身份信息', true), '。',
      BREAK,
      '被上诉人是', slot('原行政机关全称'), '，原审法院及案号是', slot('原审法院及案号'), '。',
      BREAK,
      '因', slot('请阐述上诉理由', true), '，不服原审判决决定上诉。',
      BREAK,
      '上诉请求是：', slot('请列明上诉请求', true), '，事实与法律依据是：', slot('事实与法律依据', true), '。',
      BREAK,
      '请基于上述信息并结合上传的一审判决书等文件，起草一份行政上诉状。',
    ]),

    t('民事再审申请书', [
      '我是申请人', slot('姓名或名称'), '，身份信息是', slot('身份信息', true), '。',
      BREAK,
      '被申请人是', slot('原案对方当事人'), '，原审法院及案号是', slot('原审法院及案号'), '。',
      BREAK,
      '申请再审的法定事由及事实是：', slot('说明理由及相关事实', true), '，再审请求是：', slot('请列明再审请求', true), '。',
      BREAK,
      '证据及新事实是：', slot('证据及新事实', true), '，申请日期是', slot('日期'), '。',
      BREAK,
      '请基于上述信息并结合上传的原生效判决或裁定等文件，起草一份民事再审申请书。',
    ]),

    t('执行申请书', [
      '我是申请执行人', slot('姓名或名称'), '，身份信息是', slot('身份信息', true), '。',
      BREAK,
      '被执行人是', slot('姓名或名称'), '，被执行人信息是', slot('被执行人信息', true), '。',
      BREAK,
      '执行依据是', slot('生效裁判文书案号及名称'), '，请求事项为', slot('请写明请求执行的内容', true), '。',
      BREAK,
      '被执行人的财产线索是：', slot('请列明财产线索', true), '，受理法院是', slot('受理法院全称'), '。',
      BREAK,
      '请结合上传的生效裁判文书，起草一份执行申请书。',
    ]),

    t('强制执行异议申请书', [
      '我是异议申请人', slot('姓名或名称'), '，身份信息是', slot('身份信息', true), '。',
      BREAK,
      '被申请人是', slot('姓名或名称'), '，执行案号是', slot('执行案号'), '。',
      BREAK,
      '异议请求为：', slot('请写明具体的异议请求', true), '，异议理由是：', slot('请说明提出执行异议的理由', true), '。',
      BREAK,
      '事实与法律依据、证据是：', slot('事实依据与证据', true), '，受理法院是', slot('受理法院全称'), '。',
      BREAK,
      '请结合上传的生效裁判文书，起草一份强制执行异议申请书。',
    ]),

    t('律师函', [
      '我的委托方是', slot('名称'), '，委托方信息是', slot('委托方信息', true), '。',
      BREAK,
      '收函方是', slot('收函方名称'), '，现因', slot('请介绍背景信息', true), '致函。',
      BREAK,
      '我的委托方希望', slot('请描述具体诉求', true), '，事实与法律依据是：', slot('事实与法律依据', true), '。',
      BREAK,
      '相关文件材料有', slot('相关材料', true), '，回函期限是', slot('回函期限'), '。',
      BREAK,
      '请根据相关文件材料，帮我撰写一份律师函。',
    ]),

    t('法律意见书（民事）', [
      '我的委托方是', slot('名称'), '，委托方信息是', slot('委托方信息', true), '。',
      BREAK,
      '现因', slot('委托方描述的民事纠纷情况', true), '，需要法律意见。',
      BREAK,
      '我的委托方希望', slot('请描述具体诉求', true), '，事实与法律依据是：', slot('事实与法律依据', true), '。',
      BREAK,
      '相关文件材料有', slot('相关材料', true), '，成文日期是', slot('日期'), '。',
      BREAK,
      '请结合委托方描述的事实、诉求及提供的相关文件出具一份民事法律意见书。',
    ]),

    t('法律意见书（非诉）', [
      '我的委托方是', slot('名称'), '，委托方信息是', slot('委托方信息', true), '。',
      BREAK,
      '现因', slot('委托方说明的非诉事项情况', true), '，需要法律意见。',
      BREAK,
      '我的委托方希望', slot('请描述具体需求', true), '，事实与法律依据是：', slot('事实与法律依据', true), '。',
      BREAK,
      '相关文件材料有', slot('相关材料', true), '，成文日期是', slot('日期'), '。',
      BREAK,
      '请结合委托方的需求及提供的相关文件出具一份非诉法律意见书。',
    ]),

    t('诉前财产保全申请书', [
      '我是申请人', slot('姓名或名称'), '，身份信息是', slot('身份信息', true), '。',
      BREAK,
      '被申请人是', slot('姓名或名称'), '，被申请人信息是', slot('被申请人信息', true), '。',
      BREAK,
      '需要申请财产保全的理由是：', slot('请简要说明理由', true), '，申请保全金额是', slot('保全金额'), '。',
      BREAK,
      '需要申请保全的财产线索是：', slot('请列明财产线索', true), '，紧急情况及证据是：', slot('紧急情况及证据', true), '。',
      BREAK,
      '担保方式是', slot('担保方式', true), '，受诉法院是', slot('受诉法院全称'), '，申请日期是', slot('日期'), '。',
      BREAK,
      '请据此起草一份诉前财产保全申请书。',
    ]),

    t('诉前证据保全申请书', [
      '我是申请人', slot('姓名或名称'), '，身份信息是', slot('身份信息', true), '。',
      BREAK,
      '被申请人是', slot('姓名或名称'), '，被申请人信息是', slot('被申请人信息', true), '。',
      BREAK,
      '需要申请证据保全的理由是：', slot('请简要说明理由', true), '，需要保全的证据是：', slot('请列明证据', true), '。',
      BREAK,
      '证据可能灭失或以后难以取得的情况是：', slot('紧急情况及依据', true), '，担保方式是', slot('担保方式', true), '。',
      BREAK,
      '受诉法院是', slot('受诉法院全称'), '，申请日期是', slot('日期'), '。',
      BREAK,
      '请据此起草一份诉前证据保全申请书。',
    ]),

    t('诉中财产保全申请书', [
      '我是申请人', slot('姓名或名称'), '，身份信息是', slot('身份信息', true), '。',
      BREAK,
      '被申请人是', slot('姓名或名称'), '，被申请人信息是', slot('被申请人信息', true), '。',
      BREAK,
      '本案案号是', slot('案号'), '，受理法院是', slot('受理法院全称'), '。',
      BREAK,
      '需要申请财产保全的理由是：', slot('请简要说明理由', true), '，申请保全金额是', slot('保全金额'), '。',
      BREAK,
      '需要申请保全的财产线索是：', slot('请列明财产线索', true), '，担保方式是', slot('担保方式', true), '。',
      BREAK,
      '请据此起草一份诉中财产保全申请书。',
    ]),

    t('诉中证据保全申请书', [
      '我是申请人', slot('姓名或名称'), '，身份信息是', slot('身份信息', true), '。',
      BREAK,
      '被申请人是', slot('姓名或名称'), '，被申请人信息是', slot('被申请人信息', true), '。',
      BREAK,
      '本案案号是', slot('案号'), '，受理法院是', slot('受理法院全称'), '。',
      BREAK,
      '需要申请证据保全的理由是：', slot('请简要说明理由', true), '，需要保全的证据是：', slot('请列明证据', true), '。',
      BREAK,
      '证据可能灭失或以后难以取得的情况是：', slot('紧急情况及依据', true), '，担保方式是', slot('担保方式', true), '。',
      BREAK,
      '请据此起草一份诉中证据保全申请书。',
    ]),
  ].map((tpl) => [tpl.docType, tpl]),
)

/** 该文书是否有填空模板；没有（如自由起草）时走纯文本输入 */
export function hasTemplate(docType: string | null): docType is string {
  return !!docType && Object.prototype.hasOwnProperty.call(DOC_TEMPLATES, docType)
}
