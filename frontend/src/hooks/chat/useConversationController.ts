import { useCallback, useEffect, useRef } from 'react'
import { useChatStore, useSessionStore } from '../../stores'
import {
  beginExpertStateSync,
  commitSelectedSkillIdsSync,
  DRAFT_SESSION_KEY,
  EMPTY_EXPERT_STATE,
  queueSessionMutation,
} from '../../stores/session'
import type { ExpertState } from '../../stores/session'
import type { OutboxItem } from '../../stores/chat'
import { apiUrl } from '../../lib/system-adapter'
import { splitAttachmentContent } from '../../lib/chat/attachments'
import { markersToReadable } from '../../lib/chat/inputMarkers'
import { useToast } from '../../lib/toast'
import type {
  AttachmentBlock,
  ConfirmationDecision,
  ContentBlock,
  Message,
  WSClientMessage,
  WSState,
} from '../../types'
import type { Settlement } from '../../components/file/docEditor/PrismDocPanel'

/**
 * 咨询页会话控制器：发送/队列/历史/确认/澄清/重试/中止的唯一入口。
 *
 * 架构原则：业务事件一等公民。此前这些逻辑是 ChatPage 里四份抄写的
 * 「appendMessage + initStreaming + WS send」三连（handleSend / executeOutboxItem /
 * handleConfirmationDecision / handleRetryMessage），加两份抄写的历史加载
 * （handleSelectSession / auto-load effect）——任何行为调整都要多点同步修改，
 * 是补丁丛生的结构性根源。现统一收口：
 *   - sendMessage      用户发问（landing 建会话 / 会话内 / 流式排队 全分支）
 *   - submitConfirmation 风险确认（确认继续/取消任务）
 *   - retryMessage     失败重试
 *   - runQueued/deleteQueued  队列管理
 *   - ensureHistory    历史加载的唯一判定逻辑（cached/status 幂等）
 *   - clarifySubmit / abort
 * 组件（ChatArea 等）只渲染 + 调用本控制器，不再经 ChatPage/ChatSection 层层转发。
 */

/**
 * 门控决策只保留「跳过」。永久静音在卡片上没有入口：它由「取消已选专家」
 * 表达（`select_session_expert(None)` 会把 `expert_recommend_opt_out` 置真），
 * 因此这里不再放 `'opt_out'` 成员——留一个没有调用方的取值只会诱使后
 * 续代码重新发它。
 */
export type GateDecision = 'skip'

/**
 * 决策后门控的收尾方式。
 * - `hint`：放行但仍然建议——候选降级成输入框上方的一行弱推荐（不阻断输入）。
 * - `clear`：直接丢弃。已经选用其中一位时再摆一排候选是噪音。
 */
export type GateSettle = 'hint' | 'clear'

export interface ConversationController {
  wsState: WSState
  sendMessage: (text: string, attachments?: AttachmentBlock[]) => Promise<void>
  retryMessage: (errorMessageId: string) => Promise<void>
  resendGatedMessage: (decision?: GateDecision, settle?: GateSettle) => void
  submitConfirmation: (decision: ConfirmationDecision) => Promise<void>
  clarifySubmit: (approvalId: string, toolCallId: string, answer: string) => void
  abort: () => void
  runQueued: (itemId: string) => { message: string; tone: 'success' | 'error' } | undefined
  deleteQueued: (itemId: string) => { message: string; tone: 'success' } | undefined
  selectConversation: (convId: string) => Promise<void>
  ensureHistory: (convId: string) => Promise<void>
  optimizePrompt: (text: string) => Promise<string>
}

interface ControllerDeps {
  token: string | null
  backendWorkspaceId: string
  wsState: WSState
  send: (msg: WSClientMessage) => void
  loadMessagesFor: (convId: string) => Promise<void>
  /** 当前右栏打开的 PrismDoc；发送时随 chat.send 上行（§5.3 / P3-04） */
  activeDocId?: string | null
  /** V2 §6：发送前统一结算文稿，返回客户端看到的 HEAD 断言。 */
  settleDoc?: (expectedDocId?: string | null) => Promise<Settlement>
}

/** 只扣减本次快照包含的选择；发送期间为下一轮新增的其它选择必须保留。 */
function consumeSkillSnapshot(sessionKey: string, selectedSkillIds: string[]): void {
  if (selectedSkillIds.length === 0) return
  const consumed = new Set(selectedSkillIds)
  const current = useSessionStore.getState().expertStates[sessionKey] ?? EMPTY_EXPERT_STATE
  useSessionStore.getState().setSelectedSkillIds(
    sessionKey,
    current.selected_skill_ids.filter((id) => !consumed.has(id)),
  )
}

export function useConversationController({
  token,
  backendWorkspaceId,
  wsState,
  send,
  loadMessagesFor,
  activeDocId,
  settleDoc,
}: ControllerDeps): ConversationController {
  const { toast } = useToast()
  const activeConvId = useSessionStore((s) => s.activeConvId)
  const isStreaming = useChatStore((s) =>
    activeConvId ? s.convStates[activeConvId]?.isStreaming ?? false : false,
  )
  // 只标记需要在队列耗尽后持久化输入选择的 run，不保存第二份技能作用域。
  const runsNeedingSkillSettleRef = useRef(new Set<string>())

  // ── 唯一 WS 发送原语 ──
  const wsSendChat = useCallback(
    (convId: string, text: string, attachments: AttachmentBlock[], extra: Record<string, unknown> = {}) => {
      send({
        type: 'chat.send',
        conversation_id: convId,
        workspace_id: backendWorkspaceId,
        content: text,
        trajectory: 'full',
        ...(attachments.length > 0 ? { attachments } : {}),
        ...(activeDocId ? { activeDocId } : {}),
        ...extra,
      } as WSClientMessage)
    },
    [backendWorkspaceId, send, activeDocId],
  )

  // V2 §6：所有 chat.send 共用的结算前置。返回 null 表示出口必须停止。
  const settleForSend = useCallback(async (): Promise<Record<string, unknown> | null> => {
    if (!activeDocId) return {}
    if (!settleDoc) {
      toast('文稿结算未就绪，消息未发送', 'error')
      return null
    }
    const settled = await settleDoc(activeDocId)
    if (!settled.ok) {
      toast(settled.reason === 'review-mode'
        ? '审阅视图不是交付内容，请先全部接受或全部拒绝后再发送'
        : '文稿未保存，消息未发送', 'error')
      return null
    }
    return {
      docHeadRevision: settled.revision,
      docHeadHash: settled.contentHash,
    }
  }, [activeDocId, settleDoc, toast])

  // ── 落一条新用户消息并发起执行（outbox 执行、确认决策、发问共用） ──
  const dispatchUserMessage = useCallback(
    async (
      convId: string,
      msgId: string,
      text: string,
      attachments: AttachmentBlock[],
      options: { extra?: Record<string, unknown>; selectedSkillIds?: string[] } = {},
    ): Promise<void> => {
      // V2 §6：先结算，再落本地气泡；失败时不留空气泡、不开流、不发帧。
      const assertion = await settleForSend()
      if (assertion === null) return
      const userContent: string | ContentBlock[] =
        attachments.length > 0
          ? [...attachments, ...(text.length > 0 ? [{ type: 'text' as const, text }] : [])]
          : text
      useChatStore.getState().appendMessage(convId, {
        id: msgId,
        role: 'user',
        content: userContent,
        timestamp: Date.now(),
        clientMessageId: msgId,
      })
      useChatStore.getState().initStreaming(convId)
      const extra = options.extra ?? {}
      if (options.selectedSkillIds) {
        runsNeedingSkillSettleRef.current.add(convId)
      }
      wsSendChat(convId, text, attachments, {
        ...extra,
        ...assertion,
        client_message_id: msgId,
      })
    },
    [settleForSend, wsSendChat],
  )

  // ── 历史加载的唯一判定逻辑（幂等：已加载/加载中/有本地消息均不重取） ──
  const ensureHistory = useCallback(
    async (convId: string) => {
      const conv = useChatStore.getState().convStates[convId]
      if (conv?.historyStatus === 'loading' || conv?.historyStatus === 'loaded') return
      if (conv && conv.messages.length > 0) {
        useChatStore.getState().setHistoryStatus(convId, 'loaded')
        return
      }
      await loadMessagesFor(convId)
    },
    [loadMessagesFor],
  )

  const selectConversation = useCallback(
    async (convId: string) => {
      useSessionStore.getState().setActiveConvId(convId)
      useChatStore.getState().markConvAsRead(convId)
      await ensureHistory(convId)
    },
    [ensureHistory],
  )

  // ── 用户发问（统一 landing 建会话 / 会话内 / 流式排队 全分支） ──
  const sendMessage = useCallback(
    async (text: string, attachments: AttachmentBlock[] = []) => {
      // 标题必须用可读文本：正文里的卡片标记是高熵串，不能进标题
      const title = markersToReadable(text).trim()
      const initialConvId = useSessionStore.getState().activeConvId
      if (wsState !== 'ready') {
        if (initialConvId) {
          useChatStore.getState().appendMessage(initialConvId, {
            id: `usr_${Date.now()}`,
            role: 'user',
            content: attachments.length > 0
              ? [...attachments, ...(text.length > 0 ? [{ type: 'text' as const, text }] : [])]
              : text,
            timestamp: Date.now(),
          })
          useChatStore.getState().appendMessage(initialConvId, {
            id: `err_${Date.now()}`,
            role: 'error',
            content: '连接未就绪，消息未发送。请等待连接恢复后重试。',
            timestamp: Date.now(),
          })
        } else {
          toast('连接未就绪，消息未发送。请等待连接恢复后重试。', 'error')
        }
        return
      }
      const sourceKey = initialConvId ?? DRAFT_SESSION_KEY
      const sourceExpertState =
        useSessionStore.getState().expertStates[sourceKey] ?? EMPTY_EXPERT_STATE
      // 先冻结快照；只有入队或实际派发才消费，WS/冷却等守卫拒绝时保留。
      const selectedSkillIds = [...sourceExpertState.selected_skill_ids]
      let convId = initialConvId
      if (!convId) {
        const draftState = sourceExpertState
        let createdExpertState: ExpertState | undefined
        try {
          const res = await fetch(apiUrl('/api/sessions'), {
            method: 'POST',
            headers: {
              Authorization: `Bearer ${token}`,
              'Content-Type': 'application/json',
            },
            // 后端标题上限 200 字符（routes.py create_session 400）：超长任务文本
            // 必须截断，否则 POST 400 落入本地 fallback id，服务端永远查无此会话。
            body: JSON.stringify({
              workspace_id: backendWorkspaceId,
              title: title.slice(0, 200),
              ...(draftState.expert_id ? { expert_id: draftState.expert_id } : {}),
            }),
          })
          if (res.ok) {
            const data = await res.json() as { session_id: string; expert_state?: ExpertState }
            convId = data.session_id
            createdExpertState = data.expert_state
          }
        } catch {}
        if (!convId) {
          convId = `conv_${Date.now()}`
        }
        // 创建会话期间的新选择属于下一轮；本轮快照仅在派发提交点扣减。
        const remainingDraftState =
          useSessionStore.getState().expertStates[DRAFT_SESSION_KEY] ?? EMPTY_EXPERT_STATE
        const consumed = new Set(selectedSkillIds)
        useSessionStore.getState().setExpertState(convId, {
          ...(createdExpertState ?? { ...draftState, ...remainingDraftState }),
          selected_skill_ids: remainingDraftState.selected_skill_ids.filter((id) => !consumed.has(id)),
        })
        useSessionStore.getState().setExpertState(DRAFT_SESSION_KEY, EMPTY_EXPERT_STATE)
        useSessionStore.getState().setActiveConvId(convId)
        // 新会话立即出现在侧边栏，必须带上 workspaceId，否则分组函数
        // (groupedHistoryConversations) 读 c.workspaceId || 'default' 会
        // 把刚创建的会话错放到"默认"分组下，直到下次 list_sessions 刷新才纠正。
        useSessionStore.getState().prependConversation({
          id: convId,
          title: title || '新对话',
          updatedAt: Date.now(),
          active: true,
          workspaceId: backendWorkspaceId,
        })
        // 新会话历史为空是定义使然，直接初始化空会话并标记已加载。否则 ensureHistory
        // 会立即拉取历史：若 POST 失败走了本地 fallback id，GET 404 会触发
        // clearStaleActiveConv 把刚激活的会话置空——表现为「发送后闪一下退回
        // landing、无气泡」，而消息实际已进入后台会话执行。
        useChatStore.getState().setMessages(convId, [])
      }

      const maybeTitle = title
      if (maybeTitle) {
        const hasUserMessage =
          (useChatStore.getState().convStates[convId]?.messages ?? []).some((m) => m.role === 'user')
        // Always persist the first user message as the session title.
        // The optimistic local title may already be the message text, but
        // the backend title must be PATCHed explicitly or it will fall
        // back to "新对话" after the next session list reload.
        if (!hasUserMessage) {
          useSessionStore
            .getState()
            .updateConversations((list) => list.map((c) => (c.id === convId ? { ...c, title: maybeTitle } : c)))
          try {
            const res = await fetch(apiUrl(`/api/sessions/${encodeURIComponent(convId)}`), {
              method: 'PATCH',
              headers: {
                Authorization: `Bearer ${token}`,
                'Content-Type': 'application/json',
              },
              body: JSON.stringify({ title: maybeTitle.slice(0, 200) }),
            })
            if (!res.ok) throw new Error(`HTTP ${res.status}`)
          } catch {}
        }
      }

      // 流式中 → 排队（outbox），由下方 drain effect 在上一条完成后自动执行
      if (useChatStore.getState().convStates[convId]?.isStreaming) {
        const queuedId = `usr_${Date.now()}`
        const pos = useChatStore.getState().enqueueOutbox(convId, {
          id: queuedId,
          text,
          attachments,
          selectedSkillIds,
        })
        useChatStore.getState().setQueued(convId, true, pos)
        consumeSkillSnapshot(sourceKey, selectedSkillIds)
        return
      }

      consumeSkillSnapshot(sourceKey, selectedSkillIds)
      await dispatchUserMessage(convId, `usr_${Date.now()}`, text, attachments, { selectedSkillIds })
    },
    [backendWorkspaceId, dispatchUserMessage, toast, token, wsState],
  )

  // 没有后继 run 时才持久化最新输入选择；读取发生在队列执行时，
  // streaming 期间的新选择不会被旧快照覆盖。
  const settleRunSkillScope = useCallback((convId: string) => {
    runsNeedingSkillSettleRef.current.delete(convId)
    void queueSessionMutation(convId, async () => {
      const version = beginExpertStateSync(convId)
      const current = useSessionStore.getState().expertStates[convId] ?? EMPTY_EXPERT_STATE
      const res = await fetch(apiUrl(`/api/sessions/${encodeURIComponent(convId)}/skills`), {
        method: 'PUT',
        headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
        body: JSON.stringify({ selected_skill_ids: current.selected_skill_ids }),
      })
      if (!res.ok) throw new Error(`HTTP ${res.status}`)
      const data = await res.json() as { selected_skill_ids: string[] }
      commitSelectedSkillIdsSync(convId, version, data.selected_skill_ids)
    }).catch(() => {
      toast('技能状态同步失败，请重试', 'error')
    })
  }, [toast, token])

  // ── outbox drain：上一条执行完毕后自动取下一条执行 ──
  const executeOutboxItem = useCallback(
    (convId: string, item: OutboxItem) => {
      void dispatchUserMessage(convId, item.id, item.text, item.attachments, {
        selectedSkillIds: item.selectedSkillIds,
      })
    },
    [dispatchUserMessage],
  )

  useEffect(() => {
    if (!activeConvId) return
    if (isStreaming) return
    if (wsState !== 'ready') return
    const next = useChatStore.getState().dequeueOutbox(activeConvId)
    if (!next) {
      useChatStore.getState().setQueued(activeConvId, false, 0)
      if (runsNeedingSkillSettleRef.current.has(activeConvId)) {
        settleRunSkillScope(activeConvId)
      }
      return
    }
    // 有后继时直接交接后继快照，绝不先写 [] 再开跑。
    const remaining = useChatStore.getState().peekOutbox(activeConvId).length
    useChatStore.getState().setQueued(activeConvId, remaining > 0, remaining)
    executeOutboxItem(activeConvId, next)
  }, [activeConvId, executeOutboxItem, isStreaming, settleRunSkillScope, wsState])

  // ── 队列管理 ──
  const runQueued = useCallback(
    (itemId: string) => {
      if (!activeConvId) return
      if (isStreaming) {
        const remaining = useChatStore.getState().prioritizeOutbox(activeConvId, itemId)
        useChatStore.getState().setQueued(activeConvId, remaining > 0, remaining)
        return { message: '已调整到下一位执行', tone: 'success' as const }
      }
      if (wsState !== 'ready') {
        return { message: '连接未就绪，暂时无法执行队列任务', tone: 'error' as const }
      }
      const next = useChatStore.getState().takeOutbox(activeConvId, itemId)
      if (!next) return
      const remaining = useChatStore.getState().peekOutbox(activeConvId).length
      useChatStore.getState().setQueued(activeConvId, remaining > 0, remaining)
      executeOutboxItem(activeConvId, next)
    },
    [activeConvId, executeOutboxItem, isStreaming, wsState],
  )

  const deleteQueued = useCallback(
    (itemId: string) => {
      if (!activeConvId) return
      const remaining = useChatStore.getState().removeOutbox(activeConvId, itemId)
      useChatStore.getState().setQueued(activeConvId, remaining > 0, remaining)
      return { message: '已从队列中删除', tone: 'success' as const }
    },
    [activeConvId],
  )

  // ── 风险确认（确认继续/取消任务） ──
  const submitConfirmation = useCallback(
    async (decision: ConfirmationDecision): Promise<void> => {
      if (!activeConvId || wsState !== 'ready' || isStreaming) return
      const text = decision === 'approve' ? '确认继续' : '取消任务'
      await dispatchUserMessage(activeConvId, `usr_${Date.now()}`, text, [], {
        extra: { confirmation_decision: decision },
      })
    },
    [activeConvId, dispatchUserMessage, isStreaming, wsState],
  )

  // ── 失败重试：复用最后一条用户消息的内容重新发起（不重复落消息） ──
  const retryMessage = useCallback(
    async (errorMessageId: string): Promise<void> => {
      if (!activeConvId) return
      const all = useChatStore.getState().convStates[activeConvId]?.messages ?? []
      const errIdx = all.findIndex((m) => m.id === errorMessageId)
      if (errIdx < 0) return
      let lastUser: Message | null = null
      for (let i = errIdx - 1; i >= 0; i -= 1) {
        if (all[i].role === 'user') {
          lastUser = all[i]
          break
        }
      }
      if (!lastUser) return
      const { text, attachments } = splitAttachmentContent(lastUser.content)
      if (wsState !== 'ready') {
        useChatStore.getState().appendMessage(activeConvId, {
          id: `err_${Date.now()}`,
          role: 'error',
          content: '连接未就绪，无法重试发送。请等待连接恢复后再试。',
          timestamp: Date.now(),
        })
        return
      }
      const assertion = await settleForSend()
      if (assertion === null) return
      useChatStore.getState().initStreaming(activeConvId)
      wsSendChat(activeConvId, text, attachments, assertion)
    },
    [activeConvId, settleForSend, wsSendChat, wsState],
  )

  // ── 门控决策：复用原 user entry 重发，不另起本地气泡 ──
  const resendGatedMessage = useCallback(
    (decision?: GateDecision, settle: GateSettle = 'clear'): void => {
      if (!activeConvId) return
      const gate = useChatStore.getState().convStates[activeConvId]?.expertGate
      if (!gate) return
      // 门控决策不是新一轮发送：重发的是同一条已落库消息，不产生新的文稿结算
      // 义务。此前文稿结算前置失败时直接 return 会把用户卡在门控里（甚至
      // REST 专家选择已经生效），因此这里刻意不结算、不让文稿状态阻断决策。
      // docHeadRevision/docHeadHash 为可选断言，缺失时后端按 headless 路径处理。
      useChatStore.getState().initStreaming(activeConvId)
      wsSendChat(activeConvId, gate.text, gate.attachments, {
        client_message_id: gate.clientMessageId ?? undefined,
        ...(decision ? { expert_recommend_decision: decision } : {}),
      })
      // 收尾二选一，两者都会释放 runGate：hint 把候选降级成输入框上方的弱推荐
      //（放行但仍在建议），clear 直接丢弃（已选用其中一位，再摆一排候选是噪音）。
      if (settle === 'hint' && gate.candidates.length > 0) {
        useChatStore.getState().downgradeExpertGate(activeConvId)
      } else {
        useChatStore.getState().clearExpertGate(activeConvId)
      }
    },
    [activeConvId, wsSendChat],
  )

  // ── AskUserQuestion 澄清提交：后端断点续跑 ──
  const clarifySubmit = useCallback(
    (approvalId: string, toolCallId: string, answer: string) => {
      if (!activeConvId) return
      send({
        type: 'tool.clarify',
        conversation_id: activeConvId,
        approval_id: approvalId,
        tool_call_id: toolCallId,
        answer,
      } as WSClientMessage)
      // 答案已回传，后端将解除 await 续跑；立即清除暂停态，让提问卡片消失。
      useChatStore.getState().setClarifyRequest(activeConvId, null)
    },
    [activeConvId, send],
  )

  const abort = useCallback(() => {
    if (activeConvId) {
      send({ type: 'chat.abort', conversation_id: activeConvId } as WSClientMessage)
    }
  }, [activeConvId, send])

  const optimizePrompt = useCallback(
    async (text: string): Promise<string> => {
      const res = await fetch(apiUrl('/api/optimize-prompt'), {
        method: 'POST',
        headers: {
          Authorization: `Bearer ${token}`,
          'Content-Type': 'application/json',
        },
        body: JSON.stringify({ prompt: text }),
      })
      if (!res.ok) {
        const body = await res.text().catch(() => '')
        throw new Error(body || `优化失败（HTTP ${res.status}）`)
      }
      const data = (await res.json()) as { optimized: string }
      return data.optimized
    },
    [token],
  )

  return {
    wsState,
    sendMessage,
    retryMessage,
    resendGatedMessage,
    submitConfirmation,
    clarifySubmit,
    abort,
    runQueued,
    deleteQueued,
    selectConversation,
    ensureHistory,
    optimizePrompt,
  }
}
