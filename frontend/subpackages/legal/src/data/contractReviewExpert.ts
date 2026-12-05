import type { Stance, Strictness } from '../types/contractReview'

/**
 * 交接目标取自真实专家目录 `backend/.prismclaw/experts/contract-law`。
 *
 * 技能 id 一律用 qualified id（owner:name）：`/api/skills` 返回这个形态，
 * `ChatPage` 的过滤、正文 <|skill|...|> marker 与后端
 * `resolve_designated_in_scope` 都按它工作。裸名只存在于专家包内部
 * frontmatter / allowlist，传出去会被前端清单过滤成 []。
 */
export const CONTRACT_REVIEW_EXPERT_ID = 'contract-law'
export const CONTRACT_REVIEW_SKILL_ID = 'contract-law:commercial-review-workflow'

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
  { label: '常用商事合同', options: ['买卖合同', '服务合同', '房屋租赁合同', '股权转让协议', '保密协议 NDA'] },
  { label: '技术与 SaaS', options: ['技术服务合同', 'SaaS 订阅协议', '主服务协议 MSA'] },
  { label: '其他', options: ['建设工程合同', '加盟合同', '供应商 / 采购协议'] },
]
