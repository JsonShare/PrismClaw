import type { TargetLanguage } from './directions'

/**
 * 推荐示例（「试一试」卡片）。
 *
 * 四条示例覆盖随访摘要、研究方案、图注和患者提醒；卡片只把示例原文填进
 * 咨询框，用户可自由改写，不带场景、格式或交付要求——那些由
 * `buildTranslationText` 统一组装。
 */
export interface QueryTemplate {
  /** 卡片上显示的一句话 */
  summary: string
  /** 该示例的目标语言；点击时同步表单（原文语种不同，方向必须跟着变） */
  target: TargetLanguage
  /** 待翻译原文示例 */
  source: string
}

export const QUERIES: QueryTemplate[] = [
  {
    summary: '把心衰随访摘要翻成英文',
    target: 'English',
    source:
      '目的：评估电话随访可行性。方法：单中心前瞻性纳入80例出院心衰患者。结果：68例在7天内完成随访，中位通话时长6分钟。结论：临床获益仍待验证。',
  },
  {
    summary: '翻译研究方案，分清必须和允许',
    target: '中文',
    source:
      "Adults aged 18 years or older with confirmed chronic heart failure may be enrolled. Written informed consent must be obtained before enrollment. Additional visits may be arranged at the investigator's discretion.",
  },
  {
    summary: '把随访曲线图注译成英文',
    target: 'English',
    source:
      '图2 两组患者的随访完成率。A：第7天；B：第30天。电话组和常规组各40例。数据以人数（百分比）表示。未完成随访不等于未发生结局事件。',
  },
  {
    summary: '把门诊复诊提醒翻成患者易懂的英文',
    target: 'English',
    source:
      '复诊时请带上家庭血压记录和目前使用的药物清单。请按已有医嘱服药，不要自行调整。如不清楚药名，可带药盒来核对。',
  },
]
