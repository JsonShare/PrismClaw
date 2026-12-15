import type { Direction } from './directions'

/** 翻译页推荐示例：卡片标题、示例方向与待翻译原文。 */
export interface QueryTemplate {
  summary: string
  /** 点击示例时同步语言 chip；不把方向前缀写进原文。 */
  dir: Direction
  source: string
}

export const QUERIES: QueryTemplate[] = [
  {
    summary: '把心衰随访摘要翻成结构式英文',
    dir: '中文 → English',
    source:
      '目的：评估电话随访可行性。方法：单中心前瞻性纳入80例出院心衰患者。结果：68例在7天内完成随访，中位通话时长6分钟。结论：临床获益仍待验证。',
  },
  {
    summary: '翻译研究方案，分清必须和允许',
    dir: 'English → 中文',
    source:
      "Adults aged 18 years or older with confirmed chronic heart failure may be enrolled. Written informed consent must be obtained before enrollment. Additional visits may be arranged at the investigator's discretion.",
  },
  {
    summary: '把随访曲线图注译成英文',
    dir: '中文 → English',
    source:
      '图2 两组患者的随访完成率。A：第7天；B：第30天。电话组和常规组各40例。数据以人数（百分比）表示。未完成随访不等于未发生结局事件。',
  },
  {
    summary: '把门诊复诊提醒翻成患者易懂的英文',
    dir: '中文 → English',
    source:
      '复诊时请带上家庭血压记录和目前使用的药物清单。请按已有医嘱服药，不要自行调整。如不清楚药名，可带药盒来核对。',
  },
]
