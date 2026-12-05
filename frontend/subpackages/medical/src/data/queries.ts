import type { Direction } from './directions'

/**
 * 推荐问题模板。
 *
 * 数据取自技能自带的 `recommended-queries.json`（蚂蚁阿福医生版
 * `medical-translation` 技能），只保留前 4 条翻译类；第 5 条是审校类，
 * 本页不做审校（翻译与审校分开），故不收录。
 *
 * 拆成 `dir` / `source` / `note` 三段而不是一整段 prompt，是为了让
 * 「切换语言方向时只重写开头语」成为可能：`source` 与 `note` 不动，
 * 只有 `dirPrefix` 跟着方向变。
 */
export interface QueryTemplate {
  /** 卡片上显示的一句话 */
  summary: string
  /** 该示例自带的语言方向；点击时同步切换 chip，避免与正文不一致 */
  dir: Direction
  /** 待翻译原文 */
  source: string
  /** 交付要求 */
  note: string
}

export const QUERIES: QueryTemplate[] = [
  {
    summary: '把心衰随访摘要翻成结构式英文',
    dir: '中文 → English',
    source:
      '目的：评估电话随访可行性。方法：单中心前瞻性纳入80例出院心衰患者。结果：68例在7天内完成随访，中位通话时长6分钟。结论：临床获益仍待验证。',
    note: '输出100词以内结构式英文及逐段中英对照Word，不增加结果。',
  },
  {
    summary: '翻译研究方案，分清必须和允许',
    dir: 'English → 中文',
    source:
      "Adults aged 18 years or older with confirmed chronic heart failure may be enrolled. Written informed consent must be obtained before enrollment. Additional visits may be arranged at the investigator's discretion.",
    note: '输出双语对照Word，准确区分资格、必须事项和允许事项。',
  },
  {
    summary: '把随访曲线图注译成英文',
    dir: '中文 → English',
    source:
      '图2 两组患者的随访完成率。A：第7天；B：第30天。电话组和常规组各40例。数据以人数（百分比）表示。未完成随访不等于未发生结局事件。',
    note: '保留面板、数字和限定语，输出中英对照Word及关键术语表。',
  },
  {
    summary: '把门诊复诊提醒翻成患者易懂的英文',
    dir: '中文 → English',
    source:
      '复诊时请带上家庭血压记录和目前使用的药物清单。请按已有医嘱服药，不要自行调整。如不清楚药名，可带药盒来核对。',
    note: '输出一页中英对照PDF，便于打印发给英语患者，不新增检查或用药要求。',
  },
]
