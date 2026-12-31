import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type RefObject,
} from 'react'
import { useVirtualizer } from '@tanstack/react-virtual'
import { ArrowDown, Loader2, ShieldAlert } from 'lucide-react'
import type { AttachmentBlock, Message, ReferenceSource, Workspace } from '../../types'
import MessageBubble, { extractQuestionPlainText } from './MessageBubble'
import EmptyStateSuggestions from './EmptyStateSuggestions'
import ChatInputBox, { type ChatInputBoxProps } from './ChatInputBox'
import type { RichInputHandle } from './RichInput'
import { collectChips, encodeChip, hasPlainText, markersToReadable } from '../../lib/chat/inputMarkers'
import ClarifyCard from './ClarifyCard'
import ExpertRecommendCard from './ExpertRecommendCard'
import ExpertHintBar from './ExpertHintBar'
import {
  mergeHintCandidates,
  normalizeRecommendations,
  withHintAvatars,
} from '../../lib/chat/expertHint'
import { useExpertRecommendDwell } from '../../hooks/chat/useExpertRecommendDwell'
import QueueBar from './QueueBar'
import TurnNavigator, { TURN_NAV_MIN_GAP_PX, type TurnNavItem } from './TurnNavigator'
import { MessageSkeleton } from '../ui/Skeleton'
import ServerWorkspaceManager from '../file/ServerWorkspaceManager'
import { UploadQueueModal, UploadTicker, type UploadTask } from '../file/UploadQueue'
import { useStreamingVoiceInput } from '../../hooks/chat/useStreamingVoiceInput'
import {
  buildOutgoingAttachments,
  contentToPlainText,
  fileAttachmentId,
  isInlineImageAttachment,
  missingAttachmentIds,
  MAX_FILES_PER_MESSAGE,
  type PendingAttachment,
  type PendingUpload,
  skipCodeToMessage,
  type SkippedFile,
  type UploadedWorkspaceFile,
} from '../../lib/chat/attachments'
import type { ComposerPrefill } from '../../types/chat'
import {
  fileToImageBlock,
  isImageError,
  MAX_IMAGES_PER_MESSAGE,
} from '../../lib/file/image'
import { messagePresentationKey, STREAMING_MESSAGE_ID } from '../../lib/chat/messageIdentity'
import { shouldClearPrefillInput } from '../../lib/chat/prefillInput'
import { apiUrl } from '../../lib/system-adapter'
import { getDocumentQuote } from '../../lib/chat/prismDocApi'
import { useToast } from '../../lib/toast'
import { useChatStore, useSessionStore } from '../../stores'
import {
  beginExpertStateSync,
  commitSelectedSkillIdsSync,
  DRAFT_SESSION_KEY,
  EMPTY_EXPERT_STATE,
  queueSessionMutation,
} from '../../stores/session'
import { selectAnswerText, type OutboxItem } from '../../stores/chat'
import { useChatScrollController } from '../../hooks/chat/useChatScroll'
import { useClarifyFlow } from '../../hooks/chat/useClarifyFlow'
import { usePhaseClock } from '../../hooks/chat/usePhaseClock'
import {
  EXPERT_UNAVAILABLE_TEXT,
  useExpertSelection,
} from '../../hooks/chat/useExpertSelection'
import { useExpertsCatalog } from '../../hooks/chat/useExpertsCatalog'
import { useExpertSuggest } from '../../hooks/chat/useExpertSuggest'
import { useExpertCatalog, useSkillCatalog } from '../../hooks/chat/useCatalogs'
import type { ConversationController } from '../../hooks/chat/useConversationController'
import { CHAT_WIDTH_DEFAULT, useUiStore } from '../../stores/ui'
import landingLogo from '../../images/logo/logo_512x512.png'

interface Props {
  token: string
  workspaceId: string
  conversationId: string
  // 会话级状态（messages/流式/队列/历史加载态）一律由本组件直接订阅 store，
  // 会话级动作（发送/中止/重试/澄清/确认/队列）统一走 controller——
  // 不再经 ChatPage → ChatSection 逐层透传（原 16 个会话级 props 已移除）。
  controller: ConversationController
  prefillInput?: ComposerPrefill | null
  /** 预填应用完成（含附件注入）后回调；autoSend 在消息进入发送链路后才消费。 */
  onPrefillConsumed?: (nonce?: number) => void
  onOpenFilePreview?: (path: string) => void
  layout?: 'default' | 'landing'
  workspaces?: Workspace[]
  onSelectWorkspace?: (id: string) => void
  onCreateServerWorkspace?: (name: string) => Promise<void>
  onUploadServerFiles?: (files: File[]) => Promise<void>
  onRemoveServerWorkspace?: (id: string) => Promise<{ ok: boolean; failedSessions?: number }>
  onRenameServerWorkspace?: (id: string, name: string) => Promise<void>
  isWorkspacesLoading?: boolean
  /** 点击参考来源条目：外链新标签打开，RAG 来源进右侧栏 */
  onOpenSource?: (source: ReferenceSource) => void
  /** 输入框句柄归 ChatPage 所有：右栏「引用到咨询框」经它插入 doc chip */
  editorRef: RefObject<RichInputHandle | null>
}

// zustand selector 的 fallback 必须是稳定引用，否则每次 store 变更都触发重渲染。
const EMPTY_MESSAGES: Message[] = []
const EMPTY_OUTBOX: OutboxItem[] = []

const WELCOME_CHOICE_CARD =
  '我们接下来做点什么？'
/** 轮次导航判定「顶部正在阅读的提问」的视口偏移（px） */
const ACTIVE_TURN_TOP_PX = 96

export default function ChatArea({
  token,
  workspaceId,
  conversationId,
  controller,
  prefillInput,
  onPrefillConsumed,
  onOpenFilePreview,
  layout,
  workspaces,
  onSelectWorkspace,
  onCreateServerWorkspace,
  onUploadServerFiles,
  onRemoveServerWorkspace,
  onRenameServerWorkspace,
  isWorkspacesLoading = false,
  onOpenSource,
  editorRef,
}: Props) {
  const { toast } = useToast()
  const { selectExpert, pruneSkillsForExpert } = useExpertSelection(token)
  const { isExpertAvailable } = useExpertsCatalog(token)
  const { skills, loaded: skillsLoaded } = useSkillCatalog(true, token)
  // 头像 URL 取自 /api/experts 目录项（服务端单点生成、含 mtime 版本号，
  // 见 backend/src/prismclaw/lib/avatars.py「不允许各写一遍」）；卡片缺项走 monogram。
  const { experts: expertCatalogItems } = useExpertCatalog(true, token)
  const expertAvatarUrls = useMemo(() => {
    const map: Record<string, string | undefined> = {}
    for (const item of expertCatalogItems) map[item.id] = item.avatarUrl
    return map
  }, [expertCatalogItems])
  const [input, setInput] = useState('')
  const [pendingAttachments, setPendingAttachments] = useState<PendingAttachment[]>([])
  const pendingAttachmentsRef = useRef<PendingAttachment[]>([])
  pendingAttachmentsRef.current = pendingAttachments
  const [isUploading, setIsUploading] = useState(false)
  const [isOptimizing, setIsOptimizing] = useState(false)
  const [isDragging, setIsDragging] = useState(false)
  const [uploadTasks, setUploadTasks] = useState<UploadTask[]>([])
  const [uploadQueueOpen, setUploadQueueOpen] = useState(false)
  const uploadQueueClearTimerRef = useRef<number | null>(null)
  const uploadSessionIdRef = useRef<string | null>(null)

  useEffect(() => {
    return () => {
      if (uploadQueueClearTimerRef.current) {
        window.clearTimeout(uploadQueueClearTimerRef.current)
        uploadQueueClearTimerRef.current = null
      }
    }
  }, [])
  const submitInFlightRef = useRef(false)
  const submitCooldownUntilRef = useRef(0)
  const fileInputRef = useRef<HTMLInputElement>(null)
  const dragCounterRef = useRef(0)

  // ── 会话级状态：直接订阅 store（单真相源），不再经 props 透传 ──
  const messages = useChatStore((s) => s.convStates[conversationId]?.messages ?? EMPTY_MESSAGES)
  const answerText = useChatStore((s) => {
    const conv = s.convStates[conversationId]
    return conv ? selectAnswerText(conv) : ''
  })
  const isStreaming = useChatStore((s) => s.convStates[conversationId]?.isStreaming ?? false)
  const isQueued = useChatStore((s) => s.convStates[conversationId]?.isQueued ?? false)
  const queuePosition = useChatStore((s) => s.convStates[conversationId]?.queuePosition ?? 0)
  const isLoadingHistory = useChatStore(
    (s) => s.convStates[conversationId]?.historyStatus === 'loading',
  )
  const outbox = useChatStore((s) => s.convStates[conversationId]?.outbox ?? EMPTY_OUTBOX)
  const queuedUserMessages = useMemo(
    () =>
      outbox.map((m) => ({
        id: m.id,
        text:
          markersToReadable(m.text).trim() ||
          (m.attachments.length > 0 ? `附件任务（${m.attachments.length} 个）` : '未命名任务'),
      })),
    [outbox],
  )

  // 从 activeTaskRuntime 读取统一运行态，避免前端维护第二份影子状态。
  const liveTaskRuntime = useChatStore(
    (s) => s.convStates[conversationId]?.activeTaskRuntime ?? null,
  )
  // 风险确认操作条：可见性由 runGate 派生（见下方 liveRunGate），文案仍读运行时投影。
  const confirmationDisabled = !conversationId || controller.wsState !== 'ready' || isStreaming
  const liveToolCalls = liveTaskRuntime?.tool_calls ?? []
  const liveSubagentItems = useMemo(
    () => liveTaskRuntime?.subagent_trace ?? [],
    [liveTaskRuntime],
  )
  // 执行过程中实时同步的 timeline 节点，用于合成 streaming 消息（ExecutionTimeline 消费）。
  const liveTimeline = useChatStore(
    (s) => s.convStates[conversationId]?.timeline ?? [],
  )
  // 执行心跳阶段（set_phase patch 驱动；仅传给 StepTimeline 用于步骤状态显示）
  const livePhase = useChatStore(
    (s) => s.convStates[conversationId]?.phase ?? null,
  )
  // runGate: HITL 单一真相源。取代 phase.state 的 awaiting_clarification 语义。
  const liveRunGate = useChatStore(
    (s) => s.convStates[conversationId]?.runGate ?? null,
  )
  // 确认操作条可见性与侧栏「等待确认」标签同源，不再各自从 task.state 派生。
  const confirmationVisible = liveRunGate === 'awaiting_confirmation'
  // phaseAt = 该相位 patch 到达的本地时刻（store 记），仅供心跳基线校正；
  // 计时纪元是本轮开始时刻 runStartedAt（心跳帧到达前界面就该计数）。
  const livePhaseAt = useChatStore(
    (s) => s.convStates[conversationId]?.phaseAt ?? null,
  )
  const liveRunStartedAt = useChatStore(
    (s) => s.convStates[conversationId]?.runStartedAt ?? null,
  )
  const liveIsStreaming = useChatStore(
    (s) => s.convStates[conversationId]?.isStreaming ?? false,
  )
  const liveElapsedS = usePhaseClock(livePhase, livePhaseAt, liveRunStartedAt, liveIsStreaming)
  // AskUserQuestion 澄清流：解析（clarifyRequest/messages 双路径）、选择态、
  // 提交/跳过全部收口在 useClarifyFlow；本组件只消费 isClarifying（输入屏蔽）、
  // resetSelections（发送后重置）与 flow 对象（传给 ClarifyCard）。
  const clarifyFlow = useClarifyFlow(conversationId, controller)
  const markMsgClarified = useChatStore((s) => s.markMsgClarified)
  const setMessageFeedback = useChatStore((s) => s.setMessageFeedback)

  // 对话宽度：新任务页面中间栏内容区的默认宽度（px），与右侧预览栏拖拽宽度相互独立
  const chatWidth = useUiStore((s) => s.chatWidth)
  const chatFont = useUiStore((s) => s.chatFont)
  const chatFontSize = useUiStore((s) => s.chatFontSize)

  // 只作用于消息滚动区：输入框、侧栏、设置页与导出文档都不受影响。
  const conversationStyle = {
    '--chat-scale': String(chatFontSize / 14),
    '--font-conversation': chatFont === 'serif' ? 'var(--font-serif-body)' : 'var(--font-sans)',
    '--chat-tracking': chatFont === 'serif' ? '0.01em' : '0',
  } as CSSProperties

  const contentToText = useCallback((content: Message['content']): string => markersToReadable(contentToPlainText(content)), [])

  const normalizeForClipboard = useCallback((text: string): string => {
    const s = (text || '').toString().replace(/\r\n/g, '\n').replace(/\r/g, '\n')
    const lines = s.split('\n').map((l) => l.replace(/[ \t]+$/g, ''))
    const out: string[] = []
    let blankRun = 0
    for (const line of lines) {
      if (!line.trim()) {
        blankRun += 1
        if (blankRun <= 1) out.push('')
        continue
      }
      blankRun = 0
      out.push(line)
    }
    while (out.length > 0 && !out[0].trim()) out.shift()
    while (out.length > 0 && !out[out.length - 1].trim()) out.pop()
    return out.join('\n')
  }, [])

  const copyToClipboard = useCallback(async (text: string): Promise<void> => {
    const raw = normalizeForClipboard(text)
    if (!raw.trim()) return
    if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
      try {
        await navigator.clipboard.writeText(raw)
        return
      } catch {}
    }
    const el = document.createElement('textarea')
    el.value = raw
    el.setAttribute('readonly', 'true')
    el.style.position = 'fixed'
    el.style.top = '0'
    el.style.left = '0'
    el.style.width = '1px'
    el.style.height = '1px'
    el.style.opacity = '0'
    document.body.appendChild(el)
    el.focus()
    el.select()
    document.execCommand('copy')
    document.body.removeChild(el)
  }, [normalizeForClipboard])

  const handleCopy = useCallback(
    async (m: Message): Promise<void> => {
      await copyToClipboard(contentToText(m.content))
    },
    [contentToText, copyToClipboard],
  )

  const handleFeedback = useCallback(
    async (messageId: string, vote: 'up' | 'down' | null): Promise<void> => {
      if (!conversationId) return
      const prev =
        useChatStore
          .getState()
          .convStates[conversationId]?.messages?.find((m) => m.id === messageId)?.metadata?.feedback ?? null
      setMessageFeedback(conversationId, messageId, vote)
      try {
        const res = await fetch(apiUrl(`/api/sessions/${encodeURIComponent(conversationId)}/feedback`), {
          method: 'POST',
          headers: {
            Authorization: `Bearer ${token}`,
            'Content-Type': 'application/json',
          },
          body: JSON.stringify({
            message_id: messageId,
            vote: vote ?? 'none',
          }),
        })
        if (!res.ok) throw new Error('feedback failed')
      } catch {
        setMessageFeedback(conversationId, messageId, prev)
      }
    },
    [conversationId, setMessageFeedback, token],
  )

  const activeConvId = useSessionStore((s) => s.activeConvId)

  const uploadFiles = useCallback(
    async (
      files: File[],
      signal?: AbortSignal,
    ): Promise<{ uploaded: UploadedWorkspaceFile[]; skipped: SkippedFile[] }> => {
      const form = new FormData()
      for (const f of files) {
        // Preserve the original directory structure (folder uploads) by passing
        // the relative path as the multipart filename.
        const rel = (f as any).relativePath || (f as any).webkitRelativePath || f.name
        form.append('files', f, rel)
      }
      const params = new URLSearchParams()
      params.set('workspace_id', workspaceId || 'default')
      const uploadSessionId = activeConvId || uploadSessionIdRef.current
      if (uploadSessionId) params.set('session_id', uploadSessionId)
      const res = await fetch(
        apiUrl(`/api/files/upload?${params.toString()}`),
        {
        method: 'POST',
        headers: { Authorization: `Bearer ${token}` },
        body: form,
        signal,
        },
      )
      if (!res.ok) {
        const text = await res.text().catch(() => '')
        throw new Error(text || `上传失败（HTTP ${res.status}）`)
      }
      const data = (await res.json()) as {
        files: UploadedWorkspaceFile[]
        skipped: SkippedFile[]
        session_id?: string
      }
      // 后端自动创建 session_id 时（无 activeConvId 的新对话场景）：仅记住它，
      // 让本轮后续附件复用同一上传目录；不触碰 activeConvId。
      if (!activeConvId && !uploadSessionIdRef.current && data.session_id) {
        uploadSessionIdRef.current = data.session_id
      }
      if ((data.files?.length ?? 0) > 0) {
        // 通知咨询页右栏：有新上传，刷新「我的上传」并按需展开。
        window.dispatchEvent(new CustomEvent('prismclaw:files-uploaded'))
      }
      return { uploaded: data.files ?? [], skipped: data.skipped ?? [] }
    },
    [activeConvId, token, workspaceId],
  )

  // ── 附件预上传 ──
  // 选中即上传：卡片立刻显示真实上传状态，发送时只等待未完成的请求；
  // 删除附件会 abort 对应请求，回调里也会忽略已被移除的附件。
  const prefetchAbortRef = useRef<Map<string, AbortController>>(new Map())
  const prefetchPromiseRef = useRef<Map<string, Promise<PendingUpload>>>(new Map())

  const startPrefetch = useCallback((att: PendingAttachment): Promise<PendingUpload> => {
    if (att.kind === 'ref') {
      return Promise.resolve({
        status: 'done',
        path: att.path,
        name: att.name,
        mimeType: att.mimeType,
        sizeBytes: att.sizeBytes,
      })
    }
    const running = prefetchPromiseRef.current.get(att.id)
    if (running) return running

    const controller = new AbortController()
    prefetchAbortRef.current.set(att.id, controller)
    setPendingAttachments((prev) =>
      prev.map((a) => (a.id === att.id ? { ...a, upload: { status: 'uploading' } } : a)),
    )

    const promise = (async (): Promise<PendingUpload> => {
      try {
        const { uploaded, skipped } = await uploadFiles([att.file], controller.signal)
        if (skipped.length > 0) {
          const msg = skipCodeToMessage(skipped[0].code, skipped[0].name)
          toast(msg, 'error')
          return { status: 'error', error: msg }
        }
        const file = uploaded[0]
        if (!file) return { status: 'error', error: '上传失败' }
        return {
          status: 'done',
          path: file.path,
          name: file.original_name,
          mimeType: file.mime_type,
          sizeBytes: file.size_bytes,
        }
      } catch (err) {
        if (controller.signal.aborted) return { status: 'error', error: '已取消' }
        const msg = err instanceof Error ? err.message : '上传失败，请重试。'
        toast(msg, 'error')
        return { status: 'error', error: msg }
      }
    })().then((result) => {
      prefetchAbortRef.current.delete(att.id)
      setPendingAttachments((prev) =>
        prev.some((a) => a.id === att.id)
          ? prev.map((a) => (a.id === att.id ? { ...a, upload: result } : a))
          : prev,
      )
      return result
    })
    prefetchPromiseRef.current.set(att.id, promise)
    return promise
  }, [toast, uploadFiles])

  const addUploadTasks = useCallback((files: File[]) => {
    const now = Date.now()
    const newTasks: UploadTask[] = files.map((f, i) => {
      const rel = (f as any).relativePath || (f as any).webkitRelativePath || f.name
      return {
        id: `${now}-${i}-${Math.random().toString(36).slice(2, 8)}`,
        name: f.name,
        relativePath: rel,
        size: f.size,
        status: 'pending',
      }
    })
    setUploadTasks((prev) => [...prev, ...newTasks])
    return newTasks.map((t) => t.id)
  }, [])

  const updateUploadTaskStatus = useCallback(
    (ids: string[], status: UploadTask['status'], error?: string) => {
      setUploadTasks((prev) =>
        prev.map((t) => (ids.includes(t.id) ? { ...t, status, error: error ?? t.error } : t)),
      )
    },
    [],
  )

  const handleUploadServerFiles = useCallback(
    async (files: File[]) => {
      if (files.length === 0) return
      // 新一批开始：取消上一批的清理计时器
      if (uploadQueueClearTimerRef.current) {
        window.clearTimeout(uploadQueueClearTimerRef.current)
        uploadQueueClearTimerRef.current = null
      }
      // 一次性加入全部 pending，让进度条从 0 开始显示完整批次
      const ids = addUploadTasks(files)
      // 串行逐个上传：进度条按完成文件数推进，任意时刻只有一个「上传中」
      for (let i = 0; i < files.length; i++) {
        const id = ids[i]
        updateUploadTaskStatus([id], 'uploading')
        try {
          await onUploadServerFiles?.([files[i]])
          updateUploadTaskStatus([id], 'done')
        } catch (err) {
          const msg = err instanceof Error ? err.message : '上传失败'
          updateUploadTaskStatus([id], 'error', msg)
        }
      }
      // 全部结束（含失败）：停留 3 秒后清空整个队列
      uploadQueueClearTimerRef.current = window.setTimeout(() => {
        setUploadTasks([])
        uploadQueueClearTimerRef.current = null
      }, 3000)
    },
    [addUploadTasks, onUploadServerFiles, updateUploadTaskStatus],
  )

  const addFiles = useCallback(
    async (files: File[]): Promise<PendingAttachment[]> => {
      if (files.length === 0) return []

      const next = [...pendingAttachments]
      const existing = new Set(next.map((a) => a.id))
      const addedAttachments: PendingAttachment[] = []
      let imageCount = next.filter((a) => a.kind === 'image').length
      let added = 0

      for (const f of files) {
        if (!f) continue
        const id = fileAttachmentId(f)
        if (existing.has(id)) continue
        if (next.length >= MAX_FILES_PER_MESSAGE) {
          toast(`每条消息最多 ${MAX_FILES_PER_MESSAGE} 个文件，超出部分已忽略。`, 'error')
          break
        }

        // 只有内联视觉通道支持的图片才走 base64；其它图片（svg/bmp/tiff/heic…）
        // 或超限图片降级为普通文件附件，随工作区上传，交给 file-viewer 预览。
        if (isInlineImageAttachment(f)) {
          if (imageCount >= MAX_IMAGES_PER_MESSAGE) {
            toast(`每条消息最多 ${MAX_IMAGES_PER_MESSAGE} 张图片，超出部分已忽略。`, 'error')
            continue
          }
          const r = await fileToImageBlock(f)
          if (!isImageError(r)) {
            const att: PendingAttachment = { kind: 'image', id, file: f, block: r }
            next.push(att)
            addedAttachments.push(att)
            existing.add(id)
            imageCount += 1
            added += 1
            continue
          }
          if (r.kind === 'read-failure') {
            toast(r.message, 'error')
            continue
          }
        }

        const att: PendingAttachment = { kind: 'file', id, file: f }
        next.push(att)
        addedAttachments.push(att)
        existing.add(id)
        added += 1
      }

      if (added > 0) {
        setPendingAttachments(next)
        // 选中即预上传，不等发送；失败/跳过在回调里 toast
        for (const att of addedAttachments) void startPrefetch(att)
      }
      return addedAttachments
    },
    [pendingAttachments, startPrefetch, toast],
  )

  /** 我的文件引用：直接进入待定区，随消息以 file block 发送，无需上传 */
  const addRefAttachments = useCallback((refs: { path: string; name: string; sizeBytes?: number }[]) => {
    if (refs.length === 0) return
    const next = [...pendingAttachments]
    let overflowed = false
    for (const ref of refs) {
      // 同一文件已上传或已引用时不再重复加入（发送会生成两条同 path 的 file block）
      const duplicated = next.some((a) => (a.kind === 'ref' ? a.path === ref.path : a.upload?.path === ref.path))
      if (duplicated) continue
      if (next.length >= MAX_FILES_PER_MESSAGE) {
        overflowed = true
        break
      }
      next.push({
        kind: 'ref',
        id: `ref:${ref.path}`,
        path: ref.path,
        name: ref.name,
        sizeBytes: ref.sizeBytes,
      })
    }
    // toast 放在 state updater 之外：StrictMode 下 updater 会双调用，放里面会重复提示
    if (overflowed) toast(`每条消息最多 ${MAX_FILES_PER_MESSAGE} 个文件，超出部分已忽略。`, 'error')
    if (next.length !== pendingAttachments.length) setPendingAttachments(next)
  }, [pendingAttachments, toast])

  // 切换工作区：待定区的上传文件 / 引用文件 / 图片，其 path 都相对旧工作区，
  // 在新工作区不存在。整体清空（正文文字保留），并中止进行中的预上传 ——
  // 否则旧工作区的上传会在后台完成后回写附件状态。
  const prevWorkspaceIdRef = useRef(workspaceId)
  useEffect(() => {
    if (prevWorkspaceIdRef.current === workspaceId) return
    prevWorkspaceIdRef.current = workspaceId
    prefetchAbortRef.current.forEach((controller) => controller.abort())
    prefetchAbortRef.current.clear()
    prefetchPromiseRef.current.clear()
    uploadSessionIdRef.current = null
    setPendingAttachments([])
    setUploadTasks([])
  }, [workspaceId])

  const removeAttachment = useCallback((index: number) => {
    setPendingAttachments((prev) => {
      const att = prev[index]
      if (att) {
        prefetchAbortRef.current.get(att.id)?.abort()
        prefetchAbortRef.current.delete(att.id)
        prefetchPromiseRef.current.delete(att.id)
      }
      return prev.filter((_, i) => i !== index)
    })
  }, [])

  const handleDrop = useCallback(
    (event: React.DragEvent<HTMLFormElement>) => {
      event.preventDefault()
      setIsDragging(false)
      dragCounterRef.current = 0
      const files = Array.from(event.dataTransfer?.files ?? [])
      if (files.length === 0) return
      void addFiles(files)
    },
    [addFiles],
  )

  const handleDragEnter = useCallback((event: React.DragEvent<HTMLFormElement>) => {
    if (!Array.from(event.dataTransfer?.types ?? []).includes('Files')) return
    dragCounterRef.current += 1
    setIsDragging(true)
  }, [])

  const handleDragLeave = useCallback((_event: React.DragEvent<HTMLFormElement>) => {
    dragCounterRef.current = Math.max(0, dragCounterRef.current - 1)
    if (dragCounterRef.current === 0) setIsDragging(false)
  }, [])

  const handleFilePicked = useCallback(
    (event: React.ChangeEvent<HTMLInputElement>) => {
      const files = Array.from(event.target.files ?? [])
      event.target.value = ''
      if (files.length === 0) return
      void addFiles(files)
    },
    [addFiles],
  )

  const focusInputAtEnd = useCallback(() => {
    requestAnimationFrame(() => editorRef.current?.focusEnd())
  }, [])

  // 发送首条消息会新建会话（conversationId: null → 新 id），这类变化不应把焦点
  // 抢回输入框：任务已经在执行，光标留在咨询框会让视觉重心错误地停在输入区。
  // 该标记由 handleSubmit 在发送前点亮，下面的自动聚焦 effect 遇到时跳过一次。
  const suppressComposerFocusRef = useRef(false)

  // 首次挂载 + 用户手动切换会话时自动聚焦输入框——用户直接敲字即可，无需先点击
  useEffect(() => {
    if (suppressComposerFocusRef.current) {
      suppressComposerFocusRef.current = false
      return
    }
    focusInputAtEnd()
  }, [focusInputAtEnd, conversationId])

  const handleOptimizePrompt = useCallback(async () => {
    // 正文含内联卡片时不优化：优化结果会整体替换正文，卡片无处安放
    if (collectChips(input).length > 0) return
    const trimmed = input.trim()
    if (!trimmed || isOptimizing) return
    setIsOptimizing(true)
    try {
      const optimized = await controller.optimizePrompt(trimmed)
      setInput(optimized)
      requestAnimationFrame(() => focusInputAtEnd())
    } catch (err) {
      const msg = err instanceof Error ? err.message : '提示词优化失败，请稍后重试。'
      toast(msg, 'error')
    } finally {
      setIsOptimizing(false)
    }
  }, [input, controller, isOptimizing, focusInputAtEnd, toast])

  // ---- 语音输入（流式）：采集/复位/清理统一走 hook，与精简咨询框共用同一份实现 ----
  const { isRecording, isTranscribing, toggle: toggleVoiceInput } = useStreamingVoiceInput({
    token,
    getBaseText: () => input,
    onText: setInput,
    canStart: () => clarifyFlow.isClarifying || isUploading || isStreaming,
    focusAfter: () => focusInputAtEnd(),
  })

  const applySuggestedSkills = useCallback(async (skillIds: string[]) => {
    const requested = [...new Set(skillIds.filter(Boolean))]
    if (requested.length === 0) return true
    const sessionKey = activeConvId ?? DRAFT_SESSION_KEY
    const current = useSessionStore.getState().expertStates[sessionKey] ?? EMPTY_EXPERT_STATE
    const nextIds = [...new Set([...current.selected_skill_ids, ...requested])]
    if (nextIds.length === current.selected_skill_ids.length) return true

    if (!activeConvId) {
      useSessionStore.getState().setSelectedSkillIds(DRAFT_SESSION_KEY, nextIds)
      return true
    }

    const conversationId = activeConvId
    try {
      await queueSessionMutation(conversationId, async () => {
        const version = beginExpertStateSync(conversationId)
        const res = await fetch(apiUrl(`/api/sessions/${encodeURIComponent(conversationId)}/skills`), {
          method: 'PUT',
          headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
          body: JSON.stringify({ selected_skill_ids: nextIds }),
        })
        if (!res.ok) throw new Error(`HTTP ${res.status}`)
        const data = await res.json() as { selected_skill_ids: string[] }
        commitSelectedSkillIdsSync(conversationId, version, data.selected_skill_ids)
      })
      return true
    } catch {
      toast('技能选择失败，请重试', 'error')
      return false
    }
  }, [activeConvId, token, toast])

  // 推荐状态的会话键：landing 草稿态也走会话级槽位（DRAFT_SESSION_KEY），
  // 与 session store 的 expertStates 同一约定。
  const expertStateKey = conversationId || DRAFT_SESSION_KEY
  const expertRecommend = useChatStore(
    (s) => s.convStates[expertStateKey]?.expertRecommend ?? null,
  )
  const expertHint = useChatStore((s) => s.convStates[expertStateKey]?.expertHint ?? null)
  const dismissExpertRecommend = useChatStore((s) => s.dismissExpertRecommend)
  // 两段式的第二段计时：卡片 30s 未操作 → 降级写入 expertHint（弱推荐条）。
  useExpertRecommendDwell(expertStateKey)

  // 专家推荐点选（卡片 / 弱推荐条 / 输入期推荐共用同一出口）：照 handlePickSuggestion
  // 的专家分支完整链路（可用性检查 → 旧技能清理 → 会话专家写入），成功才收起推荐；
  // 失败保留候选可重试。
  //
  // 点选即接管（对齐 WorkBuddy「切专家 = 重来」语义的同会话版）：
  // - 本轮仍在流式执行 → 切专家 → chat.abort(reason='expert_pick') 中止 →
  //   等收尾落库完成（isStreaming 清除）后以专家身份自动重放本轮用户输入。
  //   abort 是编排中唯一不可逆操作，放在 selectExpert 成功之后——
  //   前置步骤失败时本轮不受影响。重放只带文本（附件不重放：强触发任务
  //   几乎全为纯文本，附件重放链路收益存疑，先不做）。
  // - 本轮已结束 → 只切专家，不动历史回答。
  const handlePickExpertRecommend = useCallback(
    async (expertPackage: string): Promise<boolean> => {
      if (!isExpertAvailable(expertPackage)) {
        toast(EXPERT_UNAVAILABLE_TEXT.EXPERT_UNAVAILABLE, 'error')
        return false
      }
      // 运行态用 getState 实时读：渲染闭包里的 isStreaming 可能已过期，
      // 拿旧值会走错分支（该中止的不中止 / 不该中止的白中止）。
      const wasStreaming = Boolean(
        useChatStore.getState().convStates[conversationId]?.isStreaming,
      )
      const cleaned = await pruneSkillsForExpert(expertPackage, skills, skillsLoaded)
      if (!cleaned) return false
      const switched = await selectExpert(expertPackage)
      if (!switched) return false
      if (!wasStreaming) return true

      controller.abort('expert_pick')
      // 中止收尾由后端 ErrorEvent(aborted) 路径完成（补写落库 + 发 done）；
      // 等 isStreaming 清除后再重放，否则 sendMessage 会把原任务当成排队消息。
      const idle = await (async () => {
        for (let i = 0; i < 75; i += 1) {
          if (!useChatStore.getState().convStates[conversationId]?.isStreaming) return true
          await new Promise((resolve) => setTimeout(resolve, 200))
        }
        return false
      })()
      if (!idle) {
        toast('已切换专家；上一轮仍在收尾，请稍后手动重发任务', 'info')
        return true
      }
      const convMessages = useChatStore.getState().convStates[conversationId]?.messages ?? []
      const lastUser = [...convMessages].reverse().find((m) => m.role === 'user')
      const replayText = lastUser ? contentToText(lastUser.content).trim() : ''
      if (!replayText) {
        toast('已切换专家；原任务为空，请重新描述', 'info')
        return true
      }
      toast(`已切换到「${expertPackage}」专家，正在重放本轮任务`, 'success')
      await controller.sendMessage(replayText)
      return true
    },
    [
      isExpertAvailable,
      conversationId,
      contentToText,
      controller,
      pruneSkillsForExpert,
      selectExpert,
      skills,
      skillsLoaded,
      toast,
    ],
  )

  // 推荐候选归一成同一个展示模型（ExpertHintCandidate）：
  // - 卡片（WS expert.recommend）：expertRecommend 非空即显示卡片，30s 后降级为弱条；
  // - 弱条：store 的 expertHint 单一槽位＝最后一次推荐更新（卡片降级 / 输入期
  //   /api/experts/suggest 非空结果覆盖写入）。弱条不自动消失，只有 × / 点选才清。
  // 卡片在场时弱条让位（同一时刻只有一个推荐面）。
  // **会话已选专家时推荐一律不显示**（mergeHintCandidates 返回空），且槽位会被下面的
  // effect 清掉：推荐的目的就是让用户选一个专家，选完就不必再显示。
  const selectedExpertId = useSessionStore(
    (s) => (s.expertStates[expertStateKey] ?? EMPTY_EXPERT_STATE).expert_id,
  )
  const hasSelectedExpert = Boolean(selectedExpertId)
  useExpertSuggest({
    input,
    // 已选专家就不再发起输入期推荐（推荐目的已达成，结果也无处展示）
    enabled: !clarifyFlow.isClarifying && !hasSelectedExpert,
    token,
    hintKey: expertStateKey,
  })
  const recommendCandidates = useMemo(
    () =>
      withHintAvatars(normalizeRecommendations(expertRecommend?.candidates ?? []), expertAvatarUrls),
    [expertRecommend?.candidates, expertAvatarUrls],
  )
  const cardCandidates = useMemo(
    () => mergeHintCandidates(selectedExpertId, recommendCandidates),
    [selectedExpertId, recommendCandidates],
  )
  const hintCandidates = useMemo(
    () =>
      mergeHintCandidates(
        selectedExpertId,
        withHintAvatars(expertHint ?? [], expertAvatarUrls),
      ),
    [selectedExpertId, expertHint, expertAvatarUrls],
  )
  // 关闭推荐（卡片或弱条的 ×、点选成功）：卡片与弱条一起清，唯一清除出口。
  const dismissExpertHint = useCallback(() => {
    dismissExpertRecommend(expertStateKey)
  }, [dismissExpertRecommend, expertStateKey])
  // 用户通过任何入口选中专家后，把残留/后到的推荐（卡片或弱条，含 WS 推荐）直接清掉：
  // 既避免取消选择后旧推荐复现，也避免卡片 30s 后降级成弱条再冒出来。
  useEffect(() => {
    if (!hasSelectedExpert) return
    if (expertRecommend === null && expertHint === null) return
    dismissExpertRecommend(expertStateKey)
  }, [hasSelectedExpert, expertRecommend, expertHint, dismissExpertRecommend, expertStateKey])

  const handlePickSuggestion = useCallback(
    async (prompt: string, expertId?: string, skillIds?: string[]) => {
      // 推荐项可带可选 expertId，但该字段由域子包自维护：可能不传，也可能指向
      // 未部署 / 已移除 / 拼错的专家。兼容策略——
      //   1) 未传 expertId：不选中，标准模式；
      //   2) 传了但不在可用专家目录：静默不选中，标准模式，不报错打断用户；
      //   3) 传了且可用：选中该专家。未选专家时作用域为 `none`、`tool_owners`
      //      为空，专家包技能全部不可见（skill_search 检索不到），模型只能用
      //      通用工具硬做，技能等于白给，故可用时必须同时选中。
      // 可用目录取自 GET /api/experts（只含当前已加载专家），由 useExpertsCatalog
      // 模块级缓存；列表未加载完时判为不可用，安全降级到标准模式。
      //
      // 必须先 await 再填正文：空态也可能出现在「已建但无消息」的会话里，
      // 此时 selectExpert 走异步服务端写入。若先填正文，用户立刻点发送会读到
      // 尚未更新的专家态，消息按无专家发出（技能不可见）。await 期间输入框
      // 仍为空，用户无从发送，竞态窗口被消除。
      if (expertId && isExpertAvailable(expertId)) {
        const cleaned = await pruneSkillsForExpert(expertId, skills, skillsLoaded)
        if (cleaned) await selectExpert(expertId)
      }
      if (skillIds && skillIds.length > 0) {
        const applied = await applySuggestedSkills(skillIds)
        if (!applied) return
      }
      setInput(prompt)
      focusInputAtEnd()
    },
    [applySuggestedSkills, focusInputAtEnd, selectExpert, pruneSkillsForExpert, isExpertAvailable, skills, skillsLoaded],
  )

  // 跨页预填：文本进输入框，附件进待发区。
  // 业务域交接来的文件是**未落盘的 File**，由核心在这里上传——落点必须是
  // 「会话绑定的工作区」，否则后端按会话工作区解析后会指向不存在的目录。
  // 用 nonce 去重：ChatSection 以会话 id 为 key，切换会话会重挂载本组件，
  // 若按引用相等判断会重复注入同一批附件。
  const appliedPrefillNonceRef = useRef<number | null>(null)
  const prefillMountedRef = useRef(true)
  useEffect(() => {
    prefillMountedRef.current = true
    return () => { prefillMountedRef.current = false }
  }, [])
  // submit 定义在下方，用 ref 转发避免在这里提前引用（TDZ）；ref 在 render 期赋值，
  // effect 执行时已就绪。
  const submitAutoRef = useRef<(
    text: string,
    attachments: PendingAttachment[],
    onSettled?: (sent: boolean) => void,
  ) => void>(() => {})
  useEffect(() => {
    if (!prefillInput) return
    // 交接预填绑定目标会话/工作区。用户中途切走时保留载荷，回到目标会话再消费，
    // 绝不能把自动发送任务投到无关历史会话。
    if (prefillInput.conversationId && prefillInput.conversationId !== conversationId) return
    if (prefillInput.workspaceId && prefillInput.workspaceId !== workspaceId) return
    // 自动发送等 WS 就绪后再消费，避免 sendMessage 在未就绪分支只落一条本地错误消息。
    if (prefillInput.autoSend && controller.wsState !== 'ready') return
    if (appliedPrefillNonceRef.current === prefillInput.nonce) return
    appliedPrefillNonceRef.current = prefillInput.nonce

    const skillMarkers = (prefillInput.skillIds ?? [])
      .filter((id) => typeof id === 'string' && id.length > 0)
      .map((id) => encodeChip({ kind: 'skill', value: id }))
      .join('')
    const textWithSkills = skillMarkers
      ? `${skillMarkers}${prefillInput.text ? ' ' : ''}${prefillInput.text}`
      : prefillInput.text

    setInput(textWithSkills)

    // 所有文件（手选、拖拽、粘贴、业务域交接）都走 addFiles：数量上限、批内去重、
    // 图片分类与预上传只有一条实现。autoSend 使用同一份返回结果，UI 与发送载荷不会分叉。
    void addFiles(prefillInput.files ?? []).then((handed) => {
      if (
        !prefillMountedRef.current ||
        useUiStore.getState().pendingComposerPrefill?.nonce !== prefillInput.nonce
      ) return
      focusInputAtEnd()
      if (!prefillInput.autoSend) {
        onPrefillConsumed?.(prefillInput.nonce)
        return
      }

      // 任务文本可能明确写着“整理上传文件”。若有文件未通过去重、数量或读取校验，
      // 不能只带剩余附件（甚至零附件）自动发送；保留 prefill，让用户看到缺失并处理。
      const currentPending = pendingAttachmentsRef.current
      const existingIds = new Set(currentPending.map((att) => att.id))
      const handedIds = new Set(handed.map((att) => att.id))
      const missingIds = missingAttachmentIds(prefillInput.files ?? [], existingIds, handedIds)
      if (missingIds.length > 0) {
        toast(
          `有 ${missingIds.length} 个附件未能加入本轮消息，已停止自动发送；请检查附件后手动重试。`,
          'error',
        )
        return
      }
      // 已有待发区中的同名文件也要随本次发送，不能只传本轮 addFiles 新增项；
      // 用户后来添加的其它文件仍保留，不被自动任务顺带发出。
      const requestedIds = new Set((prefillInput.files ?? []).map(fileAttachmentId))
      const attachmentsToSend = [
        ...currentPending.filter((att) => requestedIds.has(att.id)),
        ...handed.filter((att) => !existingIds.has(att.id)),
      ]
      // 只有消息真正派发或入队后才消费 prefill；失败时保留原文与 File 供重试。
      submitAutoRef.current(textWithSkills, attachmentsToSend, (sent) => {
        if (sent) onPrefillConsumed?.(prefillInput.nonce)
      })
    })
  }, [prefillInput, conversationId, workspaceId, controller.wsState, addFiles, focusInputAtEnd, onPrefillConsumed])

  const scrollerRef = useRef<HTMLDivElement>(null)

  const items = useMemo<Message[]>(() => {
    const base: Message[] =
      layout === 'default' && messages.length === 0 && !isLoadingHistory
        ? [
            {
              id: '__welcome__',
              role: 'assistant',
              content: WELCOME_CHOICE_CARD,
              timestamp: Date.now(),
            },
          ]
        : messages

    if (!isStreaming && !answerText) return base
    const streaming: Message = {
      id: STREAMING_MESSAGE_ID,
      role: 'assistant',
      content: answerText,
      timestamp: Date.now(),
      toolCalls: liveToolCalls.length > 0 ? liveToolCalls : undefined,
      timeline: liveTimeline.length > 0 ? liveTimeline : undefined,
    }
    return [...base, streaming]
  }, [answerText, isLoadingHistory, isStreaming, layout, liveToolCalls, liveTimeline, messages])

  const waitingUserMessages = useMemo(() => {
    return (queuedUserMessages ?? []).filter((m) => (m.text || '').trim().length > 0)
  }, [queuedUserMessages])

  const latestAssistantMessageId = useMemo(() => {
    for (let i = messages.length - 1; i >= 0; i -= 1) {
      const msg = messages[i]
      if (msg?.role === 'assistant') return msg.id
    }
    return null
  }, [messages])

  const virtualizer = useVirtualizer({
    count: items.length,
    getScrollElement: () => scrollerRef.current,
    estimateSize: () => 96,
    overscan: 6,
    getItemKey: (index) => messagePresentationKey(items, index),
  })

  // 底部对齐的虚拟器精修：程序性滚动后虚拟器先用 estimateSize 绘制、再经
  // measureElement 重测，需要对齐两帧后重新 scrollToIndex 校正。滚动状态机
  // （useChatScrollController）在对齐底部后回调此处。
  const refineScrollToEnd = useCallback(() => {
    if (items.length > 0) {
      virtualizer.scrollToIndex(items.length - 1, { align: 'end' })
    }
  }, [items.length, virtualizer])

  // 滚动状态机（三态）：bottom 跟随底部 / pinned 问题钉顶 / reading 用户滚离阅读。
  // 发问即钉顶、生成期间不自动滚底（用户先看前面的内容）；按钮只做「回到底部」。
  const scrollActivityKey = `${items.length}|${answerText.length}|${liveToolCalls.length}|${liveSubagentItems.length}|${liveTimeline.length}`
  const scroll = useChatScrollController({
    scrollerRef,
    isStreaming,
    activityKey: scrollActivityKey,
    refineScrollToEnd,
    resetKey: conversationId,
  })
  const { pinNewQuestion } = scroll

  /* ── 轮次快速定位 ────────────────────────────────────────────────
   * 贴中间栏右缘显示，且只在「轮次多于 2 条」且「内容列右侧真的留出了
   * 空隙」时出现。空隙必须实测：内容列是 mx-auto + maxWidth，两侧还有
   * px-8 内边距，用 chatWidth 直接算偏移会在窄栏里把刻度算到正文右缘上
   * （刻度压字）。这里量内容列右缘到中间栏右缘的真实距离。
   * 当前轮次取视口顶部第一条已读到的用户提问（含 overscan 内的行）。 */
  const areaRef = useRef<HTMLDivElement>(null)
  const contentRef = useRef<HTMLDivElement>(null)
  /** 内容列右缘 → 中间栏右缘的空隙（px） */
  const [turnNavGap, setTurnNavGap] = useState(0)
  /** 中间栏可用宽度（px）：小于默认内容区宽度时不显示轮次导航 */
  const [areaWidth, setAreaWidth] = useState(0)
  useEffect(() => {
    const area = areaRef.current
    const content = contentRef.current
    if (!area || !content || typeof ResizeObserver === 'undefined') return
    const measure = () => {
      const areaRect = area.getBoundingClientRect()
      const gap = areaRect.right - content.getBoundingClientRect().right
      setTurnNavGap(Number.isFinite(gap) ? Math.max(0, Math.round(gap)) : 0)
      setAreaWidth(Number.isFinite(areaRect.width) ? Math.round(areaRect.width) : 0)
    }
    measure()
    const observer = new ResizeObserver(measure)
    observer.observe(area)
    observer.observe(content)
    return () => observer.disconnect()
  }, [layout])

  const turnNavItems = useMemo<TurnNavItem[]>(() => {
    const list: TurnNavItem[] = []
    messages.forEach((message, index) => {
      if (message.role !== 'user') return
      // items 仅在历史为空时插入欢迎卡、末尾追加流式占位，
      // 用户消息下标与 messages 一致，可直接用于跳转。
      list.push({
        key: message.id,
        index,
        label: extractQuestionPlainText(message.content) || '附件消息',
      })
    })
    return list
  }, [messages])

  const [activeTurnIndex, setActiveTurnIndex] = useState<number | null>(null)
  const itemsRef = useRef(items)
  itemsRef.current = items

  useEffect(() => {
    const scroller = scrollerRef.current
    if (!scroller) return
    let raf = 0
    const measure = () => {
      raf = 0
      const list = itemsRef.current
      const scrollerTop = scroller.getBoundingClientRect().top
      let active: number | null = null
      let firstRendered = Number.POSITIVE_INFINITY
      for (const node of scroller.querySelectorAll<HTMLElement>('[data-index]')) {
        const index = Number(node.dataset.index)
        if (!Number.isFinite(index)) continue
        if (index < firstRendered) firstRendered = index
        if (list[index]?.role !== 'user') continue
        const top = node.getBoundingClientRect().top - scrollerTop
        if (top <= ACTIVE_TURN_TOP_PX) active = index
        else break
      }
      // 视口顶部附近的行都被虚拟器卸载（快速滚动/长回答）：退回最近一条已渲染行之前的提问。
      if (active === null && Number.isFinite(firstRendered)) {
        for (let i = Math.min(firstRendered, list.length - 1); i >= 0; i -= 1) {
          if (list[i]?.role === 'user') {
            active = i
            break
          }
        }
      }
      setActiveTurnIndex((prev) => (prev === active ? prev : active))
    }
    const schedule = () => {
      if (raf) return
      raf = requestAnimationFrame(measure)
    }
    schedule()
    scroller.addEventListener('scroll', schedule, { passive: true })
    window.addEventListener('resize', schedule)
    return () => {
      scroller.removeEventListener('scroll', schedule)
      window.removeEventListener('resize', schedule)
      if (raf) cancelAnimationFrame(raf)
    }
  }, [conversationId, items.length, layout, scrollerRef])

  /** 跳到指定轮次：先脱离跟随/钉顶，再按真实行位置对齐（虚拟器估算高度不准，需收敛重试）。 */
  const jumpToTurn = useCallback(
    (index: number) => {
      scroll.detachFollow()
      let attempts = 0
      const align = () => {
        const scroller = scrollerRef.current
        if (!scroller) return
        const row = scroller.querySelector<HTMLElement>(`[data-index="${index}"]`)
        if (row) {
          const delta = row.getBoundingClientRect().top - scroller.getBoundingClientRect().top - 16
          if (Math.abs(delta) > 1) scroller.scrollTop = Math.max(0, scroller.scrollTop + delta)
          attempts += 1
          // 重测上方行高会让位置漂移，多对齐两帧收敛
          if (attempts < 3) requestAnimationFrame(align)
          return
        }
        virtualizer.scrollToIndex(index, { align: 'start' })
        attempts += 1
        if (attempts < 6) requestAnimationFrame(() => requestAnimationFrame(align))
      }
      align()
    },
    [scroll, scrollerRef, virtualizer],
  )

  // 置顶的唯一触发点：消费 store 里的 pinRequest（发问指令）。发送动作在
  // appendMessage 时显式记录「这条 user 消息是我刚发的」，与发问入口无关
  // （textarea 提交、继续问引导、文件上传、确认继续、队列执行都走同一动作）。
  // 消费时机必须等历史加载落定：landing 首次发问时 appendMessage 必然落在
  // history fetch（isLoadingHistory）窗口内。
  const pinRequest = useChatStore((s) =>
    conversationId ? s.convStates[conversationId]?.pinRequest ?? null : null,
  )
  useEffect(() => {
    if (!pinRequest || !conversationId) return
    if (isLoadingHistory) return
    const idx = messages.findIndex((m) => m.id === pinRequest.messageId)
    if (idx === -1) return // 消息尚未出现在列表（极端时序），等下一轮渲染再消费
    pinNewQuestion(idx)
    useChatStore.getState().clearPinRequest(conversationId)
  }, [pinRequest, isLoadingHistory, messages, pinNewQuestion, conversationId])

  const submit = useCallback(async (
    textOverride?: string,
    attachmentsOverride?: PendingAttachment[],
    onSettled?: (sent: boolean) => void,
    fromPrefill = false,
  ) => {
    // 显式覆盖用于跨页自动发送：绕过 setState 的异步窗口，直接使用 prefill 带来的附件。
    const pending = attachmentsOverride ?? pendingAttachments
    const inputSnapshot = textOverride ?? input
    // 正文以标记串承载卡片；判空只看卡片以外的文字（只有卡片不算有效提问），
    // 发送仍用原始正文（含标记）
    const trimmed = (textOverride ?? input).trim()
    const hasText = hasPlainText(trimmed)
    const imageAttachments = pending.filter((a): a is Extract<PendingAttachment, { kind: 'image' }> => a.kind === 'image')
    const hasImages = imageAttachments.length > 0
    const hasFiles = pending.length > 0
    if (!hasText && !hasImages && !hasFiles) {
      onSettled?.(false)
      return
    }
    if (isUploading || clarifyFlow.isClarifying) {
      onSettled?.(false)
      return
    }
    const expertState = useSessionStore.getState().expertStates[conversationId || DRAFT_SESSION_KEY]
    if (expertState?.unavailable_reason) {
      toast('该专家当前不可用，消息未发送', 'error')
      onSettled?.(false)
      return
    }

    const now = Date.now()
    if (submitInFlightRef.current || now < submitCooldownUntilRef.current) {
      onSettled?.(false)
      return
    }
    submitInFlightRef.current = true
    submitCooldownUntilRef.current = now + 350

    let finalText = trimmed
    let outgoingAttachments: AttachmentBlock[] | undefined
    try {
      if (hasFiles) {
        setIsUploading(true)
        try {
          // 附件在选中时就开始预上传；这里只等待尚未完成的请求，
          // 不再重复上传，也保证失败项不会混进消息。
          const settled = await Promise.all(
            pending.map(async (att) => {
              if (att.kind === 'ref') return att
              if (att.upload?.status === 'done') return att
              const promise = prefetchPromiseRef.current.get(att.id) ?? startPrefetch(att)
              return { ...att, upload: await promise } as PendingAttachment
            }),
          )
          // 上传失败即中止发送：附件没传上去却把消息发出去，用户以为文件带上了、
          // 模型却看不到，产出一份基于残缺上下文的回答。这类"静默降级"比直接
          // 报错更危险。附件保留在待发区，用户可在重试上传后再次发送。
          const failed = settled.filter((a) => a.kind !== 'ref' && a.upload?.status !== 'done')
          if (failed.length > 0) {
            toast(
              failed.length === 1
                ? '附件上传失败，未发送。请检查网络后重试。'
                : `有 ${failed.length} 个附件上传失败，未发送。请检查网络后重试。`,
              'error',
            )
            onSettled?.(false)
            // 丢弃失败项的缓存 promise：否则再次发送时 startPrefetch 会命中它
            // （startPrefetch 会直接返回在跑的 promise），永远拿不到新的上传尝试。
            for (const att of failed) {
              prefetchPromiseRef.current.delete(att.id)
              prefetchAbortRef.current.delete(att.id)
            }
            return
          }
          const blocks = buildOutgoingAttachments(settled)
          if (blocks.length === 0) {
            onSettled?.(false)
            return
          }
          outgoingAttachments = blocks
        } finally {
          setIsUploading(false)
        }
      }

      // 上传是异步窗口：等待期间用户可能切会话/工作区。旧实例的上传结果绝不能
      // 发到新活跃会话，否则附件 path 与消息会话会分家。
      if (
        useSessionStore.getState().activeConvId !== (conversationId || null) ||
        useUiStore.getState().activeWorkspaceId !== workspaceId
      ) {
        toast('会话或工作区已切换，消息未发送', 'info')
        onSettled?.(false)
        return
      }

      // 技能/专家/引用文件都在正文标记串里，随 content 一并发送，不再单发字段
      // 落地页首条消息会创建会话，随之而来的 conversationId 变化会触发上面的
      // 自动聚焦 effect；先点亮抑制标记，保证发送后光标不会被抢回咨询框。
      if (!conversationId) suppressComposerFocusRef.current = true
      const clearSentInputs = () => {
        if (!fromPrefill) {
          // 手动发送保持原有行为：输入框与待定附件整体清空。
          setInput('')
          setPendingAttachments([])
          return
        }
        // 自动预填可能经历上传/建会话等待：只清掉本次预填文本与附件 id，
        // 保留用户在等待期间新增的草稿或附件。
        setInput((current) => (
          shouldClearPrefillInput({
            fromPrefill,
            currentInput: current,
            submittedInput: inputSnapshot,
          }) ? '' : current
        ))
        const sentAttachmentIds = new Set(pending.map((att) => att.id))
        setPendingAttachments((current) => {
          const remaining = current.filter((att) => !sentAttachmentIds.has(att.id))
          return remaining.length === current.length ? current : remaining
        })
      }
      const sendPromise = controller.sendMessage(finalText, outgoingAttachments)
      // 手动发送保持原有“调用后即清空”的行为；自动预填必须等确认派发/入队
      // 后再清空，失败时才能保留原文和附件供重试。
      if (!fromPrefill) clearSentInputs()
      let sent = false
      try {
        sent = await sendPromise
      } catch (error) {
        onSettled?.(false)
        throw error
      }
      if (!sent) {
        onSettled?.(false)
        return
      }
      if (fromPrefill) clearSentInputs()
      onSettled?.(true)
      // 上传失败后用户可能改过任务文本再手动发送；只要当前组件应用的是同一
      // nonce，就消费这份预填。nonce 已足以避免误清另一份新任务。
      const pendingNonce = useUiStore.getState().pendingComposerPrefill?.nonce
      if (
        onSettled === undefined &&
        pendingNonce !== undefined &&
        appliedPrefillNonceRef.current === pendingNonce
      ) {
        onPrefillConsumed?.(pendingNonce)
      }
      // 附件已随本轮发送（或已清空）：上传侧临时 session 不再复用
      uploadSessionIdRef.current = null
      prefetchAbortRef.current.clear()
      prefetchPromiseRef.current.clear()
      // 滚动权归滚动状态机：发问置顶由 store 里的 pinRequest 指令触发
      // （appendMessage 记录 → 上方消费 effect → scroll.pinNewQuestion），
      // 与发问入口无关，此处不做滚动处理。

      const latestAssistantMsg = messages.filter((m) => m.role === 'assistant').pop()
      if (latestAssistantMsg) {
        markMsgClarified(conversationId, latestAssistantMsg.id)
      }
      clarifyFlow.resetSelections()
    } finally {
      window.setTimeout(() => {
        submitInFlightRef.current = false
      }, 350)
    }
  }, [
    input,
    isUploading,
    clarifyFlow,
    controller,
    pendingAttachments,
    startPrefetch,
    messages,
    markMsgClarified,
    conversationId,
    workspaceId,
    toast,
    onPrefillConsumed,
  ])

  submitAutoRef.current = (text, attachments, onSettled) => {
    void submit(text, attachments, onSettled, true)
  }

  const totalSize = virtualizer.getTotalSize()
  const virtualItems = virtualizer.getVirtualItems()

  const showEmptyState = items.length === 0 && !isLoadingHistory
  const showLanding = layout === 'landing' && items.length === 0 && !isLoadingHistory

  // 胶囊文案：生成期统一显示「AI 正在处理」loading 态，不区分子相位——
  // 工具细节由消息时间线（ExecutionTimeline）呈现。
  const streamingLabel = 'AI 正在处理'

  // doc chip 悬浮预览只在真实会话里可用：草稿态没有 sessionId，
  // 此时返回 null，卡片退化为纯标签，不拿空 id 打后端。
  const loadQuotePreview = useCallback(
    async (quoteId: string) => {
      if (!conversationId) return null
      return getDocumentQuote(token, conversationId, quoteId)
    },
    [token, conversationId],
  )

  const composerPlaceholder = '发消息、发图片、发文件、创建定时任务、/快捷调用、@添加上下文'

  // landing 与 normal 两处输入框共享同一组 props（此前是两份逐属性拷贝，
  // 仅 variant/placeholder/children 有差异，留在 JSX 处）。
  const chatInputBoxProps: Omit<
    ChatInputBoxProps,
    'variant' | 'placeholder' | 'children'
  > = {
    input,
    isUploading,
    isOptimizing,
    isRecording,
    isTranscribing,
    isStreaming,
    isClarifying: clarifyFlow.isClarifying,
    isDragging,
    pendingAttachments,
    editorRef,
    fileInputRef,
    onInputChange: setInput,
    onSubmit: (text?: string) => void submit(text),
    onFilePicked: handleFilePicked,
    onPasteFiles: (files: File[]) => void addFiles(files),
    onDragEnter: handleDragEnter,
    onDragLeave: handleDragLeave,
    onDragOver: (e) => {
      if (Array.from(e.dataTransfer?.types ?? []).includes('Files')) {
        e.preventDefault()
      }
    },
    onDrop: handleDrop,
    onOptimizePrompt: () => void handleOptimizePrompt(),
    onToggleVoice: toggleVoiceInput,
    onAbort: controller.abort,
    onRemoveAttachment: removeAttachment,
    onAddRefs: addRefAttachments,
    loadQuotePreview,
    onPreviewAttachment: (att) => {
      if (att.kind === 'ref') {
        // 新任务页不渲染右侧栏，打开预览不会有任何可见变化 —— 直接说明而不是静默无响应
        if (layout === 'landing') {
          toast('当前页面暂不支持预览，发送后可在右侧栏打开', 'info')
          return
        }
        if (onOpenFilePreview) onOpenFilePreview(att.path)
        else toast('当前页面不支持文件预览', 'info')
        return
      }
      const upload = att.upload
      if (upload?.status === 'done' && upload.path) {
        if (onOpenFilePreview) onOpenFilePreview(upload.path)
        else toast('当前页面不支持文件预览', 'info')
        return
      }
      if (upload?.status === 'error') {
        toast(upload.error || '附件上传失败，无法预览', 'error')
        return
      }
      toast('附件还在上传中，请稍候', 'info')
    },
    conversationMessages: messages,
    workspaceId,
    token,
    maxRefFiles: MAX_FILES_PER_MESSAGE,
  }

  if (showLanding) {
    return (
      <div className="chat-area flex flex-col flex-1 min-w-0 min-h-0 relative">
        <div className="chat-scroller flex-1 min-h-0 overflow-y-auto px-4 py-6 md:py-10 relative">
          <div className="min-h-full flex flex-col items-center justify-center">
            {/* Landing 品牌展示区：大光晕提升到 860px 容器级，跨 logo+title+subtitle 全覆盖，
                 不再局限在 logo 脚下；主+尾双椭圆叠加，title 右侧不硬截；
                 opacity 45% 只给氛围不抢文字；全部用主题变量无 color-mix */}
            <div className="max-w-[860px] mx-auto w-full relative">
              <div className="flex flex-col items-center text-center">
                <div className="relative">
                  <div className="relative flex items-center gap-5">
                    {/* 仅展示 logo 图片，去掉渠道色块容器；尺寸放大到 96px */}
                    <img
                      src={landingLogo}
                      alt="PrismWork"
                      className="w-36 h-36 object-contain relative z-10"
                      draggable={false}
                    />
                    <div className="text-left">
                      <div className="text-6xl md:text-7xl font-display font-bold tracking-tight leading-none text-[var(--c-text)]">
                        Prism<span className="text-[var(--c-accent)]">Work</span>
                      </div>
                      <div className="mt-4 text-[length:var(--fs-lg)] md:text-[length:var(--fs-xl)] font-medium text-[var(--c-text-secondary)]">
                        随时随地，帮您高效干活
                      </div>
                    </div>
                  </div>
                </div>
              </div>

            {/* 输入框模块 */}
            <div className="mt-10">
              <ChatInputBox
                variant="landing"
                {...chatInputBoxProps}
                placeholder={composerPlaceholder}
              >
                <ExpertHintBar
                  candidates={hintCandidates}
                  token={token}
                  onPick={handlePickExpertRecommend}
                  onDismiss={dismissExpertHint}
                />
              </ChatInputBox>

            <div className="mt-2 flex items-center">
              <ServerWorkspaceManager
                workspaceId={workspaceId}
                workspaces={workspaces}
                isLoading={isWorkspacesLoading}
                onSelectWorkspace={onSelectWorkspace}
                onCreateWorkspace={onCreateServerWorkspace}
                onUploadFiles={handleUploadServerFiles}
                onRemoveWorkspace={onRemoveServerWorkspace}
                onRenameWorkspace={onRenameServerWorkspace}
              />
              <div className="flex-1 min-w-0 ml-1 flex items-center justify-end">
                <UploadTicker tasks={uploadTasks} onClick={() => setUploadQueueOpen(true)} />
              </div>
            </div>
          </div>

            {/* 提示任务模块 */}
            <EmptyStateSuggestions onPick={handlePickSuggestion} />
            </div>
          </div>
        </div>
      </div>
    )
  }

  return (
    <div
      ref={areaRef}
      className="chat-area flex flex-col flex-1 min-w-0 min-h-0 relative"
    >
      <div
        ref={scrollerRef}
        onScroll={scroll.handleScroll}
        style={conversationStyle}
        className="chat-scroller flex-1 min-h-0 overflow-y-auto px-4 pt-6 pb-16 md:px-8 md:pt-10 md:pb-24"
      >
        <div ref={contentRef} className="mx-auto w-full" style={{ maxWidth: chatWidth }}>
          {isLoadingHistory && items.length === 0 && (
            <div className="pt-4">
              <MessageSkeleton />
            </div>
          )}

          {showEmptyState && <EmptyStateSuggestions onPick={handlePickSuggestion} />}

          {!showEmptyState && !isLoadingHistory && (
            <div style={{ height: totalSize, position: 'relative', width: '100%' }}>
              {virtualItems.map((vi) => {
                const item = items[vi.index]
                if (!item) return null
                const isStreamingItem = item.id === STREAMING_MESSAGE_ID
                const followups = !isStreamingItem ? item.metadata?.followupQuestions : undefined
                const showSupplementalSections =
                  !isStreamingItem &&
                  item.role === 'assistant' &&
                  item.id === latestAssistantMessageId &&
                  item.id === messages[messages.length - 1]?.id
                // 为 assistant 消息提取前一条 user 消息的提问文本（供导出使用）
                const questionText = (() => {
                  if (item.role !== 'assistant') return null
                  const prev = items[vi.index - 1]
                  if (!prev || prev.role !== 'user') return null
                  return extractQuestionPlainText(prev.content)
                })()
                return (
                  <div
                    key={vi.key}
                    data-index={vi.index}
                    ref={virtualizer.measureElement}
                    style={{
                      position: 'absolute',
                      top: 0,
                      left: 0,
                      width: '100%',
                      transform: `translateY(${vi.start}px)`,
                    }}
                  >
                    <MessageBubble
                      message={item}
                      isStreaming={isStreamingItem}
                      phase={isStreamingItem ? livePhase : undefined}
                      runGate={isStreamingItem ? liveRunGate : undefined}
                      elapsedS={isStreamingItem ? liveElapsedS : undefined}
                      followupQuestions={followups}
                      showSupplementalSections={showSupplementalSections}
                      questionText={questionText}
                      onQuickReply={(t) => void controller.sendMessage(t)}
                      onOpenFilePreview={onOpenFilePreview}
                      onCopy={handleCopy}
                      onFeedback={handleFeedback}
                      onRetry={
                        item.role === 'error' || item.metadata?.deliveryError
                          ? () => controller.retryMessage(item.id)
                          : undefined
                      }
                      workspaceId={workspaceId}
                      token={token}
                      conversationId={conversationId}
                      onOpenSource={onOpenSource}
                    />
                  </div>
                )
              })}
            </div>
          )}

          {/* pinned/reading 期间的自适应留白占位：缺口 = 视口高 − 底部留白 −
              问题顶到内容末尾的距离（见 useChatScroll.measureSpacer）。发送瞬间
              补足一屏（问题钉顶、旧内容推出视口上方），回答流式展开 1:1 消耗缺口，
              超过一屏后归零——滚动范围终结在真实内容末尾，不拖死白。 */}
          {scroll.mode !== 'bottom' && (
            <div aria-hidden style={{ height: scroll.spacerHeight }} />
          )}

        </div>
      </div>

      {/* 输入区容器：平时按内容高度占位（消息区让位），窗口矮到装不下时允许自己缩小
          并在内部滚动——否则它的 min-height:auto（自动最小尺寸）会把自身钉在内容高度，
          撑破 .app-panel 的 overflow-hidden，把发送键裁到视口外且没有任何可达路径。
          这里不只服务门控卡：澄清卡、附件区变高走的是同一条路径。 */}
      <div className="min-h-0 overflow-y-auto px-4 pt-4 pb-6 md:px-8">
        <div className="mx-auto w-full" style={{ maxWidth: chatWidth }}>
          {/* 底部悬浮按钮，只有两态、永不向上定位：
              1. 生成中（问题钉顶）→ spinner「AI 正在处理」，点击滚动到底部；
              2. 未贴底 → 「回到底部」，点击一键回底。 */}
          {scroll.contentOverflow && !scroll.atBottom && (
            <div className="mb-3 flex justify-center">
              <button
                type="button"
                onClick={scroll.scrollToBottom}
                className={`relative z-10 flex items-center gap-1.5 rounded-full border backdrop-blur-sm
                           px-4 py-1.5 text-[length:var(--fs-sm)] font-medium
                           shadow-[var(--shadow-md)]
                           active:scale-95
                           transition-all cursor-pointer
                           ${isStreaming
                             ? 'border-[var(--c-accent)]/40 bg-[var(--c-accent-soft)] text-[var(--c-accent)] hover:bg-[var(--c-accent-soft)] hover:text-[var(--c-accent)]'
                             : 'border-[var(--c-border)]/60 bg-[var(--c-surface)]/80 text-[var(--c-text-secondary)] hover:bg-[var(--c-surface-2)] hover:text-[var(--c-text)] hover:border-[var(--c-border)]'
                           }`}
                title={isStreaming ? streamingLabel : '回到底部'}
                aria-label={isStreaming ? streamingLabel : '回到底部'}
              >
                {isStreaming ? (
                  <Loader2 size={14} strokeWidth={2.5} className="block shrink-0 animate-spin" />
                ) : (
                  <ArrowDown size={14} strokeWidth={2.5} className="block shrink-0" />
                )}
                <span>{isStreaming ? streamingLabel : '回到底部'}</span>
              </button>
            </div>
          )}

          <QueueBar
            controller={controller}
            waitingUserMessages={waitingUserMessages}
            isQueued={isQueued}
            queuePosition={queuePosition}
            isStreaming={isStreaming}
          />

          <ChatInputBox
            variant="normal"
            {...chatInputBoxProps}
            placeholder={composerPlaceholder}
          >
              {!clarifyFlow.isClarifying && cardCandidates.length === 0 && (
                <ExpertHintBar
                  candidates={hintCandidates}
                  token={token}
                  onPick={handlePickExpertRecommend}
                  onDismiss={dismissExpertHint}
                />
              )}

              <ClarifyCard flow={clarifyFlow} />

              {!clarifyFlow.isClarifying && cardCandidates.length > 0 && (
                <ExpertRecommendCard
                  candidates={cardCandidates}
                  token={token}
                  onPick={handlePickExpertRecommend}
                  onDismiss={dismissExpertHint}
                />
              )}

              {confirmationVisible && (
                <div className="ml-5 mr-3 mt-3 mb-1 rounded-[var(--radius-md)] border border-[var(--c-divider)] bg-[var(--c-surface-2)] p-3">
                  <div className="flex items-start gap-2">
                    <span className="mt-px grid h-6 w-6 shrink-0 place-items-center rounded-[var(--radius-control)] bg-[var(--c-warning-soft)] text-[var(--c-warning)]">
                      <ShieldAlert size={13} />
                    </span>
                    <div className="min-w-0">
                      <div className="text-[length:var(--fs-md)] font-semibold leading-tight text-[var(--c-text)]">
                        恢复运行前需要确认
                      </div>
                      {liveTaskRuntime?.task?.pending_confirmation_reason && (
                        <p className="mt-1 text-[length:var(--fs-xs)] leading-snug text-[var(--c-text-secondary)]">
                          {liveTaskRuntime.task.pending_confirmation_reason}
                        </p>
                      )}
                    </div>
                  </div>
                  <div className="mt-2.5 flex items-center justify-end gap-2 border-t border-[var(--c-divider)] pt-2.5">
                    <button
                      type="button"
                      onClick={() => controller.submitConfirmation('deny')}
                      disabled={confirmationDisabled}
                      className="btn btn-md btn-secondary"
                    >
                      取消任务
                    </button>
                    <button
                      type="button"
                      onClick={() => controller.submitConfirmation('approve')}
                      disabled={confirmationDisabled}
                      className="btn btn-md btn-primary"
                    >
                      确认继续
                    </button>
                  </div>
                </div>
              )}
          </ChatInputBox>

          {/* 免责声明：与医疗咨询面板一致，放在输入框下方居中；属于底部固定区
              （shrink-0）内的自然高度，scroller 的 flex-1 会自动让出这部分高度 */}
          <div className="mt-1.5 text-[length:var(--fs-xs)] text-[var(--c-text-secondary)]/80 text-center">
            内容由 AI 生成，请仔细核查
          </div>
        </div>
      </div>

      <UploadQueueModal
        tasks={uploadTasks}
        open={uploadQueueOpen}
        onClose={() => setUploadQueueOpen(false)}
      />

      {/* 轮次快速定位：距中间栏右缘留出滚动条宽度 + 呼吸感，不贴边；
          且内容列右侧留出足够空隙才出现（阈值由 TurnNavigator 统一给出，
          空隙不足时刻度会压到正文，宁可不显示）。
          中间栏本身窄于默认内容区宽度时整体不显示 —— 此时正文已被压缩，
          再挂一列刻度只会把可读区挤得更小。基准取常量 CHAT_WIDTH_DEFAULT
          而非 chatWidth：用户把内容区调窄是自己的偏好，不该据此隐藏导航。 */}
      {turnNavItems.length > 2 &&
        areaWidth >= CHAT_WIDTH_DEFAULT &&
        turnNavGap >= TURN_NAV_MIN_GAP_PX && (
        <TurnNavigator
          turns={turnNavItems}
          activeIndex={activeTurnIndex}
          onJump={jumpToTurn}
        />
      )}
    </div>
  )
}
