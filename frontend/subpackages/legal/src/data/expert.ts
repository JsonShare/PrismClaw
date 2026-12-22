import type { ComposerMode, ElementPick } from '../types'

/**
 * 文书交接只选择一个目标专家及其包内技能。
 *
 * 路由依据是"用户要交付的结果"，不是文书标题里的单个关键词：
 * - 明确的家事、劳动、合同事项进入对应领域专家；
 * - 其他跨领域文书统一进入持有完整模板库的法律文书专家；
 * - 只有明确属于商事争议的程序文书才进入合同纠纷办案团。
 *
 * 表中 expertId 与 skill owner 必须一致；空技能表示由专家 Agent 按任务
 * 选择流程，不为了"路由完整"硬塞一个不相关技能。
 */
const DRAFTING_EXPERT_ID = 'legal-document'
const LEGAL_RESPONSE_SKILL = 'legal-document:nonlit-litigation-response'
const LITIGATION_EXPERT_ID = 'contract-dispute-team'
const LITIGATION_DRAFTING_SKILL = 'contract-dispute-team:lit-draft-complaint'
const EMPLOYMENT_EXPERT_ID = 'labor-dispute-team'
const EMPLOYMENT_SKILL = 'labor-dispute-team:lit-labor-dispute'
const FAMILY_EXPERT_ID = 'family-team'
// 家事要素式（起诉状/答辩状）= 文书起草：走请求权基础研判。
// lit-case-intake 是接案研判（咨询研判，不是文书起草）——ef295ef7 修正协议类时
// 漏改了本分支；与 01-文书起草.md 绑定表、auto-send e2e 期望一致。
const FAMILY_SKILL = 'family-team:lit-analyze-claim-basis'
const CONTRACT_EXPERT_ID = 'contract-review'
const CONTRACT_SKILL = 'contract-review:nonlit-review-contract'

interface DocumentRoute {
  expertId: string
  skillIds: readonly string[]
}

const drafting: DocumentRoute = {
  expertId: DRAFTING_EXPERT_ID,
  skillIds: [],
}

const ROUTES: Record<string, DocumentRoute> = {
  // 家事协议与遗嘱：由 legal-document 用完整婚姻家庭模板库起草
  // （此前误绑 family-team:lit-case-intake=接案研判，那是咨询研判不是文书起草）。
  婚前财产协议: { expertId: DRAFTING_EXPERT_ID, skillIds: [] },
  婚内财产协议: { expertId: DRAFTING_EXPERT_ID, skillIds: [] },
  抚养权变更协议: { expertId: DRAFTING_EXPERT_ID, skillIds: [] },
  自书遗嘱: { expertId: DRAFTING_EXPERT_ID, skillIds: [] },

  // 劳动仲裁与解除通知属于同一劳动事项闭环。
  劳动仲裁申请书: { expertId: EMPLOYMENT_EXPERT_ID, skillIds: [EMPLOYMENT_SKILL] },
  解除劳动关系通知书: { expertId: EMPLOYMENT_EXPERT_ID, skillIds: [EMPLOYMENT_SKILL] },

  // 借款合同和借据首先是交易文件，不是诉讼或执行文书。
  买卖合同: { expertId: CONTRACT_EXPERT_ID, skillIds: [CONTRACT_SKILL] },
  借款合同: { expertId: CONTRACT_EXPERT_ID, skillIds: [CONTRACT_SKILL] },
  '借据（借条）': { expertId: CONTRACT_EXPERT_ID, skillIds: [CONTRACT_SKILL] },

  // 律师函起草是通用法律文书工作（legal-document 明确负责律师函与回函），
  // 不是合同争议的起诉状起草——此前误绑 lit-draft-complaint。
  律师函: {
    expertId: DRAFTING_EXPERT_ID,
    skillIds: [LEGAL_RESPONSE_SKILL],
  },
}

const NO_SKILL_DOC_TYPES = new Set(['自由起草', '法律意见书（民事）', '法律意见书（非诉）'])

const FAMILY_CASE = /离婚|婚姻|抚养|探望|继承|分家析产|遗嘱|遗赠/
// 只列首期四类；交通事故、医疗、信用卡等特别规则不在其中。
const CIVIL_CASE = /^民间借贷纠纷$|物权|返还原物|排除妨害|相邻|共有|消费|产品责任|财产损害赔偿/
const EMPLOYMENT_CASE = /^劳动争议纠纷$/
// 仅凭案由无法区分个人买卖/租赁与商事交易的，不推定为商事争议，统一走通用起草。
const COMMERCIAL_CASE = /证券|保险|票据|船舶|海上|货运代理|环境|生态|融资租赁|建设工程|技术合同|商业秘密/

/** 要素式案由决定实体归属，subType 只决定程序文书结构。 */
function elementRoute(pick: ElementPick): DocumentRoute {
  const { caseType } = pick
  if (FAMILY_CASE.test(caseType)) {
    return { expertId: FAMILY_EXPERT_ID, skillIds: [FAMILY_SKILL] }
  }
  if (EMPLOYMENT_CASE.test(caseType)) {
    return { expertId: EMPLOYMENT_EXPERT_ID, skillIds: [EMPLOYMENT_SKILL] }
  }
  if (CIVIL_CASE.test(caseType) && !COMMERCIAL_CASE.test(caseType)) {
    return { expertId: DRAFTING_EXPERT_ID, skillIds: [] }
  }
  if (COMMERCIAL_CASE.test(caseType)) {
    return { expertId: LITIGATION_EXPERT_ID, skillIds: [LITIGATION_DRAFTING_SKILL] }
  }
  // 刑事、行政及尚未建设专门专家的案由由通用文书流程明确标记实体复核缺口。
  return drafting
}

function routeFor(mode: ComposerMode, docType: string | null, element: ElementPick | null): DocumentRoute {
  if (mode === 'element' && element) return elementRoute(element)
  if (!docType) return { expertId: DRAFTING_EXPERT_ID, skillIds: [] }
  if (NO_SKILL_DOC_TYPES.has(docType)) {
    return { expertId: DRAFTING_EXPERT_ID, skillIds: [] }
  }
  return ROUTES[docType] ?? drafting
}

export function expertIdFor(
  docType: string | null,
  mode: ComposerMode = 'traditional',
  element: ElementPick | null = null,
): string {
  return routeFor(mode, docType, element).expertId
}

export function skillIdsFor(
  mode: ComposerMode,
  docType: string | null,
  element: ElementPick | null = null,
): string[] {
  return [...routeFor(mode, docType, element).skillIds]
}
