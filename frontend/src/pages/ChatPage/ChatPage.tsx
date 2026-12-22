import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useAuth } from '../../context/AuthContext'
import { useChatSocket, type DocumentEventNotice } from '../../hooks/chat/useChatSocket'
import { useMediaQuery } from '../../hooks/useMediaQuery'
import { useSessionLoader } from '../../hooks/chat/useSessionLoader'
import { useConversationController } from '../../hooks/chat/useConversationController'
import { useFilePreviewController } from '../../hooks/chat/useFilePreviewController'
import { useDesktopNotifier } from '../../hooks/chat/useDesktopNotifier'
import { useGlobalKeyboard, type ShortcutBinding } from '../../hooks/useGlobalKeyboard'
import {
  useChatStore,
  useSessionStore,
  useUiStore,
} from '../../stores'
import ErrorBanner from '../../components/chat/ErrorBanner'
import CommandPalette, { type PaletteSelection } from '../../components/modals/CommandPalette'
import ShortcutsModal from '../../components/modals/ShortcutsModal'
import ConfirmModal from '../../components/modals/ConfirmModal'
import { TrajectoryPanel } from '../../components/trajectory/TrajectoryPanel'
import { purgeConversation } from '../../stores'
import { fuzzyFilter } from '../../lib/fuzzy'
import {
  skipCodeToMessage,
  splitAttachmentContent,
  type SkippedFile,
} from '../../lib/chat/attachments'
import { normalizeReferenceUrl, referenceIsRag } from '../../lib/chat/referenceSources'
import { apiUrl, openExternal } from '../../lib/system-adapter'
import { SessionSearchModal } from '../../components/modals/SessionSearchModal'
import { NotificationCenterModal } from '../../components/modals/NotificationCenterModal'
import { useNotifications } from '../../hooks/useNotifications'
import { DOMAIN_NAV_MAP } from '../../domains/_lazy_map.generated'
import { getDomainActive, getDomainIntent, requestDomainPage } from '../../domains/nav-bus'
import { getDomainEntry, getDomainNavItems } from '../../domains/registry'
import {
  consumeHandoff,
  isHandoffContextCurrent,
  subscribeHandoff,
  validateHandoffExpert,
  validateHandoffSkillIds,
} from '../../domains/handoff'
import type { HandoffCompletion, HandoffPayload } from '../../domains/handoff'
import {
  consumeConversationOpen,
  subscribeConversationOpen,
  type ConversationOpenRequest,
} from '../../domains/conversation-nav'
import { EMPTY_EXPERT_STATE } from '../../stores/session'
import { useToast } from '../../lib/toast'
import { WorkspaceSelectorModal } from '../../components/modals/WorkspaceSelectorModal'
import { SettingsPage } from './sections/SettingsPage'

import { DEFAULT_WORKSPACE_ID, DEFAULT_WORKSPACE_NAME, type Conversation, type ReferenceSource } from '../../types'
import type { RichInputHandle } from '../../components/chat/RichInput'
import type { ChipRef } from '../../lib/chat/inputMarkers'
import { markersToReadable } from '../../lib/chat/inputMarkers'
import { resolveDocFromHistory } from '../../lib/chat/prismDocState'
import { PRISMDOC_EXTENSION } from '../../types/document'
import type { PrismDocSettleRegistration, Settlement } from '../../components/file/docEditor/PrismDocPanel'

import { ChatSidebar } from './ChatSidebar'
import { ChatRightPanel } from './ChatRightPanel'
import { RightPanelResizer } from './RightPanelResizer'
import { ChatSection } from './sections/ChatSection'
import ScheduledTasksPage from './sections/ScheduledTasksPage'
import SkillsPanel from './sections/SkillsPanel'
import OutboxPage from './sections/OutboxPage'
import { DomainSection } from './sections/DomainSection'

/* ---- 三栏布局：预览栏可拖拽宽度 ---- */
/** 左侧历史栏展开宽度（对应 ChatSidebar 的 w-[240px]） */
const SIDEBAR_WIDTH = 240
/** 拖拽命中区宽度，等同咨询栏与预览栏之间的视觉间距 */
const RIGHT_RESIZER_WIDTH = 12
/** 咨询栏最小可视宽度：低于它消息流与输入框会被挤变形 */
const MAIN_COLUMN_MIN_WIDTH = 550
/** 主栏 + 左栏 + 右栏 + 外边距：低于该视口宽度时右栏无法并排展示 */
const RIGHT_PANEL_MIN_VIEWPORT_WIDTH = MAIN_COLUMN_MIN_WIDTH + 240 + 340 + 24
/** 列表态（未选文件）与预览态的最小宽度 */
const RIGHT_LIST_MIN_WIDTH = 300
const RIGHT_PREVIEW_MIN_WIDTH = 460
const RIGHT_LIST_DEFAULT_WIDTH = 320
const RIGHT_PREVIEW_DEFAULT_WIDTH = 960
const RIGHT_LIST_WIDTH_KEY = 'prismclaw.pref.right_panel_list_width'
const RIGHT_PREVIEW_WIDTH_KEY = 'prismclaw.pref.right_panel_preview_width'
const URL_WORKSPACE_ID_RE = /^[a-zA-Z0-9_\-\u4e00-\u9fa5]{1,64}$/

function readStoredWidth(key: string, fallback: number): number {
  if (typeof window === 'undefined') return fallback
  const raw = Number(window.localStorage.getItem(key))
  return Number.isFinite(raw) && raw > 0 ? raw : fallback
}

function formatRelativeTime(ts: number): string {
  const now = Date.now()
  const diff = now - ts
  const seconds = Math.floor(diff / 1000)
  if (seconds < 60) return '刚刚'
  const minutes = Math.floor(seconds / 60)
  if (minutes < 60) return `${minutes}分钟前`
  const hours = Math.floor(minutes / 60)
  if (hours < 24) return `${hours}小时前`
  const days = Math.floor(hours / 24)
  if (days < 30) return `${days}天前`
  const months = Math.floor(days / 30)
  if (months < 12) return `${months}个月前`
  const years = Math.floor(months / 12)
  return `${years}年前`
}

export default function ChatPage() {
  const { token, userId, nickname, logout } = useAuth()
  const { toast } = useToast()
  const activeWorkspaceId = useUiStore((s) => s.activeWorkspaceId)
  const setActiveWorkspaceId = useUiStore((s) => s.setActiveWorkspaceId)
  const workspaces = useUiStore((s) => s.workspaces)
  const setWorkspaces = useUiStore((s) => s.setWorkspaces)
  const chatWidth = useUiStore((s) => s.chatWidth)
  const setChatWidth = useUiStore((s) => s.setChatWidth)
  const chatFont = useUiStore((s) => s.chatFont)
  const setChatFont = useUiStore((s) => s.setChatFont)
  const chatFontSize = useUiStore((s) => s.chatFontSize)
  const setChatFontSize = useUiStore((s) => s.setChatFontSize)
  // Sanitize stale localStorage values from the Electron era.
  // These legacy sentinel strings ('未选择文件夹' / '未命名文件夹') were never
  // valid workspace IDs and are rejected by the backend's clean_workspace_id.
  const backendWorkspaceId =
    activeWorkspaceId && !activeWorkspaceId.startsWith('未')
      ? activeWorkspaceId
      : 'default'
  // 重连补差已收敛到 useChatSocket 的 sync（用户级 /conversations/running 只是候选集），
  // 不再需要在这里传工作区参数：刷新瞬间 activeWorkspaceId 尚未恢复，按工作区过滤会漏会话。
  // 当前右栏打开的 PrismDoc：由服务端方向 document.* 帧填充，随 chat.send 上行。
  const [activeDocId, setActiveDocId] = useState<string | null>(null)
  const [lastDocumentNotice, setLastDocumentNotice] = useState<DocumentEventNotice | null>(null)
  // 文稿自动挂载：filePreview 在下方才声明，用 ref 转发动作；每个 docId 只自动打开一次。
  const openDocFileRef = useRef<(path: string) => void>(() => {})
  const openedDocRef = useRef<string | null>(null)
  // 输入框句柄上提到 ChatPage：右栏段落引用要经它插入 doc chip（§16.4 落点 5）。
  const editorRef = useRef<RichInputHandle | null>(null)
  const handleInsertDocChip = useCallback((chip: ChipRef) => {
    editorRef.current?.insertChip(chip)
  }, [])
  // V2 §5.1：右栏注册结算句柄，发送出口只持有带身份与世代的注册对象。
  const docSettleRef = useRef<PrismDocSettleRegistration | null>(null)
  const handleDocSettleReady = useCallback((registration: PrismDocSettleRegistration | null) => {
    docSettleRef.current = registration
  }, [])
  const settleDocForSend = useCallback(
    async (expectedDocId?: string | null): Promise<Settlement> => {
      const registration = docSettleRef.current
      if (!registration || (expectedDocId && registration.docId !== expectedDocId)) {
        return {
          ok: false,
          docId: expectedDocId ?? activeDocId ?? '',
          revision: 0,
          contentHash: '',
          reason: 'stale-handle',
        }
      }
      return registration.handle.settleDraft(expectedDocId ?? undefined)
    },
    [activeDocId],
  )
  const handleDocumentEvent = useCallback((notice: DocumentEventNotice) => {
    setActiveDocId(notice.docId)
    setLastDocumentNotice(notice)
  }, [])
  const { wsState, send, forceReconnect, wsDebug, subscribeNotification } = useChatSocket(
    token,
    () => logout('登录已过期，请重新登录'),
    handleDocumentEvent,
  )
  // 侧边栏按工作区分组展示任务：拉取全部工作区的会话。
  const allWorkspaceIds = useMemo(
    () => (workspaces && workspaces.length > 0 ? workspaces.map((w) => w.id) : ['default']),
    [workspaces],
  )
  const { loadMessagesFor } = useSessionLoader(token, wsState, allWorkspaceIds)
  const [commandPaletteOpen, setCommandPaletteOpen] = useState(false)
  const [shortcutsOpen, setShortcutsOpen] = useState(false)
  const [settingsPageOpen, setSettingsPageOpen] = useState(false)
  const [userMenuOpen, setUserMenuOpen] = useState(false)
  const [notificationCenterOpen, setNotificationCenterOpen] = useState(false)
  const notifications = useNotifications(token)
  const [allTasksExpanded, setAllTasksExpanded] = useState(true)
  // 侧边栏工作区分组：标题行折叠的分组 / "查看更多"逐批展开的可见条数
  const [collapsedWsGroups, setCollapsedWsGroups] = useState<Set<string>>(new Set())
  const [wsListVisibleCount, setWsListVisibleCount] = useState<Record<string, number>>({})
  const userMenuRef = useRef<HTMLDivElement>(null)
  const userMenuButtonRef = useRef<HTMLButtonElement>(null)
  const [sessionSearchQuery, setSessionSearchQuery] = useState('')
  const sessionSearchInputRef = useRef<HTMLInputElement>(null)
  const [sessionSearchOpen, setSessionSearchOpen] = useState(false)
  const [trajectoryOpen, setTrajectoryOpen] = useState(false)
  const [sessionSearchActiveIndex, setSessionSearchActiveIndex] = useState(0)
  const [historyGroupBy, setHistoryGroupBy] = useState<'workspace' | 'time'>('workspace')
  const [historySortBy, setHistorySortBy] = useState<'updatedAt' | 'name'>('updatedAt')
  const [historyFilter, setHistoryFilter] = useState<'all' | 'manual' | 'scheduled'>('all')
  const [historySortOpen, setHistorySortOpen] = useState(false)
  const historySortRef = useRef<HTMLDivElement>(null)

  // 跨页面/交接预填的唯一来源：UI store。消费即清空（见 handlePrefillConsumed）。
  // 不能再复制一份到本地 state——那会形成「子组件 effect 先消费清空、父组件 effect
  // 又填回」的竞态；配合建会话后 ChatSection 换 key 重挂载，prefill 会被重放，
  // 第二次因「已在流式」落入 outbox，表现为队列里多出一条同样的消息。
  const navigationPrefill = useUiStore((s) => s.pendingComposerPrefill)
  const setPendingComposerPrefill = useUiStore((s) => s.setPendingComposerPrefill)
  // ── 业务域交接（handoff）消费 ────────────────────────────────────────────
  // 域只能 submitHandoff，不能写核心 store；落地（写草稿态、切分区、预填）全部在这里，
  // 核心改 store 形状时只需改这一处，域不受影响。
  // 交接是「一次性消费队列」，不是 React 状态：用订阅回调直接消费，避免取走时的
  // 状态变化触发 effect cleanup 把异步过滤取消掉（阶段 0 探针：skillIds 非空时
  // prefill 必被丢弃、autoSend 不发送）。render 期用 ref 转发最新 token / setter，
  // 订阅只注册一次（与 ChatArea submitAutoRef 同款项目内既有模式）。
  //
  // 落盘顺序（不可调换）：**按目标工作区建会话 → 原子切工作区/会话/prefill → 上传 → 填内容 → 发送**。
  //   - 异步等待期间不提前切工作区，否则工作区回落 effect 会清掉用户原会话并造成假取消。
  //   - 建会话必须在上传前：上传要带 session_id 才落进**本会话**的 inbox，否则
  //     后端自动建临时会话，文件与对话会话不是同一个。
  //   - 技能必须写在 convId 而非草稿槽：建会话后 activeConvId 变成 convId，
  //     ChatInputBox 的 chip 真相源是 activeConvId ?? DRAFT_SESSION_KEY
  //     （ChatInputBox 的 store 订阅），写在草稿槽会被 effect 反向剥离
  //     （ChatInputBox 的草稿剥离 effect）。
  const handoffGenerationRef = useRef(0)
  const handoffNonceRef = useRef(0)
  const cancelActiveHandoffRef = useRef<(() => void) | null>(null)
  const conversationOpenTargetRef = useRef<ConversationOpenRequest | null>(null)
  const applyHandoffRef = useRef<(req: HandoffPayload) => void>(() => {})
  applyHandoffRef.current = (req) => {
    cancelActiveHandoffRef.current?.()
    const generation = ++handoffGenerationRef.current
    const initialUi = useUiStore.getState()
    const initialDomainActive = getDomainActive()
    const initialDomainIntent = getDomainIntent()
    const initialContext = {
      activeSection: initialUi.activeSection,
      activeWorkspaceId: initialUi.activeWorkspaceId,
      activeConvId: useSessionStore.getState().activeConvId,
      domainKey: initialDomainActive.domainKey,
      domainPage: initialDomainActive.page,
      domainNavNonce: initialDomainIntent.nonce,
    }
    const targetWorkspace = req.workspaceId?.trim() || backendWorkspaceId
    let settled = false

    const settle = (result: HandoffCompletion) => {
      if (settled) return
      settled = true
      if (generation === handoffGenerationRef.current) cancelActiveHandoffRef.current = null
      if (result.status !== 'committed') useUiStore.getState().setHandoffOrigin(null)
      try {
        req.onComplete?.(result)
      } catch {
        // 业务域回调异常不能反向破坏核心交接。
      }
    }
    cancelActiveHandoffRef.current = () => {
      settle({ status: 'cancelled', reason: 'superseded' })
    }

    // 技能校验和建会话期间留在来源页：失败时正文、附件 File 与表单都还在。
    // 只有全部校验通过、准备写入 prefill 时才切到 chat。
    const isCurrent = () => {
      if (settled || generation !== handoffGenerationRef.current) return false
      const ui = useUiStore.getState()
      const activeDomain = getDomainActive()
      const current = isHandoffContextCurrent(initialContext, {
        activeSection: ui.activeSection,
        activeWorkspaceId: ui.activeWorkspaceId,
        activeConvId: useSessionStore.getState().activeConvId,
        domainKey: activeDomain.domainKey,
        domainPage: activeDomain.page,
        domainNavNonce: getDomainIntent().nonce,
      })
      if (!current) settle({ status: 'cancelled', reason: 'context-changed' })
      return current
    }

    void (async () => {
      let validSkillIds = [...(req.skillIds ?? [])]
      if (validSkillIds.length > 0) {
        let validation: ReturnType<typeof validateHandoffSkillIds>
        try {
          const res = await fetch(apiUrl('/api/skills'), {
            headers: { Authorization: `Bearer ${token}` },
          })
          if (!res.ok) throw new Error(`HTTP ${res.status}`)
          const packages = (await res.json()) as Parameters<typeof validateHandoffSkillIds>[1]
          validation = validateHandoffSkillIds(validSkillIds, packages)
        } catch {
          const current = isCurrent()
          settle({ status: 'failed', reason: 'skill-load-failed' })
          if (current) toast('技能加载失败，交接已取消。请检查网络后重试。', 'error')
          return
        }
        if (!validation.valid) {
          const current = isCurrent()
          settle({ status: 'failed', reason: 'skill-load-failed' })
          if (current) {
            toast(
              `指定技能不可用，交接已取消：${validation.missingSkillIds.join('、')}。请同步专家资产或刷新后重试。`,
              'error',
            )
          }
          return
        }
        validSkillIds = validation.skillIds
      }
      if (!isCurrent()) return

      const title = markersToReadable(req.text).trim().slice(0, 200)
      let convId: string
      let expertState: typeof EMPTY_EXPERT_STATE | undefined
      try {
        const res = await fetch(apiUrl('/api/sessions'), {
          method: 'POST',
          headers: {
            Authorization: `Bearer ${token}`,
            'Content-Type': 'application/json',
          },
          body: JSON.stringify({
            workspace_id: targetWorkspace,
            title,
            ...(req.expertId ? { expert_id: req.expertId } : {}),
          }),
        })
        if (!res.ok) throw new Error(`HTTP ${res.status}`)
        const data = (await res.json()) as {
          session_id: string
          expert_state?: typeof EMPTY_EXPERT_STATE
        }
        if (!data.session_id) throw new Error('missing session_id')
        convId = data.session_id
        expertState = data.expert_state
      } catch {
        const current = isCurrent()
        settle({ status: 'failed', reason: 'session-create-failed' })
        if (current) toast('会话创建失败，任务未提交。请检查网络后重试。', 'error')
        return
      }

      const currentBeforeValidation = isCurrent()
      const expertValidation = validateHandoffExpert(req.expertId, expertState)
      if (!expertValidation.valid) {
        settle({ status: 'failed', reason: 'expert-unavailable' })
        if (currentBeforeValidation) {
          toast(
            `指定专家不可用，交接已取消：${req.expertId}${expertValidation.reason ? `（${expertValidation.reason}）` : ''}。请同步专家资产或刷新后重试。`,
            'error',
          )
        }
      }

      if (!currentBeforeValidation || !expertValidation.valid) {
        // 建会话后用户切走，或后端把显式路由降级为标准模式：会话未使用，尝试删除。
        // 删除失败不能静默吞——否则服务端留下用户不可见的幽灵会话。
        // 失败时把它加入本地会话列表，让它从「幽灵」变成「可见、可手动删除」。
        void fetch(apiUrl(`/api/sessions/${encodeURIComponent(convId)}`), {
          method: 'DELETE',
          headers: { Authorization: `Bearer ${token}` },
        })
          .then((res) => {
            if (!res.ok) throw new Error(`HTTP ${res.status}`)
          })
          .catch((err) => {
            console.warn('清理作废会话失败，已加入会话列表供手动删除', convId, err)
            useSessionStore.getState().prependConversation({
              id: convId,
              title: title || '新对话',
              updatedAt: Date.now(),
              active: false,
              workspaceId: targetWorkspace,
            })
            toast('已取消，但清理临时会话失败；该会话已显示在列表中，可手动删除。', 'error')
          })
        return
      }

      const ui = useUiStore.getState()
      ui.setActiveSection('chat')
      ui.ensureWorkspace(targetWorkspace)
      ui.setActiveWorkspaceId(targetWorkspace)
      useSessionStore.getState().setExpertState(convId, {
        ...(expertState ?? {
          ...EMPTY_EXPERT_STATE,
          expert_id: req.expertId ?? null,
          source: req.expertId ? 'user' : null,
        }),
        selected_skill_ids: validSkillIds,
      })
      useSessionStore.getState().setActiveConvId(convId)
      useSessionStore.getState().prependConversation({
        id: convId,
        title: title || '新对话',
        updatedAt: Date.now(),
        active: true,
        workspaceId: targetWorkspace,
      })
      useChatStore.getState().setMessages(convId, [])

      setPendingComposerPrefill({
        text: req.text,
        nonce: ++handoffNonceRef.current,
        conversationId: convId,
        workspaceId: targetWorkspace,
        files: req.files,
        skillIds: validSkillIds,
        autoSend: req.autoSend,
      })
      settle({
        status: 'committed',
        sessionId: convId,
        workspaceId: targetWorkspace,
        title: title || '新对话',
      })
      // 必须在 settle 之后写：域交接的 onComplete 可能同步请求打开会话并 setActiveSection('chat')，
      // 而 setActiveSection 会清掉 handoffOrigin。仅 back:true 的交接显示返回按钮。
      const sourcePage = initialContext.domainPage ?? getDomainIntent().page
      if (
        req.back === true &&
        generation === handoffGenerationRef.current &&
        sourcePage
      ) {
        useUiStore.getState().setHandoffOrigin({
          domainKey: req.domainKey,
          page: sourcePage,
          convId,
        })
      }
    })()
  }

  useEffect(() => {
    const drain = () => {
      const req = consumeHandoff()
      if (req) applyHandoffRef.current(req)
    }
    const unsubscribe = subscribeHandoff(drain)
    // 覆盖「订阅注册前域已 submit」的边界：注册时主动取一次。
    drain()
    return () => {
      unsubscribe()
      cancelActiveHandoffRef.current?.()
    }
  }, [])

  const [pendingDelete, setPendingDelete] = useState<{ id: string; title: string } | null>(null)
  const handleNewSessionRef = useRef<() => void>(() => {})
  const previousWorkspaceIdRef = useRef<string | null>(null)
  const toggleThemeFn = useUiStore((s) => s.toggleTheme)
  const updateConversations = useSessionStore((s) => s.updateConversations)
  const prependConversation = useSessionStore((s) => s.prependConversation)
  const activeConvId = useSessionStore((s) => s.activeConvId)
  const setActiveConvId = useSessionStore((s) => s.setActiveConvId)
  const sessionsLoaded = useSessionStore((s) => s.sessionsLoaded)
  const sessionsHasMore = useSessionStore((s) => s.sessionsHasMore)

  const convStates = useChatStore((s) => s.convStates)
  const unreadConvIds = useChatStore((s) => s.unreadConvIds)

  const clearStreamingState = (convId: string) => useChatStore.getState().clearLive(convId)

  const conversations = useSessionStore((s) => s.conversations)

  const sessionSearchBase = useMemo(() => {
    return [...conversations].sort((a, b) => (b.updatedAt || 0) - (a.updatedAt || 0))
  }, [conversations])

  const sessionSearchResults = useMemo(() => {
    const q = sessionSearchQuery.trim()
    if (!q) return sessionSearchBase
    return fuzzyFilter(q, sessionSearchBase, (c) => c.title || '').map((m) => m.item)
  }, [sessionSearchBase, sessionSearchQuery])

  // ── 自动化任务侧边栏 ─────────────────────────────────────────────────
  type SchedulerSidebarTask = {
    id: string
    name: string
    enabled: boolean
    workspaceId: string
    schedule: { type: string; [k: string]: any }
    runs: { id: string; fired_at: number; status: string; session_id: string | null }[]
  }
  const [schedulerTasks, setSchedulerTasks] = useState<SchedulerSidebarTask[]>([])
  // 同上：completed 回调只读任务名/工作区，用 ref 让监听保持常驻。
  const schedulerTasksRef = useRef(schedulerTasks)
  useEffect(() => { schedulerTasksRef.current = schedulerTasks }, [schedulerTasks])

  const fetchSchedulerSidebar = useCallback(async () => {
    if (!token) return
    try {
      const res = await fetch(apiUrl('/api/scheduled-tasks'), {
        headers: { Authorization: `Bearer ${token}` },
      })
      if (!res.ok) return
      const tasks: any[] = await res.json()
      const withRuns = await Promise.all(
        tasks.map(async (t) => {
          let runs: any[] = []
          try {
            const rRes = await fetch(apiUrl(`/api/scheduled-tasks/${encodeURIComponent(t.id)}/runs?limit=8`), {
              headers: { Authorization: `Bearer ${token}` },
            })
            if (rRes.ok) runs = await rRes.json()
          } catch {}
          return {
            id: t.id,
            name: t.name,
            enabled: t.enabled,
            workspaceId: t.workspace_id ?? 'default',
            schedule: t.schedule,
            runs,
          }
        }),
      )
      setSchedulerTasks(withRuns)
    } catch {}
  }, [token])

  useEffect(() => { void fetchSchedulerSidebar() }, [fetchSchedulerSidebar])

  useEffect(() => {
    const handler = (e: Event) => {
      void fetchSchedulerSidebar()
      const detail = (e as CustomEvent).detail as { type?: string; data?: any } | undefined
      if (detail?.type !== 'scheduled_task.completed') return
      const sessionId = detail.data?.session_id
      if (typeof sessionId !== 'string' || !sessionId) return
      const task = schedulerTasksRef.current.find((t) => t.id === detail.data?.task_id)
      // 定时执行产生的新会话：实时插入左侧列表，不必等刷新后 ready 帧重下发。
      prependConversation({
        id: sessionId,
        title: task?.name ?? '定时任务',
        updatedAt: Date.now(),
        active: false,
        type: 'scheduled',
        workspaceId: task?.workspaceId ?? 'default',
      })
    }
    window.addEventListener('prismclaw:scheduler-event', handler)
    return () => window.removeEventListener('prismclaw:scheduler-event', handler)
  }, [fetchSchedulerSidebar, prependConversation])

  // ── 侧边栏任务分组/排序 ──────────────────────────────────────────────
  type HistoryGroup = { id: string; label: string; items: Conversation[] }

  const groupedHistoryConversations = useMemo<HistoryGroup[]>(() => {
    // 所有任务统一展示，按筛选条件过滤
    let base = sessionSearchBase
    if (historyFilter === 'manual') {
      base = base.filter((c) => c.type !== 'scheduled')
    } else if (historyFilter === 'scheduled') {
      base = base.filter((c) => c.type === 'scheduled')
    }

    const sortItems = (items: Conversation[]) => {
      const arr = [...items]
      switch (historySortBy) {
        case 'name':
          arr.sort((a, b) => (a.title || '').localeCompare(b.title || '', 'zh-CN'))
          break
        case 'updatedAt':
        default:
          arr.sort((a, b) => (b.updatedAt || 0) - (a.updatedAt || 0))
          break
      }
      return arr
    }

    if (historyGroupBy === 'workspace') {
      const byWs = new Map<string, Conversation[]>()
      for (const c of base) {
        const wsId = c.workspaceId || 'default'
        const arr = byWs.get(wsId)
        if (arr) arr.push(c)
        else byWs.set(wsId, [c])
      }

      const groups: HistoryGroup[] = []
      for (const [wsId, items] of byWs) {
        const ws = workspaces.find((w) => w.id === wsId)
        const label = wsId === 'default' ? '默认' : ws?.name || wsId
        groups.push({ id: wsId, label, items: sortItems(items) })
      }

      // 默认工作区永远置顶；其余按最近更新时间降序。
      groups.sort((a, b) => {
        if (a.id === 'default') return -1
        if (b.id === 'default') return 1
        return (b.items[0]?.updatedAt || 0) - (a.items[0]?.updatedAt || 0)
      })
      return groups
    }

    // 按时间分组：今天 / 昨天 / 更早
    const startOfToday = new Date().setHours(0, 0, 0, 0)
    const startOfYesterday = startOfToday - 24 * 60 * 60 * 1000
    const buckets: Record<string, Conversation[]> = { today: [], yesterday: [], earlier: [] }
    for (const c of base) {
      const ts = c.updatedAt || 0
      if (ts >= startOfToday) buckets.today.push(c)
      else if (ts >= startOfYesterday) buckets.yesterday.push(c)
      else buckets.earlier.push(c)
    }

    const groups: HistoryGroup[] = []
    if (buckets.today.length) groups.push({ id: 'today', label: '今天', items: sortItems(buckets.today) })
    if (buckets.yesterday.length) groups.push({ id: 'yesterday', label: '昨天', items: sortItems(buckets.yesterday) })
    if (buckets.earlier.length) groups.push({ id: 'earlier', label: '更早', items: sortItems(buckets.earlier) })
    return groups
  }, [sessionSearchBase, historyGroupBy, historySortBy, historyFilter, workspaces, schedulerTasks])

  // 默认展开策略：优先展开「有任务在运行」的工作区（运行中或等待用户输入的 run），
  // 没有运行中的任务时只展开最近更新的一组，其余折叠；切换分组方式时重置一次。
  const hasInitializedCollapsed = useRef(false)
  const prevGroupByRef = useRef(historyGroupBy)
  useEffect(() => {
    if (groupedHistoryConversations.length === 0) return
    const shouldReset = !hasInitializedCollapsed.current || prevGroupByRef.current !== historyGroupBy
    if (!shouldReset) return
    hasInitializedCollapsed.current = true
    prevGroupByRef.current = historyGroupBy

    // 用 getState 读取运行态：避免 streaming 心跳每帧都重跑本 effect
    const convStatesNow = useChatStore.getState().convStates
    const isActiveConv = (convId: string) => {
      const st = convStatesNow[convId]
      if (!st) return false
      // 运行中，或停在中途等待用户澄清/确认——都属于「任务还在进行」
      return st.isStreaming || st.runGate != null
    }

    let mostRecentId: string | null = null
    let mostRecentTs = 0
    const activeGroupIds = new Set<string>()
    for (const g of groupedHistoryConversations) {
      const ts = g.items[0]?.updatedAt || 0
      if (ts > mostRecentTs) {
        mostRecentTs = ts
        mostRecentId = g.id
      }
      if (g.items.some((c) => isActiveConv(c.id))) activeGroupIds.add(g.id)
    }

    // 没有正在运行的工作区时，回落为「最新的一组」
    const keepExpandedIds = activeGroupIds.size > 0 ? activeGroupIds : new Set(mostRecentId ? [mostRecentId] : [])
    const next = new Set<string>()
    for (const g of groupedHistoryConversations) {
      if (!keepExpandedIds.has(g.id)) next.add(g.id)
    }
    setCollapsedWsGroups(next)
    // 切换分组方式时一并清空"查看更多"展开状态，避免旧分组的 id 残留误展开。
    setWsListVisibleCount({})
  }, [groupedHistoryConversations, historyGroupBy])

  useEffect(() => {
    if (!historySortOpen) return
    function onDoc(event: MouseEvent) {
      const target = event.target
      if (!(target instanceof Element)) return
      if (target.closest('[data-history-sort-root]')) return
      setHistorySortOpen(false)
    }
    function onKey(event: KeyboardEvent) {
      if (event.key === 'Escape') setHistorySortOpen(false)
    }
    document.addEventListener('mousedown', onDoc)
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('mousedown', onDoc)
      document.removeEventListener('keydown', onKey)
    }
  }, [historySortOpen])

  const theme = useUiStore((s) => s.theme)
  const setTheme = useUiStore((s) => s.setTheme)
  const toggleSidebar = useUiStore((s) => s.toggleSidebar)
  const setSidebarCollapsed = useUiStore((s) => s.setSidebarCollapsed)
  const activeSection = useUiStore((s) => s.activeSection)
  const setActiveSection = useUiStore((s) => s.setActiveSection)
  const sidebarCollapsed = useUiStore((s) => s.sidebarCollapsed)
  const handoffOrigin = useUiStore((s) => s.handoffOrigin)
  const setHandoffOrigin = useUiStore((s) => s.setHandoffOrigin)

  // 仅当仍停在交接新建的会话上时显示返回按钮；切会话 / 切分区 / 登出后自动失效。
  const visibleOrigin =
    handoffOrigin && activeSection === 'chat' && activeConvId === handoffOrigin.convId
      ? handoffOrigin
      : null
  const returnLabel = useMemo(() => {
    if (!visibleOrigin) return ''
    const domainLabel = getDomainEntry(visibleOrigin.domainKey)?.manifest.label
    const pageLabel = getDomainNavItems(visibleOrigin.domainKey).find(
      (item) => item.key === visibleOrigin.page,
    )?.label
    return [domainLabel, pageLabel].filter(Boolean).join('-') || visibleOrigin.domainKey
  }, [visibleOrigin])
  const handleReturn = useCallback(() => {
    if (!visibleOrigin) return
    const { domainKey, page } = visibleOrigin
    // 全同步、无 await：DomainSection 首次挂载时 useRef(pageNonce) 读到最新 nonce，
    // 不会触发两个 App 外壳的 resetNonce 重挂载。
    requestDomainPage(domainKey, page)
    useUiStore.getState().setActiveDomain(domainKey)
    setActiveSection(`domain:${domainKey}`)
    setHandoffOrigin(null)
  }, [visibleOrigin, setActiveSection, setHandoffOrigin])
  const returnButton = visibleOrigin ? (
    <button
      type="button"
      onClick={handleReturn}
      className="btn btn-sm btn-primary shrink-0 max-w-[220px] flex items-center gap-1 text-[length:var(--fs-sm)]"
      title={`返回：${returnLabel}`}
      aria-label={`返回：${returnLabel}`}
    >
      <span aria-hidden="true">←</span>
      <span className="truncate">{`返回：${returnLabel}`}</span>
    </button>
  ) : undefined

  // 兜底：localStorage 残留旧 'tasks'/'settings' 等已删除 section → 自动切回 chat
  useEffect(() => {
    const valid = new Set(['chat', 'experts', 'files', 'outbox'])
    if (!valid.has(activeSection) && !activeSection.startsWith('domain:')) {
      setActiveSection('chat')
    }
  }, [activeSection, setActiveSection])

  const [prefDesktopNotifications, setPrefDesktopNotifications] = useState<boolean>(() => {
    if (typeof window === 'undefined') return false
    if (window.localStorage.getItem('prismclaw.pref.desktop_notifications') !== '1') return false
    // 仅在权限已授予时视为开启，避免开关显示开启但实际无法推送；
    // 未授权时由用户主动打开开关再走 requestPermission。
    return typeof Notification !== 'undefined' && Notification.permission === 'granted'
  })
  // 通知权限状态：granted / denied / default / unsupported / insecure
  const [notificationPermission, setNotificationPermission] = useState<'granted' | 'denied' | 'default' | 'unsupported' | 'insecure'>(() => {
    if (typeof window === 'undefined' || typeof Notification === 'undefined') return 'unsupported'
    // 非安全上下文（如通过局域网 IP 访问 http）下浏览器会直接拒绝通知权限。
    if (!window.isSecureContext) return 'insecure'
    return Notification.permission as 'granted' | 'denied' | 'default'
  })

  useEffect(() => {
    if (typeof window === 'undefined') return
    window.localStorage.setItem('prismclaw.pref.desktop_notifications', prefDesktopNotifications ? '1' : '0')
  }, [prefDesktopNotifications])

  useEffect(() => {
    if (typeof window === 'undefined' || typeof Notification === 'undefined') return
    const syncPermission = () => {
      if (!window.isSecureContext) {
        setNotificationPermission('insecure')
        setPrefDesktopNotifications(false)
        return
      }
      const perm = Notification.permission as 'granted' | 'denied' | 'default'
      setNotificationPermission(perm)
      // 权限被收回（改为拒绝/默认）时同步关闭开关，避免显示「已开启」却推送不出去。
      if (perm !== 'granted') setPrefDesktopNotifications(false)
    }
    // 浏览器不提供 permissionchange 事件，借 visibilitychange 重新读取权限状态。
    document.addEventListener('visibilitychange', syncPermission)
    return () => {
      document.removeEventListener('visibilitychange', syncPermission)
    }
  }, [])

  // 设置页的「发送测试通知」：直接构造一条通知，用于区分是应用链路还是权限/系统层拦截。
  // 通过 onshow/onerror 回传结果：浏览器若静默吞掉（如部分国产壳浏览器），会超时归为「未展示」。
  const handleTestDesktopNotification = useCallback(async (): Promise<{ ok: boolean; message: string }> => {
    if (typeof window === 'undefined' || typeof Notification === 'undefined') {
      return { ok: false, message: '当前浏览器不支持系统通知' }
    }
    if (!window.isSecureContext) {
      return { ok: false, message: '当前访问地址非安全上下文，浏览器不会展示通知（请用 localhost 或 HTTPS）' }
    }
    if (Notification.permission !== 'granted') {
      return { ok: false, message: `通知权限为 ${Notification.permission}，请先在浏览器中允许本站通知` }
    }
    try {
      const n = new Notification('PrismWork 通知测试', {
        body: '通知已生效，任务完成时会收到提醒。',
        tag: 'prismclaw-test',
      })
      n.onclick = () => {
        window.focus()
        n.close()
      }
      return await new Promise<{ ok: boolean; message: string }>((resolve) => {
        let settled = false
        const finish = (r: { ok: boolean; message: string }) => {
          if (settled) return
          settled = true
          resolve(r)
        }
        n.onshow = () => finish({ ok: true, message: '已发出，请查看屏幕右上角横幅或通知中心' })
        n.onerror = () =>
          finish({ ok: false, message: '浏览器报告展示失败：通知被浏览器或系统拦截' })
        window.setTimeout(
          () =>
            finish({
              ok: false,
              message: '已创建通知但浏览器 2 秒内未回传展示事件：当前浏览器很可能拦截了网页通知，建议改用 Chrome / Safari 验证',
            }),
          2000,
        )
      })
    } catch (err) {
      return { ok: false, message: `创建通知失败：${err instanceof Error ? err.message : String(err)}` }
    }
  }, [])

  const showLandingHome = !activeConvId
  // 发送/队列/历史/确认/澄清/重试/中止：全部收口到会话控制器（唯一管道）。
  const controller = useConversationController({
    token,
    backendWorkspaceId,
    wsState,
    send,
    loadMessagesFor,
    activeDocId,
    settleDoc: settleDocForSend,
  })

  const openConversation = useCallback(
    async (convId: string, workspaceId?: string) => {
      const targetWorkspace = workspaceId?.trim()
      if (targetWorkspace) {
        conversationOpenTargetRef.current = { sessionId: convId, workspaceId: targetWorkspace }
        useUiStore.getState().ensureWorkspace(targetWorkspace)
        setActiveWorkspaceId(targetWorkspace)
      }
      try {
        await controller.selectConversation(convId)
      } finally {
        const current = conversationOpenTargetRef.current
        if (current?.sessionId === convId) conversationOpenTargetRef.current = null
      }
    },
    [controller, setActiveWorkspaceId],
  )

  // ── URL 跳转接线：工作台「发起咨询」→ ?section=chat&session={id} ────────────
  // 仅在挂载时读取一次 URL 参数，切换活跃分区和会话后立即 replaceState 清参
  // （防止 session id 泄漏到浏览器历史 / Referer / 网关日志）。
  // 另外兼容域深链：?domain=xxx&page=yyy 命中时把分区切到对应域，
  // 否则用户从域内刷新后会被 localStorage 里上一次的分区顶掉。
  const urlNavigatedRef = useRef(false)
  useEffect(() => {
    if (urlNavigatedRef.current) return
    urlNavigatedRef.current = true

    const params = new URLSearchParams(location.search)
    const section = params.get('section')
    const session = params.get('session')
    const workspaceParam = params.get('workspace_id')?.trim()
    const workspaceId =
      workspaceParam && URL_WORKSPACE_ID_RE.test(workspaceParam) ? workspaceParam : undefined
    const domainParam = params.get('domain')
    const activeDomain =
      domainParam && DOMAIN_NAV_MAP[domainParam] ? domainParam : null

    // 刷新（F5 / ⌘R）一律回到「新任务」：域页面会把 ?domain=&page= 写回地址栏，
    // 若按参数恢复，用户选过业务域菜单后刷新会一直停在域页面，而不是默认菜单。
    // 首次进入（navigate）仍支持域深链，只拦截刷新。
    const navEntry = performance.getEntriesByType('navigation')[0] as
      | PerformanceNavigationTiming
      | undefined
    if (navEntry?.type === 'reload') {
      if (params.get('domain') || params.get('page') || section || session || params.get('workspace_id')) {
        // 清掉域深链参数，避免之后再从侧栏进入域时被残留参数带回上次页面
        history.replaceState({}, '', location.pathname)
      }
      setActiveSection('chat')
      return
    }

    if (!section || !session) {
      // 无 session 跳转：只做域深链校正，参数由域自身读写，不清参
      if (activeDomain) {
        // 深链进的是某个域，侧栏的「切换胶囊 + 域菜单」必须同步过去。
        // 只 setActiveSection 的话：页面在渲染草稿页，侧栏却还停在「工作台」，
        // 域菜单一条都不显示（activeDomain 为 null → buildNavGroups 返回空）。
        useUiStore.getState().setActiveDomain(activeDomain)
        setActiveSection(`domain:${activeDomain}`)
      }
      return
    }
    // 清参必须在读取之后、异步操作之前——即使后续 selectConversation 失败，
    // URL 也不应残留 session id。
    history.replaceState({}, '', location.pathname)
    // section 值来自工作台跳转，仅 'chat' / 'domain:*' 合法；
    // 不合法的值静默忽略（不跳转），不报错——降级为当前页面。
    const validSections = new Set(['chat', 'files', 'experts', 'outbox'])
    if (validSections.has(section) || section.startsWith('domain:')) {
      setActiveSection(section as Parameters<typeof setActiveSection>[0])
    }
    // selectConversation 需要 WS 就绪；若尚未 ready，activeConvId 已设置，
    // 后续 auto-load effect 会在 wsState 变 ready 后自动触发 ensureHistory。
    void openConversation(session, workspaceId)
  }, [openConversation, setActiveSection])

  /**
   * 预填被 ChatArea 应用后清空本地副本。
   * 不清的话，`ChatSection` 以 `key={activeConvId ?? 'landing'}` 重挂载时
   * 会把同一段文本再填一次输入框（实测：切走再切回、发完首条消息都会触发）。
   */
  const handlePrefillConsumed = useCallback((nonce?: number) => {
    const current = useUiStore.getState().pendingComposerPrefill
    if (nonce === undefined || current?.nonce === nonce) {
      setPendingComposerPrefill(null)
    }
  }, [setPendingComposerPrefill])

  const handleSelectSession = useCallback(
    async (convId: string, workspaceId?: string) => {
      setActiveSection('chat')
      await openConversation(convId, workspaceId)
    },
    [openConversation, setActiveSection],
  )

  useEffect(() => {
    const open = () => {
      const request = consumeConversationOpen()
      if (request) void handleSelectSession(request.sessionId, request.workspaceId)
    }
    const unsubscribe = subscribeConversationOpen(open)
    open()
    return unsubscribe
  }, [handleSelectSession])

  const openConversationFromNotification = useCallback(
    async (convId: string) => {
      // 设置页是浮层，不关闭会挡住跳转后的会话。
      setSettingsPageOpen(false)
      await handleSelectSession(convId)
    },
    [handleSelectSession],
  )

  // 桌面通知：任务完成 / 审批请求 / 澄清提问 / 异常终止统一推送，不区分页面是否可见；
  // 点击通知复用侧栏选中会话的同一路径（切回对话区、标记已读、加载历史）。
  useDesktopNotifier({
    subscribeNotification,
    enabled: prefDesktopNotifications,
    onOpenConversation: openConversationFromNotification,
  })

  useEffect(() => {
    if (wsState !== 'ready') return
    if (!activeConvId) return
    // 刷新后 activeConvId 先于会话列表恢复：列表未加载完成前不能判定「会话已不存在」，
    // 否则会把正在进行的会话清空，用户随后的澄清会新建会话，一个问题被拆成两条历史。
    if (!sessionsLoaded) return
    // 列表仍是分页的一部分（还有更早的会话未拉取）：不在当前页 ≠ 不存在，
    // 不能据此清空，否则较早的会话会被误杀。
    if (sessionsHasMore) return
    if (conversations.some((c) => c.id === activeConvId)) return
    // Scheduler sessions may not be in the paginated conversation list
    if (schedulerTasks.some((t) => t.runs.some((r) => r.session_id === activeConvId))) return
    // 本地已知存活的会话（新建/有消息/流式中）豁免：会话列表可能被 ready 帧
    // 或重新拉取整体覆盖，而服务端列表尚未收录刚创建的会话——此时置空会把
    // 用户从正在进行的会话弹回 landing。convStates 条目在删除会话时会被
    // purgeConversation 同步清除，页面重载后为空，不会误豁免陈旧 id。
    if (useChatStore.getState().convStates[activeConvId]) return
    setActiveConvId(null)
  }, [activeConvId, conversations, schedulerTasks, sessionsLoaded, sessionsHasMore, setActiveConvId, wsState])

  // activeConvId 变化（侧栏选择、scheduler 跳转、删除后回落等）→ 确保历史已加载。
  // historyStatus 也作为依赖：sync 判定 history_reset 时会把状态打回 idle，
  // 必须立即重建基线，否则当前会话会一直白屏到用户切走再切回。
  // ensureHistory 内部幂等（loaded/loading/有本地消息均不重取），无需 autoLoadedConvIdRef。
  const activeHistoryStatus = useChatStore((s) =>
    activeConvId ? s.convStates[activeConvId]?.historyStatus : undefined,
  )
  useEffect(() => {
    if (wsState !== 'ready') return
    if (!activeConvId) return
    void controller.ensureHistory(activeConvId)
  }, [activeConvId, controller, wsState, activeHistoryStatus])

  const handleNewSession = useCallback(() => {
    if (activeConvId) clearStreamingState(activeConvId)
    setActiveSection('chat')
    setActiveConvId(null)
    // 保留当前选中的工作区，新会话在当前工作区下创建。
    // 若用户想在其它工作区新建，可从侧边栏对应工作区分组的"新建任务"入口进入。
  }, [activeConvId, clearStreamingState, setActiveConvId, setActiveSection])

  // 工作区标题行"新建任务"快捷入口：与 handleNewSession 一致，
  // 但工作区自动绑定为所在分组
  const handleNewSessionInWorkspace = useCallback(
    (workspaceId: string) => {
      if (activeConvId) clearStreamingState(activeConvId)
      setActiveSection('chat')
      setActiveConvId(null)
      setActiveWorkspaceId(workspaceId)
    },
    [activeConvId, clearStreamingState, setActiveConvId, setActiveSection, setActiveWorkspaceId],
  )

  const handleRenameSession = useCallback(
    async (convId: string, title: string) => {
      const previous =
        useSessionStore.getState().conversations.find((c) => c.id === convId)?.title ?? null
      updateConversations((list) =>
        list.map((c) => (c.id === convId ? { ...c, title } : c)),
      )
      try {
        const res = await fetch(apiUrl(`/api/sessions/${encodeURIComponent(convId)}`), {
          method: 'PATCH',
          headers: {
            Authorization: `Bearer ${token}`,
            'Content-Type': 'application/json',
          },
          body: JSON.stringify({ title }),
        })
        if (!res.ok) throw new Error(`HTTP ${res.status}`)
      } catch {
        updateConversations((list) =>
          list.map((c) => (c.id === convId ? { ...c, title: previous ?? c.title } : c)),
        )
      }
    },
    [token, updateConversations],
  )

  const handleDeleteRequest = useCallback(
    (convId: string) => {
      const conv = useSessionStore.getState().conversations.find((c) => c.id === convId)
      setPendingDelete({ id: convId, title: conv?.title || '该会话' })
    },
    [],
  )

  const handleDeleteConfirm = useCallback(async () => {
    if (!pendingDelete) return
    const convId = pendingDelete.id
    setPendingDelete(null)
    const wasActive = useSessionStore.getState().activeConvId === convId
    try {
      const res = await fetch(apiUrl(`/api/sessions/${encodeURIComponent(convId)}`), {
        method: 'DELETE',
        headers: { Authorization: `Bearer ${token}` },
      })
      if (!res.ok && res.status !== 204) throw new Error(`HTTP ${res.status}`)
    } catch {
      return
    }
    const nextActive = purgeConversation(convId)
    if (wasActive) {
      setActiveConvId(nextActive)
      if (nextActive) {
        await loadMessagesFor(nextActive)
      } else {
        if (convId) clearStreamingState(convId)
      }
    }
  }, [clearStreamingState, loadMessagesFor, pendingDelete, setActiveConvId, token])

  useEffect(() => {
    handleNewSessionRef.current = handleNewSession
  }, [handleNewSession])

  useEffect(() => {
    if (!sessionSearchOpen) return
    setSessionSearchActiveIndex(0)
    requestAnimationFrame(() => sessionSearchInputRef.current?.focus())
  }, [sessionSearchOpen])

  useEffect(() => {
    if (!sessionSearchOpen) return
    setSessionSearchActiveIndex(0)
  }, [sessionSearchOpen, sessionSearchQuery])

  useEffect(() => {
    if (!sessionSearchOpen) return
    function onKey(event: KeyboardEvent) {
      if (event.key === 'Escape') {
        event.preventDefault()
        setSessionSearchOpen(false)
        setSessionSearchQuery('')
        return
      }
      if (event.key === 'ArrowDown') {
        event.preventDefault()
        setSessionSearchActiveIndex((i) =>
          Math.min(i + 1, Math.max(0, sessionSearchResults.length - 1)),
        )
        return
      }
      if (event.key === 'ArrowUp') {
        event.preventDefault()
        setSessionSearchActiveIndex((i) => Math.max(0, i - 1))
        return
      }
      if (event.key === 'Enter') {
        const picked = sessionSearchResults[sessionSearchActiveIndex]
        if (!picked) return
        event.preventDefault()
        setSessionSearchOpen(false)
        setSessionSearchQuery('')
        setActiveSection('chat')
        void handleSelectSession(picked.id)
      }
    }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [handleSelectSession, sessionSearchActiveIndex, sessionSearchOpen, sessionSearchResults, setActiveSection])

  const handlePaletteSelect = useCallback(
    (selection: PaletteSelection) => {
      if (selection.kind === 'session') {
        void handleSelectSession(selection.sessionId)
        return
      }
      switch (selection.action.kind) {
        case 'new-session':
          handleNewSessionRef.current()
          break
        case 'toggle-theme':
          toggleThemeFn()
          break
        case 'toggle-sidebar':
          toggleSidebar()
          break
        case 'show-shortcuts':
          setShortcutsOpen(true)
          break
      }
    },
    [handleSelectSession, toggleSidebar, toggleThemeFn],
  )

  const shortcutBindings = useMemo<ShortcutBinding[]>(
    () => [
      {
        modifier: 'mod',
        key: 'k',
        handler: () => {
          setShortcutsOpen(false)
          setCommandPaletteOpen(true)
        },
      },
      {
        modifier: 'mod',
        key: 'n',
        handler: () => handleNewSessionRef.current(),
      },
      {
        modifier: 'mod',
        key: '\\',
        handler: () => toggleSidebar(),
      },
      {
        modifier: 'mod',
        key: '/',
        handler: () => {
          setCommandPaletteOpen(false)
          setShortcutsOpen(true)
        },
      },
    ],
    [toggleSidebar],
  )

  useGlobalKeyboard(shortcutBindings)

  const [workspaceSelectOpen, setWorkspaceSelectOpen] = useState(false)
  const [workspacesLoading, setWorkspacesLoading] = useState(false)
  const [workspacesError, setWorkspacesError] = useState<string | null>(null)

  // 文件预览 + 审阅：状态与动作全部在控制器内（含 taskFilesOpen 面板开关）。
  const filePreview = useFilePreviewController({ token, backendWorkspaceId })
  // 解构给下方窗口缩放自折叠 effect 用（读取/回写面板开关）。
  const { taskFilesOpen, setTaskFilesOpen } = filePreview

  // ── §6.3 / C8 / §7.2 第 1、8 步：文稿回放与自动挂载（P2-08 刷新半条）──
  openDocFileRef.current = (path: string) => filePreview.openFileFromOutputList(path)

  // 切换会话：清空上一会话的文稿身份，避免右栏串台到别的 docId。
  useEffect(() => {
    setActiveDocId(null)
    setLastDocumentNotice(null)
    openedDocRef.current = null
  }, [activeConvId])

  // 刷新 / 重进会话：document_ref 经 useSessionLoader 回到 message.metadata，
  // 这里只还原 docId；审阅批次一律由 PrismDocPanel 的 GET pendingBatchId
  // 派生，不依赖当轮 WS 帧，也不复用历史 document_ref 里冻结的 batchId。
  useEffect(() => {
    if (activeDocId || !activeConvId) return
    const resolved = resolveDocFromHistory(convStates[activeConvId]?.messages, PRISMDOC_EXTENSION)
    if (!resolved) return
    setActiveDocId(resolved.docId)
    setLastDocumentNotice(null)
  }, [activeDocId, activeConvId, convStates])

  // 文稿确定后自动把右栏挂到对应 .pdoc 编辑态（C1「非文件卡片」）。
  // 每个 docId 只自动打开一次：用户之后可自由关闭预览或切到其它文件，
  // 不会被 effect 反复拉回来。
  useEffect(() => {
    if (!activeDocId || !activeConvId) return
    if (openedDocRef.current === activeDocId) return
    const resolved = resolveDocFromHistory(convStates[activeConvId]?.messages, PRISMDOC_EXTENSION)
    if (resolved?.docId === activeDocId && resolved.filePath) {
      openedDocRef.current = activeDocId
      openDocFileRef.current(resolved.filePath)
    }
  }, [activeDocId, activeConvId, convStates])
  // 右栏自动展开：本会话有交付物/上传时展开；用户手动收起后不再打扰。
  // landing 阶段先上传文件、再发送首条消息时，文件落在后端临时 session 的
  // inbox 里，会话建立后不会迁移。这里从首条用户消息的附件路径反推这些
  // session，让右栏「我的上传」仍能看到它们。
  // 只扫首条用户消息：临时 session 只可能出现在建会话之前的那一轮；
  // 同时避免流式过程中反复解析全部历史消息。
  const firstUserMessage = useMemo(() => {
    const conv = activeConvId ? convStates[activeConvId] : null
    return conv?.messages.find((message) => message.role === 'user') ?? null
  }, [activeConvId, convStates])
  const extraUploadSessionIdsKey = useMemo(() => {
    if (!activeConvId || !firstUserMessage) return ''
    const ids = new Set<string>()
    const pattern = /^sessions\/([^/]+)\/inbox\//
    const { attachments, files } = splitAttachmentContent(firstUserMessage.content)
    const paths = [
      ...files.map((file) => file.path),
      ...attachments
        .filter((item) => item.type === 'image')
        .map((item) => item.source_path),
    ]
    for (const path of paths) {
      const match = typeof path === 'string' ? pattern.exec(path) : null
      if (match) ids.add(match[1])
    }
    ids.delete(activeConvId)
    return [...ids].sort().join('|')
  }, [activeConvId, firstUserMessage])
  const extraUploadSessionIds = useMemo(
    () => (extraUploadSessionIdsKey ? extraUploadSessionIdsKey.split('|') : []),
    [extraUploadSessionIdsKey],
  )
  const [rightPanelHasFiles, setRightPanelHasFiles] = useState(false)
  const rightPanelUserCollapsedRef = useRef(false)
  // 窗口变窄时下方 resize effect 会自动收起右栏；这里提前声明，避免
  // “有文件自动展开” 与自动收起互相触发形成死循环。
  const autoSidebarCollapsedRef = useRef(false)
  const autoTaskFilesClosedRef = useRef(false)
  const prevSidebarCollapsedRef = useRef(sidebarCollapsed)
  const prevTaskFilesOpenRef = useRef(taskFilesOpen)
  /**
   * 右栏能否与中间栏并排：低于该宽度时 resize effect 会自动收起右栏，
   * 所以此时不显示开关、也不自动展开，避免“点开→立刻被收起”的闪烁。
   */
  const rightPanelFits = useMediaQuery(`(min-width: ${RIGHT_PANEL_MIN_VIEWPORT_WIDTH}px)`)
  useEffect(() => {
    rightPanelUserCollapsedRef.current = false
    setRightPanelHasFiles(false)
  }, [activeConvId])
  useEffect(() => {
    if (showLandingHome || !rightPanelFits) return
    if (rightPanelUserCollapsedRef.current || autoTaskFilesClosedRef.current) return
    if (rightPanelHasFiles && !taskFilesOpen) setTaskFilesOpen(true)
  }, [showLandingHome, rightPanelHasFiles, taskFilesOpen, rightPanelFits, setTaskFilesOpen])
  useEffect(() => {
    const onUploaded = () => {
      if (showLandingHome || !rightPanelFits || autoTaskFilesClosedRef.current) return
      rightPanelUserCollapsedRef.current = false
      setTaskFilesOpen(true)
    }
    window.addEventListener('prismclaw:files-uploaded', onUploaded)
    return () => window.removeEventListener('prismclaw:files-uploaded', onUploaded)
  }, [showLandingHome, rightPanelFits, setTaskFilesOpen])
  const handleToggleRightPanel = useCallback(() => {
    if (!rightPanelFits) return
    setTaskFilesOpen((prev) => {
      const next = !prev
      rightPanelUserCollapsedRef.current = !next
      return next
    })
  }, [rightPanelFits, setTaskFilesOpen])
  // 网页来源交给系统浏览器新标签；RAG / 后端结构化来源走右栏 file-viewer。
  const handleOpenSource = useCallback((source: ReferenceSource) => {
    if (referenceIsRag(source)) {
      filePreview.openSourceInPanel(source)
      return
    }
    const url = normalizeReferenceUrl(source.url)
    if (url) openExternal(url)
  }, [filePreview.openSourceInPanel])

  /* ---- 预览栏可拖拽宽度：列表态 / 预览态各自记忆一份 ---- */
  const [rightListWidth, setRightListWidth] = useState<number>(() =>
    readStoredWidth(RIGHT_LIST_WIDTH_KEY, RIGHT_LIST_DEFAULT_WIDTH),
  )
  const [rightPreviewWidth, setRightPreviewWidth] = useState<number>(() =>
    readStoredWidth(RIGHT_PREVIEW_WIDTH_KEY, RIGHT_PREVIEW_DEFAULT_WIDTH),
  )
  // 三栏父容器的实测宽度：窗口缩放时靠它把预览栏重新夹回可视范围
  const layoutRef = useRef<HTMLDivElement>(null)
  const [layoutWidth, setLayoutWidth] = useState<number>(() =>
    typeof window === 'undefined' ? 0 : window.innerWidth,
  )
  useEffect(() => {
    const el = layoutRef.current
    if (el === null || typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver((entries) => {
      const next = entries[0]?.contentRect.width
      if (typeof next === 'number' && next > 0) setLayoutWidth(next)
    })
    observer.observe(el)
    return () => observer.disconnect()
  }, [])

  const hasFilePreview = Boolean(filePreview.selectedFile)
  const rightPanelMinWidth = hasFilePreview ? RIGHT_PREVIEW_MIN_WIDTH : RIGHT_LIST_MIN_WIDTH
  // 上限 = 容器宽 − 侧栏 − 把手 − 咨询栏最小宽；再宽就会把咨询栏挤变形
  const rightPanelMaxWidth = Math.max(
    rightPanelMinWidth,
    layoutWidth - (sidebarCollapsed ? 0 : SIDEBAR_WIDTH) - RIGHT_RESIZER_WIDTH - MAIN_COLUMN_MIN_WIDTH,
  )
  const rightPanelRawWidth = hasFilePreview ? rightPreviewWidth : rightListWidth
  const rightPanelWidth = Math.round(
    Math.max(rightPanelMinWidth, Math.min(rightPanelRawWidth, rightPanelMaxWidth)),
  )
  const commitRightPanelWidth = useCallback(
    (next: number) => {
      if (hasFilePreview) setRightPreviewWidth(next)
      else setRightListWidth(next)
    },
    [hasFilePreview],
  )
  const resetRightPanelWidth = useCallback(() => {
    commitRightPanelWidth(hasFilePreview ? RIGHT_PREVIEW_DEFAULT_WIDTH : RIGHT_LIST_DEFAULT_WIDTH)
  }, [hasFilePreview, commitRightPanelWidth])
  // 宽度通过 CSS 变量下发给预览栏：拖动时由 ResizeHandle 命令式覆写，
  // 这里只负责在 state 变化（松手提交 / 窗口夹取 / 切换模式）后同步一次，
  // 避免 React 持有 style 反而在拖动中途把值冲掉。
  useEffect(() => {
    layoutRef.current?.style.setProperty('--right-panel-w', `${rightPanelWidth}px`)
  }, [rightPanelWidth])
  // 拖动中只改 CSS 变量（不落 state），松手才写 localStorage
  useEffect(() => {
    if (typeof window === 'undefined') return
    window.localStorage.setItem(RIGHT_LIST_WIDTH_KEY, String(rightListWidth))
  }, [rightListWidth])
  useEffect(() => {
    if (typeof window === 'undefined') return
    window.localStorage.setItem(RIGHT_PREVIEW_WIDTH_KEY, String(rightPreviewWidth))
  }, [rightPreviewWidth])

  useEffect(() => {
    if (!autoSidebarCollapsedRef.current) {
      prevSidebarCollapsedRef.current = sidebarCollapsed
    }
  }, [sidebarCollapsed])

  useEffect(() => {
    if (!autoTaskFilesClosedRef.current) {
      prevTaskFilesOpenRef.current = taskFilesOpen
    }
  }, [taskFilesOpen])

  useEffect(() => {
    const CHAT_MIN_W = 550
    const LEFT_W = 240
    const RIGHT_W = 340
    const OUTER_W = 24

    const evaluate = () => {
      const w = typeof window !== 'undefined' ? window.innerWidth : 0
      const needLeft = CHAT_MIN_W + LEFT_W + OUTER_W
      const needBoth = CHAT_MIN_W + LEFT_W + RIGHT_W + OUTER_W

      if (w < needBoth) {
        if (taskFilesOpen) {
          autoTaskFilesClosedRef.current = true
          setTaskFilesOpen(false)
        }
      } else if (autoTaskFilesClosedRef.current) {
        autoTaskFilesClosedRef.current = false
        setTaskFilesOpen(prevTaskFilesOpenRef.current)
      }

      if (w < needLeft) {
        if (!sidebarCollapsed) {
          autoSidebarCollapsedRef.current = true
          setSidebarCollapsed(true)
        }
      } else if (autoSidebarCollapsedRef.current) {
        autoSidebarCollapsedRef.current = false
        setSidebarCollapsed(prevSidebarCollapsedRef.current)
      }
    }

    evaluate()
    window.addEventListener('resize', evaluate)
    return () => window.removeEventListener('resize', evaluate)
  }, [setSidebarCollapsed, sidebarCollapsed, taskFilesOpen])

  useEffect(() => {
    if (!userMenuOpen) return
    const onMouseDown = (e: MouseEvent) => {
      const target = e.target as Node | null
      if (!target) return
      if (userMenuRef.current?.contains(target)) return
      if (userMenuButtonRef.current?.contains(target)) return
      setUserMenuOpen(false)
    }
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setUserMenuOpen(false)
    }
    window.addEventListener('mousedown', onMouseDown)
    window.addEventListener('keydown', onKeyDown)
    return () => {
      window.removeEventListener('mousedown', onMouseDown)
      window.removeEventListener('keydown', onKeyDown)
    }
  }, [userMenuOpen])

  const normalizeBackendError = useCallback((raw: string) => {
    const text = (raw || '').trim()
    if (!text) return '操作失败'
    try {
      const parsed = JSON.parse(text) as unknown
      if (parsed && typeof parsed === 'object') {
        const detail = (parsed as { detail?: unknown }).detail
        if (typeof detail === 'string' && detail.trim()) return detail.trim()
      }
    } catch {}
    return text
  }, [])

  const loadWorkspaces = useCallback(async (): Promise<void> => {
    if (!token) return
    setWorkspacesLoading(true)
    setWorkspacesError(null)
    try {
      const res = await fetch(apiUrl('/api/workspaces'), {
        headers: { Authorization: `Bearer ${token}` },
      })
      if (res.status === 401) {
        logout()
        throw new Error('登录已过期，请重新登录')
      }
      if (!res.ok) throw new Error(`HTTP ${res.status}`)
      const data = (await res.json()) as { workspaces?: Array<{ id?: unknown; name?: unknown }> }
      const list = Array.isArray(data.workspaces)
        ? data.workspaces
            .map((w) => ({
              id: typeof w?.id === 'string' ? w.id : '',
              name: typeof w?.name === 'string' ? w.name : '',
            }))
            .filter((w) => w.id)
        : []
      setWorkspaces(list.length > 0 ? list : [{ id: DEFAULT_WORKSPACE_ID, name: DEFAULT_WORKSPACE_NAME }])
    } catch (err) {
      const msg = err instanceof Error ? err.message : '加载失败'
      setWorkspacesError(normalizeBackendError(String(msg)))
    } finally {
      setWorkspacesLoading(false)
    }
  }, [logout, normalizeBackendError, setWorkspaces, token])

  const handleCreateServerWorkspace = useCallback(async (name: string): Promise<void> => {
    if (!token) throw new Error('未登录')
    const trimName = name.trim()
    if (!trimName) throw new Error('请输入工作区名称')
    const baseId = trimName
      .replace(/[^a-zA-Z0-9\u4e00-\u9fa5_-]+/g, '-')
      .replace(/-+/g, '-')
      .replace(/^-+|-+$/g, '')

    let attempt = 0
    const maxAttempts = 3
    while (attempt < maxAttempts) {
      const suffix = attempt === 0 ? '' : `-${Date.now().toString(36).slice(-4)}`
      const id = (baseId || `ws`).slice(0, 64 - suffix.length) + suffix
      if (!id) throw new Error('无法生成工作区 ID')

      const res = await fetch(apiUrl('/api/workspaces'), {
        method: 'POST',
        headers: {
          Authorization: `Bearer ${token}`,
          'Content-Type': 'application/json',
        },
        body: JSON.stringify({ id, name: trimName }),
      })
      if (res.status === 401) {
        logout()
        throw new Error('登录已过期，请重新登录')
      }
      if (res.status === 409) {
        attempt += 1
        if (attempt >= maxAttempts) {
          throw new Error('工作区 ID 冲突，请更换名称重试')
        }
        continue
      }
      if (!res.ok) {
        const text = await res.text().catch(() => '')
        throw new Error(normalizeBackendError(text || `HTTP ${res.status}`))
      }
      await loadWorkspaces()
      setActiveWorkspaceId(id)
      return
    }
  }, [loadWorkspaces, logout, normalizeBackendError, setActiveWorkspaceId, token])

  const handleUploadServerFiles = useCallback(async (files: File[]): Promise<void> => {
    if (!token) throw new Error('未登录')
    if (files.length === 0) return
    const form = new FormData()
    for (const f of files) {
      const rel = (f as any).relativePath || (f as any).webkitRelativePath || f.name
      form.append('files', f, rel)
    }
    const params = new URLSearchParams()
    params.set('workspace_id', activeWorkspaceId || 'default')
    if (activeConvId) params.set('session_id', activeConvId)
    const res = await fetch(
      apiUrl(`/api/files/upload?${params.toString()}`),
      {
        method: 'POST',
        headers: { Authorization: `Bearer ${token}` },
        body: form,
      },
    )
    if (res.status === 401) {
      logout()
      throw new Error('登录已过期，请重新登录')
    }
    if (!res.ok) {
      const text = await res.text().catch(() => '')
      throw new Error(normalizeBackendError(text || `HTTP ${res.status}`))
    }
    const data = (await res.json()) as { files: unknown[]; skipped: SkippedFile[]; session_id?: string }
    // 后端自动创建 session_id 时（无 activeConvId 的新对话场景），同步到 store
    if (!activeConvId && data.session_id) {
      useSessionStore.getState().setActiveConvId(data.session_id)
    }
    if (data.skipped && data.skipped.length > 0) {
      throw new Error(data.skipped.map((s) => skipCodeToMessage(s.code, s.name)).join('；'))
    }
  }, [activeConvId, activeWorkspaceId, logout, normalizeBackendError, token])

  const handleRemoveServerWorkspace = useCallback(async (id: string): Promise<{ ok: boolean; failedSessions?: number }> => {
    if (!token) throw new Error('未登录')
    if (id === 'default') throw new Error('默认工作区不能删除')
    const res = await fetch(apiUrl(`/api/workspaces/${encodeURIComponent(id)}`), {
      method: 'DELETE',
      headers: { Authorization: `Bearer ${token}` },
    })
    if (res.status === 401) {
      logout()
      throw new Error('登录已过期，请重新登录')
    }
    if (!res.ok) {
      const text = await res.text().catch(() => '')
      throw new Error(normalizeBackendError(text || `HTTP ${res.status}`))
    }
    // G3 规则 7：读取清理结果，failed_sessions > 0 由上层提示"部分会话清理失败"，不静默
    const data = (await res.json().catch(() => ({}))) as { ok?: boolean; failed_sessions?: number }
    if (data.ok === false) {
      // DELETE 200 但 rmtree（含复活复查）全部失败：目录与 meta 保留、可重试，
      // 不当成功处理——不刷新列表、不回落 default，由上层提示重试
      return { ok: false, failedSessions: data.failed_sessions ?? 0 }
    }
    await loadWorkspaces()
    if (activeWorkspaceId === id) {
      setActiveWorkspaceId('default')
    }
    return { ok: true, failedSessions: data.failed_sessions ?? 0 }
  }, [activeWorkspaceId, loadWorkspaces, logout, normalizeBackendError, setActiveWorkspaceId, token])

  // 工作区改名（G1）：只改展示名；失败抛错由菜单改名面板显示
  const handleRenameServerWorkspace = useCallback(async (id: string, name: string): Promise<void> => {
    if (!token) throw new Error('未登录')
    const trimName = name.trim()
    if (!trimName) throw new Error('请输入工作区名称')
    const res = await fetch(apiUrl(`/api/workspaces/${encodeURIComponent(id)}`), {
      method: 'PATCH',
      headers: {
        Authorization: `Bearer ${token}`,
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({ name: trimName }),
    })
    if (res.status === 401) {
      logout()
      throw new Error('登录已过期，请重新登录')
    }
    if (!res.ok) {
      const text = await res.text().catch(() => '')
      throw new Error(normalizeBackendError(text || `HTTP ${res.status}`))
    }
    await loadWorkspaces()
  }, [loadWorkspaces, logout, normalizeBackendError, token])

  useEffect(() => {
    if (!token) return
    void loadWorkspaces()
  }, [token, loadWorkspaces])

  useEffect(() => {
    const previous = previousWorkspaceIdRef.current
    previousWorkspaceIdRef.current = backendWorkspaceId
    if (previous === null || previous === backendWorkspaceId) return
    // historyStatus 已下沉 store 且按会话维度独立，切换工作区无需重置任何加载标记。
    // 若当前选中的会话属于新工作区（跨工作区点击任务），保留选中；否则清空。
    const currentConvId = useSessionStore.getState().activeConvId
    const pendingOpen = conversationOpenTargetRef.current
    if (
      pendingOpen?.sessionId === currentConvId &&
      pendingOpen.workspaceId === backendWorkspaceId
    ) return
    const conv = useSessionStore.getState().conversations.find((c) => c.id === currentConvId)
    if (!conv || (conv.workspaceId || 'default') !== backendWorkspaceId) {
      setActiveConvId(null)
    }
  }, [backendWorkspaceId, setActiveConvId])

  useEffect(() => {
    // 仅在工作区列表已加载完成时做校验，避免列表还在拉取就把
    //  localStorage 恢复的 activeWorkspaceId 强制回落到 default。
    if (workspaces.length === 0 || workspacesLoading) return
    const found = workspaces.find((w) => w.id === activeWorkspaceId)
    if (found) return
    // 工作区列表可能比刚创建的会话旧；活跃会话的工作区是更直接的上下文证据，
    // 不能因为一次滞后的 GET /api/workspaces 把会话与附件打回 default。
    const activeConv = conversations.find((c) => c.id === activeConvId)
    if (activeConv && (activeConv.workspaceId || 'default') === activeWorkspaceId) return
    console.warn(
      '[ChatPage] activeWorkspaceId 不在 workspaces 列表中，强制回落 default。',
      { activeWorkspaceId, available: workspaces.map((w) => w.id) },
    )
    setActiveWorkspaceId('default')
  }, [activeWorkspaceId, activeConvId, conversations, setActiveWorkspaceId, workspaces, workspacesLoading])

  return (
    <div className="h-screen bg-[var(--c-canvas)] text-[var(--c-text)] p-3">
      <div className="h-full w-full rounded-[var(--radius-card)] overflow-hidden flex flex-col">
      <div
        ref={layoutRef}
        className="flex flex-1 overflow-hidden relative bg-[var(--c-canvas)]"
      >
        <ErrorBanner
          visible={wsState === 'disconnected' && Boolean(wsDebug)}
          onReconnect={forceReconnect}
          details={wsDebug}
        />

        <ChatSidebar
          sidebarCollapsed={sidebarCollapsed}
          activeSection={activeSection}
          activeConvId={activeConvId}
          onNavigate={setActiveSection}
          onNewSession={handleNewSession}
          allTasksExpanded={allTasksExpanded}
          setAllTasksExpanded={setAllTasksExpanded}
          sessionSearchOpen={sessionSearchOpen}
          setSessionSearchOpen={setSessionSearchOpen}
          setSessionSearchQuery={setSessionSearchQuery}
          historySortOpen={historySortOpen}
          setHistorySortOpen={setHistorySortOpen}
          historySortRef={historySortRef}
          historyGroupBy={historyGroupBy}
          setHistoryGroupBy={setHistoryGroupBy}
          historySortBy={historySortBy}
          setHistorySortBy={setHistorySortBy}
          historyFilter={historyFilter}
          setHistoryFilter={setHistoryFilter}
          groupedHistoryConversations={groupedHistoryConversations}
          collapsedWsGroups={collapsedWsGroups}
          setCollapsedWsGroups={setCollapsedWsGroups}
          wsListVisibleCount={wsListVisibleCount}
          setWsListVisibleCount={setWsListVisibleCount}
          onNewSessionInWorkspace={handleNewSessionInWorkspace}
          onRenameSession={handleRenameSession}
          onDeleteSession={handleDeleteRequest}
          convStates={convStates}
          unreadConvIds={unreadConvIds}
          backendWorkspaceId={backendWorkspaceId}
          setActiveWorkspaceId={setActiveWorkspaceId}
          setActiveSection={setActiveSection}
          onSelectSession={handleSelectSession}
          userMenuOpen={userMenuOpen}
          setUserMenuOpen={setUserMenuOpen}
          userMenuRef={userMenuRef}
          userMenuButtonRef={userMenuButtonRef}
          setSettingsPageOpen={setSettingsPageOpen}
          theme={theme}
          setTheme={setTheme}
          logout={logout}
          displayName={nickname || userId}
          unreadNotificationCount={notifications.unread}
          onOpenNotifications={() => {
            setNotificationCenterOpen(true)
            void notifications.markAllRead()
          }}
          formatRelativeTime={formatRelativeTime}
        />

        {activeSection === 'chat' && (
          <>
            <ChatSection
              key={activeConvId ?? 'landing'}
              sidebarCollapsed={sidebarCollapsed}
              onToggleSidebar={toggleSidebar}
              onNewSession={handleNewSession}
              title={conversations.find((c) => c.id === activeConvId)?.title ?? ''}
              isLanding={showLandingHome}
              showPanelButton={!showLandingHome && rightPanelFits}
              taskFilesOpen={taskFilesOpen}
              onTogglePanel={handleToggleRightPanel}
              onOpenTrajectory={() => setTrajectoryOpen(true)}
              headerLeft={returnButton}
              token={token ?? ''}
              workspaceId={backendWorkspaceId}
              layout={showLandingHome ? 'landing' : 'default'}
              workspaces={workspaces}
              onSelectWorkspace={(id: string) => setActiveWorkspaceId(id)}
              onCreateServerWorkspace={handleCreateServerWorkspace}
              onUploadServerFiles={handleUploadServerFiles}
              onRemoveServerWorkspace={handleRemoveServerWorkspace}
              onRenameServerWorkspace={handleRenameServerWorkspace}
              isWorkspacesLoading={workspacesLoading}
              onOpenSource={handleOpenSource}
              conversationId={activeConvId ?? ''}
              controller={controller}
              prefillInput={navigationPrefill}
              onPrefillConsumed={handlePrefillConsumed}
              onOpenFilePreview={filePreview.openFileFromOutputList}
              showLandingHome={showLandingHome}
              editorRef={editorRef}
            />
            {/* 拖拽分隔条：仅在预览栏展开且非落地页时出现 */}
            {taskFilesOpen && !showLandingHome && (
              <RightPanelResizer
                width={rightPanelWidth}
                min={rightPanelMinWidth}
                max={rightPanelMaxWidth}
                onDrag={(next) => layoutRef.current?.style.setProperty('--right-panel-w', `${next}px`)}
                onCommit={commitRightPanelWidth}
                onReset={resetRightPanelWidth}
              />
            )}
            <ChatRightPanel
              showLandingHome={showLandingHome}
              taskFilesOpen={taskFilesOpen}
              width={rightPanelWidth}
              workspaceId={backendWorkspaceId}
              selectedFile={filePreview.selectedFile}
              previewBlob={filePreview.previewBlob}
              reviewingChange={filePreview.reviewingChange}
              activeSource={filePreview.activeSource}
              reviewHtml={filePreview.reviewHtml}
              reviewHtmlError={filePreview.reviewHtmlError}
              selectedFileError={filePreview.selectedFileError}
              activeConvId={activeConvId}
              token={token}
              extraUploadSessionIds={extraUploadSessionIds}
              onFilesPresenceChange={setRightPanelHasFiles}
              openFileFromOutputList={filePreview.openFileFromOutputList}
              downloadSingleFile={filePreview.downloadSingleFile}
              closePreviewModal={filePreview.closePreviewModal}
              retrySelectedFile={filePreview.retrySelectedFile}
              reviewHandlers={filePreview.reviewHandlers}
              activeDocId={activeDocId}
              documentNotice={lastDocumentNotice}
              onInsertDocChip={handleInsertDocChip}
              onSettleReady={handleDocSettleReady}
            />
          </>
        )}

        {activeSection === 'files' && (
          <ScheduledTasksPage
            token={token}
            onSelectSession={handleSelectSession as (convId: string) => Promise<void>}
            onLogout={logout}
          />
        )}

        {activeSection === 'experts' && <SkillsPanel />}

        {activeSection === 'outbox' && (
          <OutboxPage token={token} onSelectSession={handleSelectSession} />
        )}

        {activeSection.startsWith('domain:') && (
          <DomainSection domainKey={activeSection.slice('domain:'.length)} />
        )}
      </div>
      </div>

      <CommandPalette
        open={commandPaletteOpen}
        conversations={conversations}
        theme={theme}
        onClose={() => setCommandPaletteOpen(false)}
        onSelect={handlePaletteSelect}
      />

      <ShortcutsModal open={shortcutsOpen} onClose={() => setShortcutsOpen(false)} />

      {/* 运行轨迹 Modal: 弹出审计面板, 不占用咨询区 */}
      <TrajectoryPanel
        open={trajectoryOpen}
        onClose={() => setTrajectoryOpen(false)}
        sessionId={activeConvId ?? null}
        token={token}
        onUnauthorized={logout}
      />

      <ConfirmModal
        open={pendingDelete !== null}
        title="删除会话？"
        message={`将永久删除"${pendingDelete?.title ?? ''}"及其消息，且无法撤销。`}
        confirmLabel="删除"
        destructive
        onConfirm={handleDeleteConfirm}
        onCancel={() => setPendingDelete(null)}
      />

      <SessionSearchModal
        open={sessionSearchOpen}
        onClose={() => {
          setSessionSearchOpen(false)
          setSessionSearchQuery('')
        }}
        query={sessionSearchQuery}
        onQueryChange={setSessionSearchQuery}
        results={sessionSearchResults}
        activeIndex={sessionSearchActiveIndex}
        onActiveIndexChange={setSessionSearchActiveIndex}
        onSelect={(id) => {
          setSessionSearchOpen(false)
          setSessionSearchQuery('')
          setActiveSection('chat')
          void handleSelectSession(id)
        }}
        totalCount={sessionSearchBase.length}
      />

      <NotificationCenterModal
        open={notificationCenterOpen}
        onClose={() => setNotificationCenterOpen(false)}
        items={notifications.items}
        loading={notifications.loading}
        loadingMore={notifications.loadingMore}
        hasMore={notifications.hasMore}
        error={notifications.error}
        onLoadMore={notifications.loadMore}
      />

      <WorkspaceSelectorModal
        open={workspaceSelectOpen}
        onClose={() => setWorkspaceSelectOpen(false)}
        workspaces={workspaces}
        activeWorkspaceId={activeWorkspaceId}
        onSelectWorkspace={(id) => {
          setActiveWorkspaceId(id)
          setWorkspaceSelectOpen(false)
        }}
        onRefresh={() => void loadWorkspaces()}
        busy={false}
        loading={workspacesLoading}
        error={workspacesError}
      />

      <SettingsPage
        open={settingsPageOpen}
        onClose={() => setSettingsPageOpen(false)}
        displayName={nickname || userId || null}
        onLogout={logout}
        desktopNotifications={prefDesktopNotifications}
        onToggleDesktopNotifications={() => {
          const next = !prefDesktopNotifications
          if (!next) {
            setPrefDesktopNotifications(false)
            return
          }
          if (typeof window === 'undefined') {
            setPrefDesktopNotifications(true)
            return
          }
          if (!window.isSecureContext) {
            setPrefDesktopNotifications(false)
            return
          }
          const anyWin = window as any
          const Notif = anyWin.Notification as typeof Notification | undefined
          if (!Notif) {
            setPrefDesktopNotifications(true)
            return
          }
          if (Notif.permission === 'granted') {
            setPrefDesktopNotifications(true)
            return
          }
          if (Notif.permission === 'denied') {
            setPrefDesktopNotifications(false)
            return
          }
          Notif.requestPermission()
            .then((perm: NotificationPermission) => {
              const granted = perm === 'granted'
              setPrefDesktopNotifications(granted)
              setNotificationPermission(perm as 'granted' | 'denied' | 'default')
            })
            .catch(() => setPrefDesktopNotifications(false))
        }}
        notificationPermission={notificationPermission}
        onTestDesktopNotification={handleTestDesktopNotification}
        theme={theme}
        onChangeTheme={setTheme}
        chatWidth={chatWidth}
        onChangeChatWidth={setChatWidth}
        chatFont={chatFont}
        onChangeChatFont={setChatFont}
        chatFontSize={chatFontSize}
        onChangeChatFontSize={setChatFontSize}
      />

    </div>
  )
}
