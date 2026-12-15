/** 合同审查页的界面状态类型 —— 不描述后端 view model，本页也不调域后端。 */

export type Stance = 'party_a' | 'party_b' | 'neutral'
export type Strictness = 'lenient' | 'normal' | 'aggressive'

export interface ReviewForm {
  stance: Stance
  strictness: Strictness
  /** 空串表示「未指定，由专家按合同标题判断」 */
  contractType: string
  /** 可空；留空时任务文本与修订作者使用「PrismClaw」 */
  reviewer: string
}

/** 本地提交记录：核心确认建会话后写入，必带会话定位字段（点击直达历史会话）。 */
export interface SubmitRecord {
  id: string
  fileName: string
  /** ISO-8601 */
  createdAt: string
  stance: Stance
  strictness: Strictness
  contractType: string
  reviewer: string
  sessionId: string
  workspaceId: string
}

export interface ReviewNotice {
  kind: 'warn' | 'err'
  message: string
}
