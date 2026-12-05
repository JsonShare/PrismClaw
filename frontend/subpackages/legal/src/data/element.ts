/**
 * 要素式文书目录。
 *
 * 与原型逐项对齐，只修了两处案由名：原型漏写「纠纷」二字
 * （`海上通海水域人身损害责任` / `海上通海水域货运代理合同`），
 * 而要素式文书的案由必须与法院案由库同名，这里补全。
 */

import {
  Banknote,
  Briefcase,
  Building2,
  Car,
  Copyright,
  FileText,
  Gavel,
  HeartHandshake,
  Leaf,
  ShieldAlert,
  ShieldCheck,
  Ship,
  type LucideIcon,
} from 'lucide-react'

import type { IconTone } from './traditional'

export type ElementGroupKey = 'all' | 'civil' | 'exec' | 'criminal'

interface ElementGroupTab {
  key: ElementGroupKey
  label: string
}

export const ELEMENT_GROUP_TABS: ElementGroupTab[] = [
  { key: 'all', label: '全部' },
  { key: 'civil', label: '民商事' },
  { key: 'exec', label: '执行' },
  { key: 'criminal', label: '刑事' },
]

interface ElementCaseType {
  /** 案由（与法院案由库一致） */
  caseType: string
  /** 该案由下可起草的文书类型 */
  subTypes: string[]
  group: Exclude<ElementGroupKey, 'all'>
}

/** 民商事案由统一有「起诉状 / 答辩状」两种要素式文书 */
const CIVIL_SUB = ['起诉状', '答辩状']
/** 执行类案由只有申请书 */
const EXEC_SUB = ['申请书']
/** 刑事自诉案由有自诉状与答辩状 */
const CRIMINAL_SUB = ['自诉状', '答辩状']

export const ELEMENT_CASE_TYPES: ElementCaseType[] = [
  // ── 民商事 ──
  { caseType: '离婚纠纷', subTypes: CIVIL_SUB, group: 'civil' },
  { caseType: '买卖合同纠纷', subTypes: CIVIL_SUB, group: 'civil' },
  { caseType: '房屋买卖合同纠纷', subTypes: CIVIL_SUB, group: 'civil' },
  { caseType: '金融借款合同纠纷', subTypes: CIVIL_SUB, group: 'civil' },
  { caseType: '民间借贷纠纷', subTypes: CIVIL_SUB, group: 'civil' },
  { caseType: '信用卡纠纷', subTypes: CIVIL_SUB, group: 'civil' },
  { caseType: '房屋租赁合同纠纷', subTypes: CIVIL_SUB, group: 'civil' },
  { caseType: '融资租赁合同纠纷', subTypes: CIVIL_SUB, group: 'civil' },
  { caseType: '建设工程施工合同纠纷', subTypes: CIVIL_SUB, group: 'civil' },
  { caseType: '物业服务合同纠纷', subTypes: CIVIL_SUB, group: 'civil' },
  { caseType: '劳动争议纠纷', subTypes: CIVIL_SUB, group: 'civil' },
  { caseType: '证券虚假陈述责任纠纷', subTypes: CIVIL_SUB, group: 'civil' },
  { caseType: '财产损失保险合同纠纷', subTypes: CIVIL_SUB, group: 'civil' },
  { caseType: '责任保险合同纠纷', subTypes: CIVIL_SUB, group: 'civil' },
  { caseType: '保证保险合同纠纷', subTypes: CIVIL_SUB, group: 'civil' },
  { caseType: '人身保险合同纠纷', subTypes: CIVIL_SUB, group: 'civil' },
  { caseType: '机动车交通事故责任纠纷', subTypes: CIVIL_SUB, group: 'civil' },
  { caseType: '侵害著作权及邻接权纠纷', subTypes: CIVIL_SUB, group: 'civil' },
  { caseType: '侵害商标权纠纷', subTypes: CIVIL_SUB, group: 'civil' },
  { caseType: '侵害外观设计专利权纠纷', subTypes: CIVIL_SUB, group: 'civil' },
  { caseType: '侵害商业秘密纠纷', subTypes: CIVIL_SUB, group: 'civil' },
  { caseType: '技术合同纠纷', subTypes: CIVIL_SUB, group: 'civil' },
  { caseType: '不正当竞争纠纷', subTypes: CIVIL_SUB, group: 'civil' },
  { caseType: '船舶碰撞损害责任纠纷', subTypes: CIVIL_SUB, group: 'civil' },
  { caseType: '海上通海水域人身损害责任纠纷', subTypes: CIVIL_SUB, group: 'civil' },
  { caseType: '海上通海水域货运代理合同纠纷', subTypes: CIVIL_SUB, group: 'civil' },
  { caseType: '船员劳务合同纠纷', subTypes: CIVIL_SUB, group: 'civil' },
  { caseType: '环境污染民事公益诉讼', subTypes: CIVIL_SUB, group: 'civil' },
  { caseType: '生态破坏民事公益诉讼', subTypes: CIVIL_SUB, group: 'civil' },
  { caseType: '生态环境损害赔偿诉讼', subTypes: CIVIL_SUB, group: 'civil' },

  // ── 执行 ──
  { caseType: '强制执行', subTypes: EXEC_SUB, group: 'exec' },
  { caseType: '暂时解除乘坐飞机高铁限制', subTypes: EXEC_SUB, group: 'exec' },
  { caseType: '参与分配', subTypes: EXEC_SUB, group: 'exec' },
  { caseType: '执行担保', subTypes: EXEC_SUB, group: 'exec' },
  { caseType: '确认优先购买权', subTypes: EXEC_SUB, group: 'exec' },
  { caseType: '执行异议', subTypes: EXEC_SUB, group: 'exec' },
  { caseType: '执行复议', subTypes: EXEC_SUB, group: 'exec' },
  { caseType: '执行监督', subTypes: EXEC_SUB, group: 'exec' },
  { caseType: '不予执行', subTypes: EXEC_SUB, group: 'exec' },

  // ── 刑事 ──
  { caseType: '侮辱案', subTypes: CRIMINAL_SUB, group: 'criminal' },
  { caseType: '诽谤案', subTypes: CRIMINAL_SUB, group: 'criminal' },
  { caseType: '重婚案', subTypes: CRIMINAL_SUB, group: 'criminal' },
  { caseType: '拒不执行判决、裁定案', subTypes: CRIMINAL_SUB, group: 'criminal' },
]

/**
 * 案由图标。
 *
 * 原型给 43 个案由各配了一张参照站的 PNG，这里按关键词归到十几个 lucide 图标上：
 * 位图要按明暗主题各备一套、体积大、还有素材授权问题；案由之间的区分主要靠文字，
 * 图标只承担「扫一眼归类」的作用，不需要一一对应。
 */
export function elementIcon(caseType: string, group: Exclude<ElementGroupKey, 'all'>): LucideIcon {
  if (group === 'criminal') return ShieldAlert
  if (group === 'exec') return Gavel
  if (/海事|船舶|船员/.test(caseType)) return Ship
  if (/保险/.test(caseType)) return ShieldCheck
  if (/著作权|商标|专利|商业秘密|不正当竞争|技术合同/.test(caseType)) return Copyright
  if (/劳动/.test(caseType)) return Briefcase
  if (/房屋/.test(caseType)) return Building2
  if (/借贷|借款|信用卡|金融|证券/.test(caseType)) return Banknote
  if (/机动车交通事故/.test(caseType)) return Car
  if (/离婚/.test(caseType)) return HeartHandshake
  if (/环境|生态/.test(caseType)) return Leaf
  return FileText
}

/** 案由图标的色相：按分组给一个色调，与传统文书卡片共用同一套视觉语言。 */
export function elementTone(group: Exclude<ElementGroupKey, 'all'>, caseType: string): IconTone {
  if (group === 'criminal') return 'exec'
  if (group === 'exec') return 'retry'
  if (/海事|船舶|船员/.test(caseType)) return 'second'
  if (/环境|生态/.test(caseType)) return 'client'
  if (/保险|金融|证券|借贷|借款|信用卡/.test(caseType)) return 'preserve'
  return 'first'
}
