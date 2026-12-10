import type { Stance, Strictness } from '../types/contractReview'

/**
 * 交接目标取自真实专家目录 `backend/.prismclaw/experts/`；三个接收专家
 * 各自持有同名 commercial-review-workflow，不跨包引用技能。
 *
 * 技能 id 一律用 qualified id（owner:name）：`/api/skills` 返回这个形态，
 * `ChatPage` 的过滤、正文 <|skill|...|> marker 与后端
 * `resolve_designated_in_scope` 都按它工作。裸名只存在于专家包内部
 * frontmatter / allowlist，传出去会被前端清单过滤成 []。
 */
const CONTRACT_REVIEW_SKILL_ID = 'contract-law:commercial-review-workflow'
const CORPORATE_REVIEW_SKILL_ID = 'corporate-law:commercial-review-workflow'
const MA_REVIEW_SKILL_ID = 'ma-transaction-law:commercial-review-workflow'

export interface ContractReviewRoute {
  expertId: string
  skillIds: string[]
}

/** 按交易实质分流；公司股权与并购事项不默认塞进商事合同审查。 */
export function contractReviewRoute(contractType: string): ContractReviewRoute {
  if (/收购|并购|投资入股/.test(contractType)) {
    return { expertId: 'ma-transaction-law', skillIds: [MA_REVIEW_SKILL_ID] }
  }
  if (/股权转让|股东协议|增资|出资|公司章程|股东会|董事会决议/.test(contractType)) {
    return { expertId: 'corporate-law', skillIds: [CORPORATE_REVIEW_SKILL_ID] }
  }
  return { expertId: 'contract-law', skillIds: [CONTRACT_REVIEW_SKILL_ID] }
}

export const STANCE_LABEL: Record<Stance, string> = {
  party_a: '甲方',
  party_b: '乙方',
  neutral: '中立',
}

export const STRICTNESS_LABEL: Record<Strictness, string> = {
  lenient: '从宽',
  normal: '常规',
  aggressive: '从严',
}

export const STANCE_OPTIONS: readonly { value: Stance; label: string }[] = [
  { value: 'party_a', label: STANCE_LABEL.party_a },
  { value: 'party_b', label: STANCE_LABEL.party_b },
  { value: 'neutral', label: STANCE_LABEL.neutral },
]

export const STRICTNESS_OPTIONS: readonly { value: Strictness; label: string }[] = [
  { value: 'lenient', label: STRICTNESS_LABEL.lenient },
  { value: 'normal', label: STRICTNESS_LABEL.normal },
  { value: 'aggressive', label: STRICTNESS_LABEL.aggressive },
]

/**
 * 合同类型预填不是 UI 装饰：`contract-law-playbook/references/commands/review.md`
 * 的 `confirm_routing` 默认 true，会先问「我打算将其审查为…正确吗？」。
 * `autoSend` 之后域页面已卸载，没人能回答这次澄清，所以表单直接给类型。
 */
export const CONTRACT_TYPE_GROUPS: readonly { label: string; options: readonly string[] }[] = [
  { label: '常用商事合同', options: ['买卖合同', '服务合同', '房屋租赁合同', '保密协议 NDA'] },
  { label: '公司与交易', options: ['股权转让协议', '股东协议', '增资协议', '收购协议', '投资入股协议'] },
  { label: '技术与 SaaS', options: ['技术服务合同', 'SaaS 订阅协议', '主服务协议 MSA'] },
  { label: '其他', options: ['建设工程合同', '加盟合同', '供应商 / 采购协议'] },
]
