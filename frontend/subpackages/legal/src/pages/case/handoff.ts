/**
 * 案件 AI 链路编排（设计 §5.3 / §5.6，D1 硬断链）。
 *
 * 时序不可调换：
 *   ① `POST /handoff` 先分配 runRecordId 并落 pending 记录；
 *   ② 组装任务文本（案件摘要 + 模型口径资料清单）；
 *   ③ `submitHandoff` 交给核心会话执行；
 *   ④ `onComplete` / `accepted=false` 补全终态（只补一次）。
 *
 * 任务文本只放**摘要 + 模型口径路径**，不含材料正文（正文由模型按需 read）。
 */

import { submitHandoff, type HandoffCompletion } from '@/domains/handoff'
import { requestConversationOpen } from '@/domains/conversation-nav'
import * as api from '../../api/client'
import type { CaseDetail, HandoffTask } from '../../types/case'
import { buildTaskText } from './taskText'

export interface CaseHandoffOptions {
  caseId: string
  detail: CaseDetail
  task: HandoffTask
  /** runRecord 的 title（快捷指令文案 / 生成目标名）。 */
  title: string
  /** 用户输入或快捷指令原文（进任务文本的"任务"段）。 */
  userText: string
  toast: (message: string, kind?: 'ok' | 'err') => void
  /** complete 返回的最新详情回填（运行记录终态即时可见）。 */
  applyDetail?: (detail: CaseDetail) => void
  /** §5.6 动态绑定：类别→专家 + 持有技能（起草页/医学页同通道，缺省=标准模式）。 */
  expertId?: string | null
  skillIds?: string[]
}

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error)
}

/**
 * 走完 D1 时序：分配 R 编号 → submitHandoff → 终态补全。
 * 本函数不依赖组件挂载（onComplete 可能在跳走后触发），toast 由调用方提供。
 * 任务文本组装是纯函数，已拆至 `taskText.ts`（零运行时依赖，便于直测）。
 * 返回是否受理成功（任务弹层据此决定是否关闭弹层）。
 */
export async function runCaseHandoff(options: CaseHandoffOptions): Promise<boolean> {
  const { caseId, detail, task, title, userText, toast, applyDetail, expertId, skillIds } = options

  let runRecordId: string
  try {
    runRecordId = await api.createCaseHandoff(caseId, { task, title })
  } catch (error) {
    toast(errorMessage(error), 'err')
    return false
  }

  const text = buildTaskText(detail, userText)

  const complete = async (
    status: 'committed' | 'failed' | 'cancelled',
    extra: { sessionId?: string; reason?: string },
  ): Promise<void> => {
    try {
      const next = await api.completeCaseHandoff(caseId, runRecordId, { status, ...extra })
      applyDetail?.(next)
    } catch (error) {
      // 只补一次：409 = 记录已是终态（重复回调），不打扰用户
      if (error instanceof api.ApiError && error.status === 409) return
      toast(`任务状态未更新（${errorMessage(error)}）`, 'err')
    }
  }

  const onComplete = (completion: HandoffCompletion): void => {
    if (completion.status === 'committed') {
      void complete('committed', { sessionId: completion.sessionId }).then(() => {
        const opened = requestConversationOpen({
          sessionId: completion.sessionId,
          workspaceId: caseId,
        })
        if (!opened) toast('无法打开会话，请稍后重试', 'err')
      })
      return
    }
    if (completion.status === 'failed') {
      void complete('failed', { reason: completion.reason }).then(() => {
        toast(`任务失败（${completion.reason}）`, 'err')
      })
      return
    }
    // cancelled：域必须消费该终态并明示（F-5/F-7），否则用户看到"点了没反应"
    void complete('cancelled', { reason: completion.reason }).then(() => {
      toast(
        completion.reason === 'context-changed'
          ? '任务已取消，请在案件页内发起'
          : '任务已取消',
        'err',
      )
    })
  }

  const result = submitHandoff({
    domainKey: 'legal',
    workspaceId: caseId,
    text,
    // §5.6 类别→专家动态绑定（空值走标准模式，与既有行为一致）
    expertId: expertId ?? null,
    skillIds: skillIds && skillIds.length > 0 ? skillIds : undefined,
    autoSend: true,
    back: true,
    onComplete,
  })

  if (!result.accepted) {
    // 记录已落 pending：受理失败必须补 failed（§5.3 失败态表）
    await complete('failed', { reason: result.reason ?? 'unknown' })
    toast(`任务未受理（${result.reason ?? '未知原因'}）`, 'err')
    return false
  }
  return true
}
