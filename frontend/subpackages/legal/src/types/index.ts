/** 域内业务类型 —— 与后端 view model 无关（起草页不调域后端），只描述界面状态。 */

/** 起草模式：传统文书（填空模板）/ 要素式文书（选案由 + 自述） */
export type ComposerMode = 'traditional' | 'element'

/** 要素式选中的案由 + 文书类型 */
export interface ElementPick {
  caseType: string
  subType: string
}
