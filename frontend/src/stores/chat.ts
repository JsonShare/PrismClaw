import { create } from 'zustand'
import type {
  AttachmentBlock,
  HeartbeatPayload,
  Message,
  RunProjection,
  TaskRuntimeProjection,
  TimelineNode,
} from '../types'
import { nextTimelineState } from '../lib/chat/timelineSync'
import type { TimelineFrame } from '../lib/chat/timelineSync'
import { removeSettledDeliveryErrors, sortMessagesForDisplay } from '../lib/chat/messageOrder'

export interface OutboxItem {
  id: string
  text: string
  attachments: AttachmentBlock[]
  /** 接受本条发送时的技能快照；排队期间的新输入选择不得改写它。 */
  selectedSkillIds: string[]
}

const MAX_CACHED_CONVERSATIONS = 10
const UNREAD_STORAGE_KEY = 'prismclaw:unread'

// ── 单 conv 的完整状态（合并消息 + 流式 + outbox）──
export interface ConvState {
  messages: Message[]
  // 权威层水位：messages 已对齐到的服务端事件 seq。sync 以此作为 after_seq 补差，
  // 只由 setMessages（首次历史）/ applySettledMessages（增量）推进，流式态不得触碰。
  settledSeq: number
  lastAccessAt: number
  // 流式状态（运行时，服务端确认 idle 后由 clearLive 清空）
  // streamingText：当前未结束轮次已流出的自然语言文本（正文候选）。
  // 该轮一旦结束（下一轮开始）或有工具调用，文本即归入 ExecutionTimeline，
  // 正文是否呈现由 selectAnswerText 按「本段是否已在 timeline」判定。
  streamingText: string
  // 当前 streamingText 所属轮次（segmentId）。chat.delta payload 带 segmentId，
  // 变化即代表上一轮已结束、新一轮开始，正文清空重计。
  currentStreamingSegmentId: number
  // P2.4：执行心跳阶段（camelCase HeartbeatPayload），由 set_phase timeline patch 驱动。
  // 承载 executing / generating / waiting_llm 等进度语义。runGate 取代其 awaiting_* 语义。
  phase: HeartbeatPayload | null
  // 最近一次 set_phase patch 的到达时刻（Date.now()）。后端心跳帧只在相位切换/增量
  // 节点发出（elapsedS 是帧到达时的基线值），「已执行 Xs」的秒表由前端按该时刻推进
  // （usePhaseClock）。与 phase 同生命周期：phase 置空处同步置空。
  phaseAt: number | null
  // 本轮执行开始时刻（initStreaming 记下，clearLive 清空）。执行秒表的计时
  // 纪元——心跳帧到达前界面就应计数，若以 phaseAt 为纪元则该窗口内秒表恒为 0。
  runStartedAt: number | null
  // ════ HITL 人机交互状态 —— 单一真相源 ════
  // runGate: run 是否被阻塞等待用户输入。取代 phase.state 的 awaiting_* 语义，
  // clarifyRequest / expertGate 降级为对应 gate 的 payload。
  // runGate 由 resolveRunGate 统一派生，写入 payload 后一律调用它。
  runGate: RunGate
  // AskUserQuestion 人机交互：执行中途暂停时，后端经 tool.clarify_request
  // 注入的待回答提问与提交凭据。仅当 runGate === 'awaiting_clarification' 时有效。
  clarifyRequest: {
    approvalId: string
    toolCallId: string
    questions: Array<Record<string, unknown>>
  } | null
  // 专家推荐门控 payload：本轮需用户从候选中选择专家，决策前不得进入下一轮。
  // runGate 由 resolveRunGate 派生；clearLive 只清叠加层，payload 保留因此 gate 仍有效。
  // 只由用户决策 / 超时过期 / 新门控覆盖三种事件清除。
  expertGate: {
    entryId: string
    clientMessageId: string | null
    text: string
    /** 首轮原始附件；无附件时为空数组。刷新恢复拿不到原始对象，只能是 []。 */
    attachments: AttachmentBlock[]
    candidates: Array<{
      id: string
      kind: string
      name: string
      description: string
      scenarios: string[]
      priority: number
      /** 头像 URL（包内文件的 HTTP 地址）；缺失时卡片回落为字母块。 */
      avatar_url?: string
    }>
    status: 'pending' | 'dismissed' | 'error'
    errorCode?: string
    // 30s 视觉倒计时终点，到 0 只降级弱提示，不发请求、不清 gate。
    countdownEndsAt: number
    // 30min 真实过期线，由 entry.timestamp + GATE_TTL_MS 得出。
    expiresAt: number
  } | null
  // 门控降级后的弱推荐：同一条 user 消息、同一批候选，但不再阻断输入。
  // 到点自动放行（后端定时器）、点「跳过」、以及服务端 release 后到达的
  // chat.start 都会把 expertGate 降级到这里；点候选 ＝ 选中该专家（影响后续
  // 轮次，本轮已在跑），选完即清。
  //
  // 生命周期：实例属于 entryId 那一条 user 消息，只有两个出口，且落到同一状态
  // （expertHint = null，不碰门控 / 不改选中专家 / 不写持久化）：
  //  ① 用户点末尾的 × —— 手动关闭这一条，不是永久静音，下一轮仍可被推荐；
  //  ② 会话里最后一条 user 消息不再是 entryId（用户没选就发了新消息）——自动移除，
  //     判据与时机见 hooks/chat/useExpertGate.ts。
  expertHint: {
    entryId: string
    // 归属消息的客户端 id。前端乐观消息先以客户端 id 入列，服务端 entry 到达后
    // 才由 applySettledMessages 原地 re-key 成 entryId——两个 id 在 re-key 前后
    // 交替出现，只认其中一个会把「刚点完跳过」误判成「用户已经发了新消息」。
    clientMessageId: string | null
    candidates: NonNullable<ConvState['expertGate']>['candidates']
  } | null
  // clarifySession: 用户在 ClarifyCard 内的选择态（selectedAnswers / currentQuestionIndex）。
  // 上提到 store 让刷新后能恢复半完成的选择流程。与 clarifyRequest 同生命周期——
  // runGate 切走时同步清空。
  clarifySession: {
    selectedAnswers: Record<number, Set<string>>
    currentQuestionIndex: number
  } | null
  // 已澄清（AskUserQuestion 已由用户回答/跳过）的 assistant 消息 id 集合。
  // 置于 conv 级而非组件局部状态，是因为回落解析路径（从持久化 messages 读取
  // AskUserQuestion）与 chat.done 落库发生在不同模块：落库时必须能标记消息，
  // 否则回合结束后卡片会因双真相源而复现。
  clarifiedMsgIds: string[]
  isStreaming: boolean
  isQueued: boolean
  queuePosition: number
  activeTaskRuntime: TaskRuntimeProjection | null
  activeTaskRuntimeEventSeq: number
  activeTaskRuntimeIdempotencyKey: string | null
  // 执行时间线：快照整体替换 + patch best-effort 合并（P3 起无序号光标，
  // 自愈由 task.runtime 快照帧 / run.snapshot 整体替换驱动）。
  timeline: TimelineNode[]
  // outbox
  outbox: OutboxItem[]
  // 发问置顶指令：用户经真实发送链路 append 一条 user 消息时记录其 id，
  // 由 ChatArea 在「消息已渲染且历史加载完成」后消费（执行置顶并清除）。
  // 置于 store 而非组件内 diff 探测的原因：landing 首次发问时 appendMessage
  // 必然落在 history fetch（isLoadingHistory）窗口内，任何「比较前后消息
  // 列表」的组件内启发式都无法区分「刚发送」与「历史回填」——但发送动作
  // 本身知道答案。历史回填走 setMessages（整体替换），不会产生该指令。
  pinRequest: { messageId: string } | null
  // 历史消息加载状态（per-conv）。此前该状态是 ChatPage 本地 useState
  // （loadingHistoryFor），与 messages（store）分离成两个真相源——组件只能
  // 猜测历史是否稳定，是置顶被吞 bug 的温床。唯一写入方是 loadMessagesFor。
  historyStatus: 'idle' | 'loading' | 'loaded'
  // 最近一次叠加层清空时刻（sync 确认 idle → clearLive 记下）。用于识别
  // 收尾竞态中迟到的 run.snapshot 旧帧：快照在收尾前生成、入队后在
  // done 之后被处理，若无守卫会把已定稿的会话重新拉回流式态（执行过程
  // timeline 复活到已定稿 assistant 消息下方——层次错乱）。仅前端本地时钟，
  // 不做跨端时钟比较；窗口短（见 hydrateRun 守卫），误拦由后端周期快照自愈。
  lastSettledAt: number | null
}

export type RunGate = 'awaiting_clarification' | 'awaiting_confirmation' | 'awaiting_expert_selection' | null

/**
 * runGate 是唯一真相源，值由当前 payload 派生，禁止各处手写条件。
 * 优先级即阻断顺序：澄清未答 → 专家未选 → 风险未确认。三者都是「run 停在原地等用户」，
 * 前端任何地方要判断「在等用户」都必须读 runGate，不得再从 task.state 二次派生。
 */
function resolveRunGate(
  conv: Pick<ConvState, 'clarifyRequest' | 'expertGate' | 'activeTaskRuntime'>,
): RunGate {
  if (conv.clarifyRequest) return 'awaiting_clarification'
  if (conv.expertGate) return 'awaiting_expert_selection'
  if (conv.activeTaskRuntime?.task?.state === 'awaiting_confirmation') return 'awaiting_confirmation'
  return null
}

// ── 从 localStorage 恢复未读状态 ──
function loadUnread(): Set<string> {
  try {
    const raw = localStorage.getItem(UNREAD_STORAGE_KEY)
    if (raw) return new Set(JSON.parse(raw))
  } catch { /* ignore */ }
  return new Set()
}

function saveUnread(unread: Set<string>): void {
  try {
    localStorage.setItem(UNREAD_STORAGE_KEY, JSON.stringify([...unread]))
  } catch { /* ignore */ }
}

// ── LRU 淘汰（操作 convStates）──
// 正在 streaming 的 conv 永不淘汰，防止流式状态丢失
function evictLeastRecentlyAccessed(
  convStates: Record<string, ConvState>,
  protectedConvId?: string,
): Record<string, ConvState> {
  const keys = Object.keys(convStates)
  if (keys.length <= MAX_CACHED_CONVERSATIONS) return convStates

  let lruKey: string | null = null
  let lruAt = Number.POSITIVE_INFINITY
  for (const key of keys) {
    if (key === protectedConvId) continue
    if (convStates[key]?.isStreaming) continue
    const at = convStates[key]?.lastAccessAt ?? 0
    if (at < lruAt) {
      lruAt = at
      lruKey = key
    }
  }
  if (lruKey === null) return convStates

  const next = { ...convStates }
  delete next[lruKey]
  return next
}

// ── 确保 convStates[convId] 存在 ──
function ensureConv(convStates: Record<string, ConvState>, convId: string): ConvState {
  return convStates[convId] ?? {
    messages: [],
    settledSeq: 0,
    lastAccessAt: Date.now(),
    streamingText: '',
    currentStreamingSegmentId: 0,
    phase: null,
    phaseAt: null,
    runStartedAt: null,
    runGate: resolveRunGate({ clarifyRequest: null, expertGate: null, activeTaskRuntime: null }),
    clarifyRequest: null,
    expertGate: null,
    expertHint: null,
    clarifySession: null,
    clarifiedMsgIds: [],
    isStreaming: false,
    isQueued: false,
    queuePosition: 0,
    activeTaskRuntime: null,
    activeTaskRuntimeEventSeq: 0,
    activeTaskRuntimeIdempotencyKey: null,
    timeline: [],
    outbox: [],
    pinRequest: null,
    historyStatus: 'idle',
    lastSettledAt: null,
  }
}


// ═══════════════════════════════════════════════════════════════
// Store 类型定义
// ═══════════════════════════════════════════════════════════════

interface ChatState {
  convStates: Record<string, ConvState>
  unreadConvIds: Set<string>
}

interface ChatActions {
  // ── 消息操作（convId 第一参数）──
  // opts.settledSeq 仅用于首次历史加载：把权威水位对齐到服务端已返回的最大 seq。
  setMessages: (convId: string, messages: Message[], opts?: { settledSeq?: number }) => void
  // 增量补差：user 消息按 clientMessageId 原地 re-key；合并后按 turnOrder
  // 恢复跨轮位置，同轮按 seq 稳定排序；水位只由 seq 推进。
  applySettledMessages: (convId: string, messages: Message[], settledSeq: number) => void
  setHistoryStatus: (convId: string, status: ConvState['historyStatus']) => void
  appendMessage: (convId: string, message: Message) => void
  // 按 id 归一：同 id 已存在则原地替换，否则追加。用于让权威消息（chat.done
  // 的最终正文）取代本地合成的占位消息，而不是并列成第二条重复回答。
  upsertMessage: (convId: string, message: Message) => void
  clearPinRequest: (convId: string) => void
  setMessageFeedback: (convId: string, messageId: string, vote: 'up' | 'down' | null) => void
  mergeMessageMetadata: (convId: string, messageId: string, patch: Partial<NonNullable<Message['metadata']>>) => void

  // ── 流式操作（convId 第一参数）──
  initStreaming: (convId: string) => void
  // 幂等全量重建：用服务端 RunProjection（sync 的 run 字段或 run.snapshot 帧）
  // 覆盖 streaming 运行态，
  // 刷新/重连后的唯一重放入口（取代旧 restoreRunning 的「仅重挂内存中会话」）。
  // 整体替换而非 merge；ConvState.streaming* 自此被视为纯缓存，可随时丢弃重建。
  hydrateRun: (convId: string, run: RunProjection) => void
  // chat.start 事件：无条件清掉上一轮残留的 timeline / runtime / phase，
  // 并 set isStreaming=true。早于所有 task.timeline / task.runtime / chat.delta。
  resetExecutionState: (convId: string) => void
  appendDelta: (convId: string, delta: string, segmentId?: number) => void
  setClarifyRequest: (convId: string, req: ConvState['clarifyRequest']) => void
  setExpertGate: (convId: string, gate: ConvState['expertGate']) => void
  clearExpertGate: (convId: string) => void
  // 门控 → 弱推荐：清掉阻断态（runGate 随之释放），候选挪到输入框上方的一行。
  // 到点降级与「跳过」都走这里；已选用其中一位时用 clearExpertGate 直接丢弃。
  downgradeExpertGate: (convId: string) => void
  clearExpertHint: (convId: string) => void
  setClarifySession: (convId: string, session: ConvState['clarifySession']) => void
  markMsgClarified: (convId: string, msgId: string) => void
  setQueued: (convId: string, queued: boolean, position?: number) => void
  setTaskRuntime: (
    convId: string,
    projection: TaskRuntimeProjection | null,
    eventSeq: number,
    idempotencyKey: string,
  ) => void
  // 应用一帧 task.timeline（快照整体替换 / patch best-effort 合并），由纯函数 nextTimelineState 承担。
  applyTimelineFrame: (convId: string, frame: TimelineFrame) => void
  // 清空流式叠加层。唯一触发条件是 sync 返回 run_state="idle"（或会话已删除），
  // 不再由本地看门狗/chat.done 直接判决收尾。
  clearLive: (convId: string) => void

  // ── outbox（convId 第一参数）──
  enqueueOutbox: (convId: string, item: OutboxItem) => number
  dequeueOutbox: (convId: string) => OutboxItem | null
  takeOutbox: (convId: string, itemId: string) => OutboxItem | null
  removeOutbox: (convId: string, itemId: string) => number
  prioritizeOutbox: (convId: string, itemId: string) => number
  peekOutbox: (convId: string) => OutboxItem[]

  // ── 生命周期 ──
  touchConversation: (convId: string) => void
  dropConversation: (convId: string) => void

  // ── 未读状态 ──
  markConvAsRead: (convId: string) => void
  markConvAsUnread: (convId: string) => void
}

type ChatStore = ChatState & ChatActions

// ═══════════════════════════════════════════════════════════════
// Store 实现
// ═══════════════════════════════════════════════════════════════

export const useChatStore = create<ChatStore>((set, get) => ({
  convStates: {},
  unreadConvIds: loadUnread(),

  // ── 消息操作 ──

  setMessages: (convId, messages, opts) =>
    set((state) => {
      const conv = ensureConv(state.convStates, convId)
      const nextConv: ConvState = {
        ...conv,
        messages: sortMessagesForDisplay(messages),
        // opts 存在才写水位：历史回填之外的调用（如 history_reset 清空）自行传 0。
        ...(opts?.settledSeq !== undefined ? { settledSeq: opts.settledSeq } : {}),
        lastAccessAt: Date.now(),
        historyStatus: 'loaded',
      }
      const nextStates = { ...state.convStates, [convId]: nextConv }
      return {
        convStates: evictLeastRecentlyAccessed(nextStates, convId),
      }
    }),

  applySettledMessages: (convId, messages, settledSeq) =>
    set((state) => {
      const conv = ensureConv(state.convStates, convId)
      const tombstoneIds = new Set(
        messages.filter((m) => m.projectionTombstone).map((m) => m.id),
      )
      const nextMessages = conv.messages.filter((m) => !tombstoneIds.has(m.id))
      // 墓碑会改变数组下标，必须在删除之后重建全部索引。
      const indexById = new Map(nextMessages.map((m, i) => [m.id, i]))
      // 本地乐观提问按 clientMessageId 建索引：服务端 user 消息首次出现时原地
      // re-key（换成服务端 id + seq），避免同一提问在列表里出现两个气泡。
      const indexByClientId = new Map<string, number>()
      nextMessages.forEach((m, i) => {
        if (m.clientMessageId) indexByClientId.set(m.clientMessageId, i)
      })
      for (const message of messages) {
        if (message.projectionTombstone) continue
        const localIdx = message.clientMessageId
          ? indexByClientId.get(message.clientMessageId)
          : undefined
        if (localIdx !== undefined && nextMessages[localIdx].id !== message.id) {
          const prev = nextMessages[localIdx]
          nextMessages[localIdx] = {
            ...message,
            metadata:
              prev.metadata || message.metadata
                ? { ...(prev.metadata ?? {}), ...(message.metadata ?? {}) }
                : undefined,
          }
          indexById.set(message.id, localIdx)
          continue
        }
        const idx = indexById.get(message.id)
        if (idx === undefined) {
          indexById.set(message.id, nextMessages.length)
          nextMessages.push(message)
        } else {
          // 服务端消息已存在：正文/时间线/服务端元数据以本次为准，但客户端
          // 旁路元数据（referenceSources / followupQuestions 等不落树、只经
          // WS 帧下发）必须保留——反馈等操作会给同一条消息抬高 seq，导致它
          // 被再次返回；整体替换会把这类本地元数据冲掉。
          const prev = nextMessages[idx]
          nextMessages[idx] = {
            ...message,
            metadata:
              prev.metadata || message.metadata
                ? { ...(prev.metadata ?? {}), ...(message.metadata ?? {}) }
                : undefined,
          }
        }
      }
      const dedupedMessages = removeSettledDeliveryErrors(nextMessages, messages)
      const newestSystemFailure = new Map<number, { id: string; seq: number }>()
      for (const m of dedupedMessages) {
        if (
          m.role !== 'system'
          || !m.id.startsWith('delivery_failure:')
          || m.turnOrder === undefined
        ) continue
        const seq = m.seq ?? 0
        const prev = newestSystemFailure.get(m.turnOrder)
        if (!prev || seq >= prev.seq) newestSystemFailure.set(m.turnOrder, { id: m.id, seq })
      }
      const finalMessages = dedupedMessages.filter((m) => {
        if (
          m.role !== 'system'
          || !m.id.startsWith('delivery_failure:')
          || m.turnOrder === undefined
        ) return true
        return newestSystemFailure.get(m.turnOrder)?.id === m.id
      })
      // turnOrder 是跨轮显示键；seq 只决定同轮内的稳定顺序和同步水位。
      const ordered = sortMessagesForDisplay(finalMessages)
      const nextConv: ConvState = {
        ...conv,
        messages: ordered,
        // 水位只增不减：乱序/重复响应不得让客户端回退。
        settledSeq: Math.max(conv.settledSeq, settledSeq),
        lastAccessAt: Date.now(),
      }
      const nextStates = { ...state.convStates, [convId]: nextConv }
      return {
        convStates: evictLeastRecentlyAccessed(nextStates, convId),
      }
    }),

  setHistoryStatus: (convId, status) =>
    set((state) => {
      const conv = state.convStates[convId]
      if (!conv || conv.historyStatus === status) return state
      return {
        convStates: {
          ...state.convStates,
          [convId]: { ...conv, historyStatus: status },
        },
      }
    }),

  appendMessage: (convId, message) =>
    set((state) => {
      const conv = ensureConv(state.convStates, convId)
      const nextConv: ConvState = {
        ...conv,
        messages: [...conv.messages, message],
        lastAccessAt: Date.now(),
        // 用户真实发问 → 记录置顶指令（历史回填/助手落库/error 消息不产生）
        ...(message.role === 'user' ? { pinRequest: { messageId: message.id } } : {}),
      }
      const nextStates = { ...state.convStates, [convId]: nextConv }
      return {
        convStates: evictLeastRecentlyAccessed(nextStates, convId),
      }
    }),

  upsertMessage: (convId, message) =>
    set((state) => {
      const conv = ensureConv(state.convStates, convId)
      const idx = conv.messages.findIndex((m) => m.id === message.id)
      const messages =
        idx >= 0
          ? conv.messages.map((m, i) => (i === idx ? message : m))
          : [...conv.messages, message]
      const nextConv: ConvState = {
        ...conv,
        messages,
        lastAccessAt: Date.now(),
        // 与 appendMessage 同口径：仅真实用户发问才记置顶指令。
        ...(message.role === 'user' ? { pinRequest: { messageId: message.id } } : {}),
      }
      const nextStates = { ...state.convStates, [convId]: nextConv }
      return {
        convStates: evictLeastRecentlyAccessed(nextStates, convId),
      }
    }),

  clearPinRequest: (convId) =>
    set((state) => {
      const conv = state.convStates[convId]
      if (!conv || !conv.pinRequest) return state
      return {
        convStates: {
          ...state.convStates,
          [convId]: { ...conv, pinRequest: null },
        },
      }
    }),

  setMessageFeedback: (convId, messageId, vote) =>
    set((state) => {
      const conv = state.convStates[convId]
      if (!conv) return state
      const nextMessages = conv.messages.map((m) => {
        if (m.id !== messageId) return m
        return { ...m, metadata: { ...(m.metadata ?? {}), feedback: vote } }
      })
      return {
        convStates: {
          ...state.convStates,
          [convId]: { ...conv, messages: nextMessages },
        },
      }
    }),

  mergeMessageMetadata: (convId, messageId, patch) =>
    set((state) => {
      const conv = state.convStates[convId]
      if (!conv) return state
      const nextMessages = conv.messages.map((m) => {
        if (m.id !== messageId) return m
        return { ...m, metadata: { ...(m.metadata ?? {}), ...patch } }
      })
      return {
        convStates: {
          ...state.convStates,
          [convId]: { ...conv, messages: nextMessages },
        },
      }
    }),

  // ── outbox ──

  enqueueOutbox: (convId, item) => {
    set((state) => {
      const conv = ensureConv(state.convStates, convId)
      const nextConv: ConvState = { ...conv, outbox: [...conv.outbox, item] }
      return { convStates: { ...state.convStates, [convId]: nextConv } }
    })
    const next = get().convStates[convId]?.outbox ?? []
    return next.length
  },

  dequeueOutbox: (convId) => {
    const conv = get().convStates[convId]
    if (!conv || conv.outbox.length === 0) return null
    const [head, ...rest] = conv.outbox
    set((state) => {
      const c = state.convStates[convId]
      if (!c) return state
      return { convStates: { ...state.convStates, [convId]: { ...c, outbox: rest } } }
    })
    return head ?? null
  },

  takeOutbox: (convId, itemId) => {
    const conv = get().convStates[convId]
    if (!conv || conv.outbox.length === 0) return null
    const target = conv.outbox.find((item) => item.id === itemId)
    if (!target) return null
    set((state) => {
      const c = state.convStates[convId]
      if (!c) return state
      return {
        convStates: {
          ...state.convStates,
          [convId]: { ...c, outbox: c.outbox.filter((item) => item.id !== itemId) },
        },
      }
    })
    return target
  },

  removeOutbox: (convId, itemId) => {
    set((state) => {
      const conv = state.convStates[convId]
      if (!conv) return state
      return {
        convStates: {
          ...state.convStates,
          [convId]: { ...conv, outbox: conv.outbox.filter((item) => item.id !== itemId) },
        },
      }
    })
    return get().convStates[convId]?.outbox.length ?? 0
  },

  prioritizeOutbox: (convId, itemId) => {
    set((state) => {
      const conv = state.convStates[convId]
      if (!conv) return state
      const index = conv.outbox.findIndex((item) => item.id === itemId)
      if (index <= 0) return state
      const target = conv.outbox[index]
      const nextOutbox = [target, ...conv.outbox.slice(0, index), ...conv.outbox.slice(index + 1)]
      return {
        convStates: {
          ...state.convStates,
          [convId]: { ...conv, outbox: nextOutbox },
        },
      }
    })
    return get().convStates[convId]?.outbox.length ?? 0
  },

  peekOutbox: (convId) => get().convStates[convId]?.outbox ?? [],

  // ── 生命周期 ──

  touchConversation: (convId) =>
    set((state) => {
      const conv = state.convStates[convId]
      if (!conv) return state
      return {
        convStates: {
          ...state.convStates,
          [convId]: { ...conv, lastAccessAt: Date.now() },
        },
      }
    }),

  dropConversation: (convId) =>
    set((state) => {
      const convStates = { ...state.convStates }
      delete convStates[convId]
      const unreadConvIds = new Set(state.unreadConvIds)
      unreadConvIds.delete(convId)
      saveUnread(unreadConvIds)
      return { convStates, unreadConvIds }
    }),

  // ── 流式操作 ──

  initStreaming: (convId) =>
    set((state) => {
      const conv = ensureConv(state.convStates, convId)
      // 已经处于 streaming 状态，不要再重置（防止多 delta 场景下反复清零）
      if (conv.isStreaming) return state
      // 只重置文本流式状态，保留 activeTaskRuntime 和 timeline。
      // 后端在 LLM 输出文本前会先发送 task.runtime 和 task.timeline
      // （推理、工具调用），如果在 chat.delta 时清空它们会导致执行过程丢失。
      // 这些字段在 clearLive（sync 确认 idle）时统一清理。
      // expertGate 的生命周期只由三处负责：chat.start 帧、用户决策、30s 倒计时。
      // 这里绝不能清——initStreaming 由第一条 delta 触发，而门控帧与 delta 谁先到
      // 没有保证；一旦在这里置 null，刚到达的候选卡会在几十毫秒内凭空消失，
      // 表现为「专家推荐没几秒就没了」，且 30s 倒计时形同虚设。
      const nextConv: ConvState = {
        ...conv,
        streamingText: '',
        currentStreamingSegmentId: 0,
        phase: null,
        phaseAt: null,
        // 本轮计时纪元：只在进入 streaming 的那一次记下（上面的 isStreaming 守卫
        // 保证多 delta 场景不重置），供 usePhaseClock 从任务发起时刻起计数。
        runStartedAt: Date.now(),
        clarifyRequest: null,
        clarifySession: null,
        isStreaming: true,
        isQueued: false,
        queuePosition: 0,
      }
      return {
        convStates: {
          ...state.convStates,
          [convId]: { ...nextConv, runGate: resolveRunGate(nextConv) },
        },
      }
    }),

  // 幂等全量重建（P2）：用后端 RunProjection 整体替换 streaming 运行态。
  // 与 initStreaming 的关键差异——initStreaming 保留既有 timeline/runtime，
  // 而 hydrateRun 假定 ConvState 是「可随时丢弃的纯缓存」：把后端权威快照
  // （streaming_text / timeline_nodes / task_runtime / phase / phase_at）
  // 全量覆盖，绝不 merge，避免与内存残留互相污染。timeline 自愈由后端高频
  // 快照帧（task.runtime 携带 timeline_snapshot / phase 窗口的 run.snapshot）驱动。
  hydrateRun: (convId, run) =>
    set((state) => {
      const base = ensureConv(state.convStates, convId)
      // 守卫判据（OR 短路）：
      //   A) 时间窗口：定稿后 <1.5s 内的帧一律不接 —— 兜底 run.snapshot 迟到；
      //   B) 内容收敛：authority 层最后一条是完整 assistant（有正文、非 interrupted）
      //      → run 已定稿，不管 run_state 说什么都不应复活 —— 堵住 sync 竞态。
      if (!base.isStreaming) {
        // A) 时间窗口兜底
        const settledRecent =
          base.lastSettledAt !== null &&
          Date.now() - base.lastSettledAt < 1500
        // B) 内容收敛检查 —— 权威层最后一条是完整 assistant
        const lastMsg = base.messages[base.messages.length - 1]
        const contentText =
          typeof lastMsg?.content === 'string'
            ? lastMsg.content.trim()
            : Array.isArray(lastMsg?.content)
              ? (lastMsg.content as unknown[]).length > 0
                ? '[blocks]'
                : ''
              : ''
        const isConverged =
          lastMsg?.role === 'assistant' &&
          contentText.length > 0 &&
          !lastMsg.metadata?.interrupted
        if (settledRecent || isConverged) {
          return {}
        }
      }
      const phase: HeartbeatPayload | null = run.phase
        ? { state: run.phase as HeartbeatPayload['state'], elapsedS: 0 }
        : null
      const nextConv: ConvState = {
        ...base,
        isStreaming: true,
        streamingText: run.streaming_text ?? '',
        // 恢复实时正文归属：否则首个 delta 会被误判为「换段」而丢弃半段正文。
        currentStreamingSegmentId: run.streaming_segment ?? 0,
        timeline: (run.timeline_nodes ?? []) as TimelineNode[],
        // 后端无有效 runtime 投影时返回空对象 {}，此处归一为 null 以信守
        // `TaskRuntimeProjection | null` 契约（消费方虽多为可选链，不因 {} 崩溃）。
        activeTaskRuntime:
          run.task_runtime && Object.keys(run.task_runtime).length > 0
            ? (run.task_runtime as TaskRuntimeProjection)
            : null,
        activeTaskRuntimeEventSeq: 0,
        activeTaskRuntimeIdempotencyKey: null,
        phase,
        phaseAt: run.phase_at ?? null,
        // 计时纪元：优先沿用本 conv 已有的 run-start（initStreaming 记下的真值）；
        // 仅在缺失时（刷新/重连后的全新 convState）才取后端 phase 起始 epoch 或当下。
        // 不能无条件取 phase_at——否则 phase 窗口周期下发的 run.snapshot 会把执行
        // 秒表每次都重置到 phase 起点（握手回归）。
        runStartedAt: base.runStartedAt ?? (run.phase_at ?? Date.now()),
        // 澄清快照重建：后端 pending_clarification 非空说明 run 正因
        // AskUserQuestion 暂停等待作答（等待无超时，仅用户提交恢复）。
        // 刷新/重连/切菜单回来后必须凭 approvalId/toolCallId 重建提交凭据，
        // 否则提问卡片消失、run 永久卡死在等待；已作答/作废时后端置 null。
        // clarifySession：同 approvalId 时保留用户半完成的选择态（run.snapshot 每 15s
        // 到达一次，不能每次都清）；新请求到达时（approvalId 变了）才重置。
        clarifyRequest: run.clarification
          ? {
              approvalId: run.clarification.approval_id,
              toolCallId: run.clarification.tool_call_id,
              questions: Array.isArray(run.clarification.questions)
                ? run.clarification.questions
                : [],
            }
          : null,
        clarifySession: run.clarification
          && base.clarifyRequest?.approvalId === run.clarification.approval_id
            ? base.clarifySession ?? { selectedAnswers: {}, currentQuestionIndex: 0 }
            : null,
        isQueued: false,
        queuePosition: 0,
        lastAccessAt: Date.now(),
      }
      return {
        convStates: {
          ...state.convStates,
          [convId]: { ...nextConv, runGate: resolveRunGate(nextConv) },
        },
      }
    }),

  // chat.start：无条件清掉上一轮残留的执行过程状态（timeline / runtime / phase /
  // 正文缓冲），并 set isStreaming=true 记下游式纪元。后端保证 chat.start 在所有
  // task.timeline / task.runtime / chat.delta 之前发出。
  //
  // 与 initStreaming 的关系：
  //   - chat.start（本方法）清空正文缓冲：新任务从 segment 1 重新开始，若保留上一
  //     run 的 streamingText/currentStreamingSegmentId，首段文本会被误判为「同段续写」
  //     而拼在旧内容后面。
  //   - initStreaming（chat.delta 触发）只在 isStreaming=false 时重置，保留 timeline
  //     等字段——怕清掉 chat.start 之后、chat.delta 之前已到达的 task.timeline 帧。
  //     chat.start 先于 task.timeline 到达，保证旧残留已被彻底清掉。
  resetExecutionState: (convId) =>
    set((state) => {
      const conv = ensureConv(state.convStates, convId)
      // chat.start = 新 run 启动 → 所有 HITL gate 必然关闭。门控若还挂着候选，
      // 说明这一轮是服务端到点自动放行的（本地倒计时可能被后台标签页节流，
      // 迟于这一刻），候选降级为弱推荐而不是丢掉；没有门控时沿用已有弱条，
      // 它的失效由 useExpertGate 按「所属消息是否仍是最后一条」判定。
      const gate = conv.expertGate
      const nextConv: ConvState = {
        ...conv,
        // 清执行过程残留
        timeline: [],
        streamingText: '',
        currentStreamingSegmentId: 0,
        activeTaskRuntime: null,
        activeTaskRuntimeEventSeq: 0,
        activeTaskRuntimeIdempotencyKey: null,
        phase: null,
        phaseAt: null,
        // 重置计时纪元
        runStartedAt: Date.now(),
        clarifyRequest: null,
        expertGate: null,
        // 有门控就以它为准降级，否则沿用已有弱条（见上方注释）。
        expertHint:
          gate && gate.candidates.length > 0
            ? {
                entryId: gate.entryId,
                clientMessageId: gate.clientMessageId,
                candidates: gate.candidates,
              }
            : conv.expertHint,
        clarifySession: null,
        // 进入 streaming（chat.start 意味着新任务已启动）
        isStreaming: true,
        isQueued: false,
        queuePosition: 0,
        // 新回合启动：解除收尾防复活窗口，放行本回合的快照帧
        lastSettledAt: null,
      }
      return {
        convStates: {
          ...state.convStates,
          [convId]: { ...nextConv, runGate: resolveRunGate(nextConv) },
        },
      }
    }),

  appendDelta: (convId, delta, segmentId) =>
    set((state) => {
      const conv = state.convStates[convId]
      if (!conv) return state
      // segmentId 变了 → 进入新迭代轮次：上一轮已结束，其文本随下一次 timeline
      // snapshot 进入 ExecutionTimeline（过程过语），正文区清空让新一轮重新开始。
      const segChanged = segmentId !== undefined && segmentId !== conv.currentStreamingSegmentId
      return {
        convStates: {
          ...state.convStates,
          [convId]: {
            ...conv,
            streamingText: segChanged ? delta : conv.streamingText + delta,
            currentStreamingSegmentId: segChanged ? segmentId! : conv.currentStreamingSegmentId,
            isStreaming: true,
          },
        },
      }
    }),

  setClarifyRequest: (convId, req) =>
    set((state) => {
      const conv = state.convStates[convId]
      if (!conv) return state
      // clarifySession 同生命周期：新请求到达时同步初始化为空，
      // 用户选择态在 useClarifyFlow 内更新、runGate 切走时自动清。
      const nextConv: ConvState = {
        ...conv,
        clarifyRequest: req,
        clarifySession: req
          ? { selectedAnswers: {}, currentQuestionIndex: 0 }
          : null,
        // phase 保留——它承载 executing/generating 进度语义，不是 HITL gate。
      }
      return {
        convStates: {
          ...state.convStates,
          [convId]: { ...nextConv, runGate: resolveRunGate(nextConv) },
        },
      }
    }),

  // 专家门控写入：门控帧可能早于任何 chat.start 到达（刷新恢复路径），故 ensureConv。
  // 新门控到达即整体覆盖旧门控，runGate 由 resolveRunGate 统一派生。
  setExpertGate: (convId, gate) =>
    set((state) => {
      const conv = ensureConv(state.convStates, convId)
      const nextConv: ConvState = {
        ...conv,
        expertGate: gate,
        lastAccessAt: Date.now(),
      }
      return {
        convStates: {
          ...state.convStates,
          [convId]: { ...nextConv, runGate: resolveRunGate(nextConv) },
        },
      }
    }),

  clearExpertGate: (convId) =>
    set((state) => {
      const conv = state.convStates[convId]
      if (!conv || !conv.expertGate) return state
      const nextConv: ConvState = { ...conv, expertGate: null }
      return {
        convStates: {
          ...state.convStates,
          [convId]: { ...nextConv, runGate: resolveRunGate(nextConv) },
        },
      }
    }),

  downgradeExpertGate: (convId) =>
    set((state) => {
      const conv = state.convStates[convId]
      const gate = conv?.expertGate
      if (!conv || !gate) return state
      // 候选为空（刷新恢复路径：历史消息只留 pending 标记）时没有可推荐的东西，
      // 降级即清空——留一个空条只会让人以为界面坏了。
      const nextConv: ConvState = {
        ...conv,
        expertGate: null,
        expertHint:
          gate.candidates.length > 0
            ? {
                entryId: gate.entryId,
                clientMessageId: gate.clientMessageId,
                candidates: gate.candidates,
              }
            : null,
      }
      return {
        convStates: {
          ...state.convStates,
          [convId]: { ...nextConv, runGate: resolveRunGate(nextConv) },
        },
      }
    }),

  // 弱推荐条的唯一出口：手动点 ×、发送新消息后自动移除、选中专家后收尾三条路径
  // 都走这里，保证落到的状态完全一致（只置 null，幂等）。任何一条路径另写一份
  // 清理逻辑，迟早会出现「关掉了但还是拦着」或「移除了却留下残留字段」。
  clearExpertHint: (convId) =>
    set((state) => {
      const conv = state.convStates[convId]
      if (!conv || !conv.expertHint) return state
      return { convStates: { ...state.convStates, [convId]: { ...conv, expertHint: null } } }
    }),

  // clarifySession: 用户在 ClarifyCard 内的选择态更新。与 clarifyRequest 独立
  // 写入（不需要清 runGate），但 clarifyRequest 变化时 setClarifyRequest 会重置它。
  setClarifySession: (
    convId: string,
    session: ConvState['clarifySession'],
  ) =>
    set((state) => {
      const conv = state.convStates[convId]
      if (!conv) return state
      return {
        convStates: {
          ...state.convStates,
          [convId]: { ...conv, clarifySession: session },
        },
      }
    }),

  markMsgClarified: (convId, msgId) =>
    set((state) => {
      const conv = state.convStates[convId]
      if (!conv || !msgId) return state
      if (conv.clarifiedMsgIds.includes(msgId)) return state
      return {
        convStates: {
          ...state.convStates,
          [convId]: { ...conv, clarifiedMsgIds: [...conv.clarifiedMsgIds, msgId] },
        },
      }
    }),

  setQueued: (convId, queued, position = 0) =>
    set((state) => {
      const conv = state.convStates[convId]
      if (!conv) return state
      return {
        convStates: {
          ...state.convStates,
          [convId]: {
            ...conv,
            isQueued: queued,
            queuePosition: position,
          },
        },
      }
    }),

  setTaskRuntime: (convId, projection, eventSeq, idempotencyKey) =>
    set((state) => {
      const conv = ensureConv(state.convStates, convId)
      if (eventSeq < conv.activeTaskRuntimeEventSeq) return state
      if (
        eventSeq === conv.activeTaskRuntimeEventSeq &&
        conv.activeTaskRuntimeIdempotencyKey === idempotencyKey
      ) {
        return state
      }
      // runGate 依赖 activeTaskRuntime（确认态由 task.state 派生），因此这是
      // activeTaskRuntime 的写入点之一，必须同帧重算，否则确认态永远不会上屏。
      const nextConv: ConvState = {
        ...conv,
        activeTaskRuntime: projection,
        activeTaskRuntimeEventSeq: eventSeq,
        activeTaskRuntimeIdempotencyKey: idempotencyKey,
        lastAccessAt: Date.now(),
      }
      return {
        convStates: {
          ...state.convStates,
          [convId]: { ...nextConv, runGate: resolveRunGate(nextConv) },
        },
      }
    }),

  // 应用一帧 task.timeline：快照整体替换 / patch best-effort 合并，由纯函数 nextTimelineState 承担。
  applyTimelineFrame: (convId, frame: TimelineFrame) =>
    set((state) => {
      const conv = ensureConv(state.convStates, convId)
      const next = nextTimelineState({ nodes: conv.timeline }, frame)
      // 从 patch 流中抽取 set_phase 写入 conv.phase（单真相源）；
      // phaseAt 记录 patch 到达时刻，供 usePhaseClock 推进秒表。
      // 正文的显示/隐藏不在这里处理：统一由 selectAnswerText 按
      // 「当前段是否已进入 timeline」判定。
      let nextPhase = conv.phase
      let nextPhaseAt = conv.phaseAt
      if (frame.patch) {
        for (const p of frame.patch) {
          if (p.op === 'set_phase') {
            nextPhase = p.phase
            nextPhaseAt = Date.now()
          }
        }
      }
      return {
        convStates: {
          ...state.convStates,
          [convId]: {
            ...conv,
            timeline: next.nodes,
            phase: nextPhase,
            phaseAt: nextPhaseAt,
            lastAccessAt: Date.now(),
          },
        },
      }
    }),

  clearLive: (convId) =>
    set((state) => {
      const conv = state.convStates[convId]
      if (!conv) return state
      // 只清叠加层，保留 messages / settledSeq / outbox —— 定稿内容已在权威层。
      // expertGate 是有意保留的 HITL payload：sync idle 只清叠加层，
      // runGate 仍由 payload 派生为 awaiting_expert_selection，卡片保持可作答。
      const nextConv: ConvState = {
        ...conv,
        streamingText: '',
        currentStreamingSegmentId: 0,
        phase: null,
        phaseAt: null,
        runStartedAt: null,
        clarifyRequest: null,
        clarifySession: null,
        isStreaming: false,
        isQueued: false,
        queuePosition: 0,
        activeTaskRuntime: null,
        activeTaskRuntimeEventSeq: 0,
        activeTaskRuntimeIdempotencyKey: null,
        timeline: [],
        lastSettledAt: Date.now(),
      }
      return {
        convStates: {
          ...state.convStates,
          [convId]: { ...nextConv, runGate: resolveRunGate(nextConv) },
        },
      }
    }),

  // ── 未读状态 ──

  markConvAsRead: (convId) =>
    set((state) => {
      if (!state.unreadConvIds.has(convId)) return state
      const unreadConvIds = new Set(state.unreadConvIds)
      unreadConvIds.delete(convId)
      saveUnread(unreadConvIds)
      return { unreadConvIds }
    }),

  markConvAsUnread: (convId) =>
    set((state) => {
      if (state.unreadConvIds.has(convId)) return state
      const unreadConvIds = new Set(state.unreadConvIds)
      unreadConvIds.add(convId)
      saveUnread(unreadConvIds)
      return { unreadConvIds }
    }),
}))

/** 正文 = 当前未结束轮次的文本；一旦该轮已进入 timeline，它就是过程过语，正文隐藏。
 *
 *  「已进入 timeline」涵盖两种结束方式：
 *  - 本段有工具调用：tool call 一发生，后端 snapshot 即带出该段 iteration；
 *  - 本段已被下一段取代：切段时后端推的 snapshot 会带上已结束段的文本。
 *
 *  终态轮（运行结束时仍是当前段、且不在 timeline）因此自然只出现在正文。
 */
export function selectAnswerText(conv: ConvState): string {
  if (!conv.isStreaming) return ''
  const seg = conv.currentStreamingSegmentId
  const segInTimeline = conv.timeline.some((n) =>
    n.type === 'reasoning'
      ? false
      : n.iterations.some((it) => it.segmentId === seg),
  )
  return segInTimeline ? '' : conv.streamingText
}
