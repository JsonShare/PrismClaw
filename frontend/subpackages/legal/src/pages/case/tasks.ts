/**
 * 案件 AI 任务单表（v3.10）—— 8 个快捷任务的预填 prompt、task 映射与图标唯一来源。
 *
 * 入口唯一：案件头「案件 AI 助手」按钮 → 弹层（快捷任务 chips + 可编辑输入框 + 发送）。
 * 各区不再散落 AI 按钮，成果页不再有模板弹层。
 *
 * 关于 expert/skill：§5.6 起由 `bindForCaseTask(tpl.key, caseType)` 按案件类别
 * 解析 `expertId` 与持有技能并随 handoff 透传；无持有技能的任务只绑专家 persona。
 */

import {
  ClipboardList,
  Clock3,
  FileText,
  Gavel,
  ListChecks,
  MessageCircle,
  PenLine,
  Scale,
  type LucideIcon,
} from 'lucide-react'
import type { HandoffTask } from '../../types/case'
import type { CaseArea } from './caseDeepLink'

/** 四区中文名（tab 共用）。 */
export const AREA_LABELS: Record<CaseArea, string> = {
  overview: '概述',
  materials: '材料',
  timeline: '时间线',
  results: '成果',
}

export interface CaseTask {
  key: string
  /** 任务定稿名（快捷任务 chip / handoff title）。 */
  label: string
  /** legal handoff 的 task（决定 R 记录形状）。 */
  task: HandoffTask
  /** 选中快捷任务后填入输入框的预填草稿（用户可改后发送）。 */
  prompt: string
  /** 快捷任务 chip 图标。 */
  icon: LucideIcon
}

export const CASE_TASKS: Record<string, CaseTask> = {
  materials: {
    key: 'materials',
    label: '资料整理',
    task: 'ai_organize',
    prompt: '请阅读本案已上传的资料，提取证据要点，给出分类、立场与提交阶段建议，并标注重复与缺失。',
    icon: FileText,
  },
  issues: {
    key: 'issues',
    label: '争点梳理',
    task: 'assistant',
    prompt: '请基于本案证据与争点，梳理争议焦点，指出缺口争点的补强建议。',
    icon: Scale,
  },
  timeline: {
    key: 'timeline',
    label: '时间轴梳理',
    task: 'assistant',
    prompt: '请根据资料与工作记录补全本案时间线，核对现有期限是否与程序规则冲突。',
    icon: Clock3,
  },
  todos: {
    key: 'todos',
    label: '待办与状态梳理',
    task: 'assistant',
    prompt: '请梳理本案的期限、待办与办理状态，指出应新增、已完成或需调整的事项，并说明依据。',
    icon: ListChecks,
  },
  evlist: {
    key: 'evlist',
    label: '生成证据目录',
    task: 'evidence_list',
    prompt: '请根据本案已确认的证据要点，生成《证据目录》一审提交版，含证据编号、名称、来源与证明目的。',
    icon: ClipboardList,
  },
  cross: {
    key: 'cross',
    label: '生成质证意见',
    task: 'cross_exam',
    prompt: '请针对对方可能提交的证据，生成质证意见初稿，逐份给出真实性、合法性、关联性意见。',
    icon: Gavel,
  },
  report: {
    key: 'report',
    label: '生成工作汇报',
    task: 'report',
    prompt: '请汇总本周本案进展（资料整理、期限、待办），生成工作汇报。',
    icon: PenLine,
  },
  ask: {
    key: 'ask',
    label: '案件咨询',
    task: 'assistant',
    prompt: '请结合案件当前进展，回答我的问题：',
    icon: MessageCircle,
  },
}

/** 快捷任务展示顺序（弹层 chips 按此排列）。 */
export const TASK_ORDER: readonly string[] = [
  'materials',
  'issues',
  'timeline',
  'todos',
  'evlist',
  'cross',
  'report',
  'ask',
]
