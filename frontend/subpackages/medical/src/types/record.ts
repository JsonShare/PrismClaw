/** 智能病历页的界面状态类型 —— 不描述后端 view model，本页也不调域后端。 */

/** 整理形态：唯一必选的任务参数，决定交付物与组装文本的形态行/交付行。 */
export type RecordMode = 'panorama' | 'timeline' | 'mdt' | 'medication'

/** 资料类型 chips：空数组表示「以附件/粘贴内容为准」。 */
export type MaterialType = 'discharge' | 'lab' | 'imaging' | 'pathology' | 'medication_list' | 'other'

/** 时间排序：仅形态 = timeline 时组装进任务文本。 */
export type SortOrder = 'asc' | 'desc'

export interface RecordForm {
  mode: RecordMode
  materials: MaterialType[]
  sortOrder: SortOrder
  /** 自由文本，原样拼入「补充信息」；空白则整行省略。 */
  extra: string
}

/** 本地提交记录：核心确认建会话后写入，必带会话定位字段（点击直达历史会话）。 */
export interface SubmitRecord {
  id: string
  fileName: string
  /** ISO-8601 */
  createdAt: string
  mode: RecordMode
  materials: MaterialType[]
  sortOrder: SortOrder
  sessionId: string
  workspaceId: string
}

export interface RecordNotice {
  kind: 'warn' | 'err'
  message: string
}
