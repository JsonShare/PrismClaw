import { useEffect, useRef } from 'react'
import { useChatStore } from '../../stores'
import type { ConvState } from '../../stores/chat'
import type { Message, MessageMetadata } from '../../types'
import { splitAttachmentContent } from '../../lib/chat/attachments'
import { markersToReadable } from '../../lib/chat/inputMarkers'

const GATE_TTL_MS = 30 * 60 * 1000
const EMPTY_MESSAGES: Message[] = []

type GateMessageMetadata = { pendingExpertGate?: boolean | 'expired' }
const EXPIRED_METADATA_PATCH = { pendingExpertGate: 'expired' } as unknown as Partial<MessageMetadata>

function pendingExpertGate(message: Message): boolean | 'expired' | undefined {
  return (message.metadata as GateMessageMetadata | undefined)?.pendingExpertGate
}

function userMessageText(message: Message): string {
  return markersToReadable(splitAttachmentContent(message.content).text).trim()
}

/** Message.timestamp 已由 useSessionLoader 从服务端时间解析为毫秒数，与 Date.parse 同口径。 */
function gateExpiresAt(entry: Message): number {
  return entry.timestamp + GATE_TTL_MS
}

/**
 * 刷新恢复只认**最后一条 user 消息**：门控只可能属于最新一轮。
 * 更早的 pending 标记是未清理的残留（TTL 过期不写后端、用户不决策直接进入下一轮等），
 * 恢复它们会复活幽灵卡，并因摘要优先级高于确认态而压掉确认操作条。
 */
function latestGatedEntry(messages: Message[]): Message | null {
  for (let i = messages.length - 1; i >= 0; i -= 1) {
    const candidate = messages[i]
    if (candidate.role !== 'user') continue
    return pendingExpertGate(candidate) === true ? candidate : null
  }
  return null
}

/** 门控未决时禁止把当前输入作为新一轮发出：runGate 是唯一真相源。 */
export function isExpertGateActive(convId: string): boolean {
  return useChatStore.getState().convStates[convId]?.runGate === 'awaiting_expert_selection'
}

/** 提交被拦截时把已收起的卡片恢复到可决策态。 */
export function restoreDismissedExpertGate(convId: string): void {
  const state = useChatStore.getState()
  const gate = state.convStates[convId]?.expertGate
  if (gate?.status === 'dismissed') {
    state.setExpertGate(convId, { ...gate, status: 'pending' })
  }
}

/**
 * 会话级门控状态机：TTL 过期、刷新恢复都由这里驱动。
 * 权威层只保留 pending 标记；卡片候选与倒计时是前端投影。
 */
export function useExpertGate(convId: string): void {
  const gate = useChatStore((s) => s.convStates[convId]?.expertGate ?? null)
  const hint = useChatStore((s) => s.convStates[convId]?.expertHint ?? null)
  const messages = useChatStore((s) => s.convStates[convId]?.messages ?? EMPTY_MESSAGES)
  const historyStatus = useChatStore((s) => s.convStates[convId]?.historyStatus ?? 'idle')
  const setExpertGate = useChatStore((s) => s.setExpertGate)
  const clearExpertGate = useChatStore((s) => s.clearExpertGate)
  const downgradeExpertGate = useChatStore((s) => s.downgradeExpertGate)
  const clearExpertHint = useChatStore((s) => s.clearExpertHint)
  const mergeMessageMetadata = useChatStore((s) => s.mergeMessageMetadata)
  const restoredRef = useRef<{ convId: string; entryId: string } | null>(null)
  /**
   * 权威层**曾经**把哪些 entry 投影成 pending=true。
   *
   * 只有「true → false」的迁移才能证明「别处已经做过决策」。若某次 sync 直接给出
   * false 而这条 entry 从没被见过 true，那它要么是还没投影到门控标记的快照，要么
   * 是另一处投影缺陷——拿它清卡会让刚弹出的候选在几十毫秒内消失（观感就是「专家
   * 推荐没几秒就没了」，30s 倒计时形同虚设）。所以 false 只对确认过 true 的 entry
   * 生效；从未确认过的，交给 30s 倒计时与服务端放行帧收口。
   */
  const confirmedPendingRef = useRef<Set<string>>(new Set())

  // 超过 30min 只清门控与前端视觉标记，不写 opt_out——用户没有表态。
  useEffect(() => {
    if (!gate) return
    const expire = () => {
      const state = useChatStore.getState()
      const current = state.convStates[convId]?.expertGate
      if (!current || current.entryId !== gate.entryId) return
      const entry = state.convStates[convId]?.messages.find(
        (m) => m.role === 'user' && m.id === current.entryId,
      )
      // 服务端权威状态兜底：另一个标签页完成决策后，事件只发给发起 socket，
      // 本页可能永远收不到广播。sync 把 entry 的 pending_expert_gate=false
      // 投影进权威层后，本地 gate 必须跟上，避免卡到 30min TTL 或重复决策。
      // 这是无广播场景下的最终一致性兜底，不是正常决策路径。
      if (entry) {
        const projection = pendingExpertGate(entry)
        if (projection === true) confirmedPendingRef.current.add(entry.id)
        // 只认「见过 true 之后变 false」的迁移，理由见 confirmedPendingRef 注释。
        else if (projection === false && confirmedPendingRef.current.has(entry.id)) {
          clearExpertGate(convId)
          return
        }
      }
      // 30s 到点：放行由服务端定时器接管（它会立刻起一轮新的 run，chat.start
      // 随后到达）。这里只负责让 UI 让出位置——卡片降级成一行弱推荐，否则输入
      // 区被一块已经不再阻断的卡长期占着。不写 'expired' 标记：此刻服务端仍是
      // pending，prepare 完成覆写后 sync 会给出权威的 false。
      if (current.countdownEndsAt > 0 && Date.now() >= current.countdownEndsAt) {
        downgradeExpertGate(convId)
        return
      }
      if (Date.now() < current.expiresAt) return
      if (entry) mergeMessageMetadata(convId, entry.id, EXPIRED_METADATA_PATCH)
      clearExpertGate(convId)
    }
    expire()
    const timer = window.setInterval(expire, 1000)
    return () => window.clearInterval(timer)
  }, [convId, gate?.entryId, gate?.expiresAt, clearExpertGate, downgradeExpertGate, mergeMessageMetadata])

  // 刷新恢复：候选只随实时帧下发，历史消息只保留 pending 标记。
  useEffect(() => {
    if (historyStatus !== 'loaded' || gate) return
    const entry = latestGatedEntry(messages)
    if (!entry) return
    const expiresAt = gateExpiresAt(entry)
    if (Date.now() >= expiresAt) {
      mergeMessageMetadata(convId, entry.id, EXPIRED_METADATA_PATCH)
      return
    }
    if (restoredRef.current?.convId === convId && restoredRef.current.entryId === entry.id) return
    restoredRef.current = { convId, entryId: entry.id }
    const restored: NonNullable<ConvState['expertGate']> = {
      entryId: entry.id,
      clientMessageId: entry.clientMessageId ?? null,
      text: userMessageText(entry),
      // 历史消息只保留 pending 标记，不携带原始附件 wire 对象；刷新恢复后
      // 重发会丢附件——这是已知的恢复路径限制，不能凭正文猜出附件。
      attachments: [],
      candidates: [],
      status: 'pending',
      // 恢复路径没有服务端倒计时真值：门控帧的 30s 早已走完，重新起一个只会
      // 显示一个假的"剩余 30s"。0 表示「无进行中的倒计时」，卡片据此不渲染秒数。
      countdownEndsAt: 0,
      expiresAt,
    }
    setExpertGate(convId, restored)
  }, [convId, gate, historyStatus, messages, setExpertGate, mergeMessageMetadata])

  // 弱推荐条的**唯一**失效判据：它属于一条 user 消息。只要会话里最后一条 user
  // 消息不是它，就说明用户已经开始了下一轮且没有选它——下一轮的任务未必延续上一轮，
  // 继续挂着只是噪音，移除。「属于哪条消息」由 (entryId, clientMessageId) 共同认定，
  // 原因见下方归属判定；历史已定型却一条 user 消息都找不到时，推荐已无主，同样移除。
  //
  // 为什么判据是「消息」而不是「发送动作」：
  //  · 时机等价。dispatchUserMessage 先 append 本地气泡、再发帧，所以用户按下发送
  //    的那一帧判据就成立，视觉上就是「发出即消失」。
  //  · 但发送可能被前置结算拦下（文稿未保存 / 审阅视图，settleForSend 返回 null），
  //    那时没有任何消息发出，推荐应当保留——以消息为判据自动得到这个正确结果，
  //    以动作触发则会误删。
  //  · 顺带覆盖多端：另一个标签页发了新消息，sync 落下新 user entry 后同样移除。
  //
  // 不能靠 chat.start 清：服务端到点自动放行那一轮本身也发 chat.start，会把刚
  // 生出来的弱条当场抹掉（见 stores/chat.ts resetExecutionState）。
  //
  // 手动 × 与这里共用 clearExpertHint 这一个出口，两条路径落到的状态完全一致：
  // 只清 expertHint，不碰门控、不改选中的专家、不写任何持久化。
  useEffect(() => {
    if (!hint) return
    let latest: Message | null = null
    for (let i = messages.length - 1; i >= 0; i -= 1) {
      if (messages[i].role === 'user') {
        latest = messages[i]
        break
      }
    }
    // 一条 user 消息都没有：正常路径不会发生（归属消息必然在列，哪怕是乐观气泡）。
    // 只有历史已定型仍找不到，才算孤儿（消息被删）——加载窗口内的空表不判，
    // 否则每次重新拉历史都会误清一条刚降级的弱条。
    if (!latest) {
      if (historyStatus === 'loaded') clearExpertHint(convId)
      return
    }
    // 归属判定**必须认两个 id**：乐观消息以客户端 id 入列，服务端 entry 到达后才由
    // applySettledMessages 原地 re-key 成 entryId。只认 entryId 会在 re-key 之前
    // 把刚点完「跳过」降级出来的弱条当场判成过期。
    const owned =
      latest.id === hint.entryId ||
      (hint.clientMessageId !== null && latest.clientMessageId === hint.clientMessageId)
    if (!owned) clearExpertHint(convId)
  }, [convId, hint, messages, historyStatus, clearExpertHint])
}
