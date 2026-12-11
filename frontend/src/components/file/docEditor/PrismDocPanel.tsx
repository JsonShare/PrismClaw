/** PrismDoc 右栏容器（P2-01/05/06/07 + §9 导出）：reducer 驱动的唯一状态机。 */
import { useCallback, useEffect, useMemo, useReducer, useRef, useState } from 'react'
import { FileText, X } from 'lucide-react'
import type { Editor } from '@tiptap/core'
import { Surface } from '../../ui/Surface'
import type { ChipRef } from '../../../lib/chat/inputMarkers'
import type { DocumentEventNotice } from '../../../hooks/chat/useChatSocket'
import {
  DocumentApiError, commitDocument, confirmDocument, createQuote,
  exportDocument, getDocument, listEvents, revertDocument,
} from '../../../lib/chat/prismDocApi'
import { checkEventContinuity, rebasePatches } from '../../../lib/chat/prismDocRebase'
import { documentReducer, exportStatusText, initialDocumentState } from '../../../lib/chat/prismDocState'
import type { DocEvent, JSONNode, NodePatch } from '../../../types/document'
import PrismDocEditor from './PrismDocEditor'
import PrismDocToolbar, { type PrismDocTypography } from './PrismDocToolbar'
import { diffContent } from './diff'
import { buildReviewContent } from './reviewDiff'

const SAVE_DEBOUNCE_MS = 800
const TYPOGRAPHY_KEY = 'prismdoc.typography.v2'
const DEFAULT_TYPOGRAPHY: PrismDocTypography = {
  mode: 'print',
  sans: false,
  indent: true,
  justify: true,
}

function loadTypography(): PrismDocTypography {
  try {
    const raw = localStorage.getItem(TYPOGRAPHY_KEY)
    if (!raw) return DEFAULT_TYPOGRAPHY
    const parsed = JSON.parse(raw) as Partial<PrismDocTypography>
    return {
      mode: parsed.mode === 'reading' ? 'reading' : DEFAULT_TYPOGRAPHY.mode,
      sans: typeof parsed.sans === 'boolean' ? parsed.sans : DEFAULT_TYPOGRAPHY.sans,
      indent: typeof parsed.indent === 'boolean' ? parsed.indent : DEFAULT_TYPOGRAPHY.indent,
      justify: typeof parsed.justify === 'boolean' ? parsed.justify : DEFAULT_TYPOGRAPHY.justify,
    }
  } catch {
    return DEFAULT_TYPOGRAPHY
  }
}

export interface Settlement {
  ok: boolean
  docId: string
  revision: number
  contentHash: string
  reason?: 'conflict' | 'network' | 'review-mode' | 'not-document' | 'stale-handle'
}

export interface PrismDocSettleHandle {
  settleDraft(expectedDocId?: string): Promise<Settlement>
}

export interface PrismDocSettleRegistration {
  docId: string
  handle: PrismDocSettleHandle
}

export interface PrismDocPanelProps {
  token: string | null
  sessionId: string
  docId: string
  notice?: DocumentEventNotice | null
  onInsertDocChip?: (chip: ChipRef) => void
  onClose?: () => void
  /** V2 §5.1：注册结算句柄；父层只持有带 docId 的不可变注册对象。 */
  onSettleReady?: (registration: PrismDocSettleRegistration | null) => void
}

/** 字符数与正文一致的口径：只统计 text 节点，不把结构 / attrs 算进去。 */
function countChars(node: JSONNode | null): number {
  if (!node) return 0
  let n = typeof node.text === 'string' ? node.text.length : 0
  for (const child of node.content ?? []) n += countChars(child)
  return n
}

function downloadBlob(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  a.click()
  URL.revokeObjectURL(url)
}

export default function PrismDocPanel(props: PrismDocPanelProps) {
  const [state, dispatch] = useReducer(documentReducer, initialDocumentState)
  const [editor, setEditor] = useState<Editor | null>(null)
  const [charCount, setCharCount] = useState(0)
  /** 默认页面视图与 Word 导出一致；阅读偏好只存本地、只在阅读模式生效。 */
  const [typography, setTypography] = useState<PrismDocTypography>(loadTypography)
  useEffect(() => {
    try {
      localStorage.setItem(TYPOGRAPHY_KEY, JSON.stringify(typography))
    } catch {
      // 隐私模式下 localStorage 可能不可写；偏好降级为本次会话有效。
    }
  }, [typography])
  const typographyClass = typography.mode === 'reading'
    ? [
      '-pdoc-reading',
      typography.sans ? '-pdoc-sans' : '',
      typography.indent ? '-pdoc-indent' : '',
      typography.justify ? '-pdoc-justify' : '',
    ].filter(Boolean).join(' ')
    : ''
  /** 服务端已确认的内容，是唯一的 diff 基准；只在 commit 成功后推进。 */
  const confirmedRef = useRef<JSONNode | null>(null)
  /** 防抖窗口内的文档末态，覆盖式写入；不保存逐次 patch 历史（§6.3）。 */
  const draftRef = useRef<JSONNode | null>(null)
  /** 末态版本号：异步 GET 回来时据此判断期间是否又有手改，禁止静默覆盖。 */
  const draftEpoch = useRef(0)
  /** 结算互斥：防抖 timer 与发送出口可能同时要求结算，后者必须复用前者结果。 */
  const settleInFlightRef = useRef<Promise<Settlement> | null>(null)
  const headHashRef = useRef('')
  const saveTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const generation = useRef(0)
  const stateRef = useRef(state)
  stateRef.current = state
  const onSettleReadyRef = useRef(props.onSettleReady)
  onSettleReadyRef.current = props.onSettleReady

  // 服务端真相源落地（loaded）→ 基准与末态一起对齐，diff 归零。
  // deps 只依赖 content 引用：savePending / saved / conflict 等状态变更
  // 不得重置末态，否则会把防抖窗口内未提交的输入覆盖掉。
  const confirmedContent = state.view === 'document' ? state.content : null
  useEffect(() => {
    if (!confirmedContent) return
    confirmedRef.current = confirmedContent
    draftRef.current = confirmedContent
    setCharCount(countChars(confirmedContent))
  }, [confirmedContent])

  // Diff Mode 提示条的修改数由派生视图算出，不在 reducer 里新增字段（I5）。
  const reviewCount = useMemo(() => {
    if (state.view !== 'document' || !state.content || !state.reviewContent) return 0
    return diffContent(state.content, state.reviewContent).length
  }, [state])

  /** 当前未提交改动 = 一次 diff(已确认基准, 末态)；三处消费方共用同一真相源。 */
  const localPatches = useCallback((): NodePatch[] => {
    const base = confirmedRef.current
    const draft = draftRef.current
    return base && draft ? diffContent(base, draft) : []
  }, [])

  // ── 打开 / 切换文档：拿世代 token，所有异步回包都带它做守卫 ──
  useEffect(() => {
    generation.current += 1
    if (saveTimer.current) {
      clearTimeout(saveTimer.current)
      saveTimer.current = null
    }
    confirmedRef.current = null
    draftRef.current = null
    draftEpoch.current += 1
    const gen = generation.current
    dispatch({ type: 'open', docId: props.docId })
    let cancelled = false
    void getDocument(props.token, props.sessionId, props.docId)
      .then((snap) => {
        if (cancelled) return
        headHashRef.current = snap.contentHash
        dispatch({
          type: 'loaded', docId: props.docId, revision: snap.revision,
          content: snap.content, title: snap.doc.title,
          batchId: snap.pendingBatchId, token: gen,
        })
      })
      .catch((e: unknown) => {
        if (cancelled) return
        dispatch({ type: 'loadError', docId: props.docId, message: e instanceof Error ? e.message : String(e), token: gen })
      })
    return () => { cancelled = true }
  }, [props.docId, props.sessionId, props.token])

  // ── WS document.* 帧：只接受当前 docId ───────────────────────────────
  // AI committed 帧带本轮 patches：用当前 content 作 parent 派生审阅高亮视图，
  // 不 GET 覆盖 base（§7.2 第 2 步）。Confirm / Reject 走 settle() 清视图，
  // 其它标签页的 document.review 帧同样清视图并拉回 HEAD。
  // 其余路径（用户手改、创建、落后）仍以全量 GET 还原 HEAD：GET 返回同一
  // docId 的最新 revision 与派生 content，语义上不丢数据（P2-08 的增量
  // 补拉只用于冲突重放，不改变这里的还原语义）。
  useEffect(() => {
    const n = props.notice
    if (!n || n.docId !== props.docId || stateRef.current.view !== 'document') return
    const gen = generation.current
    const current = stateRef.current

    if (n.type === 'document.committed' && n.actor === 'ai' && n.patches.length > 0
      && current.content && current.revision !== n.revision) {
      dispatch({
        type: 'reviewDiff',
        docId: props.docId,
        content: buildReviewContent(current.content, n.patches, { revision: n.revision }),
        revision: n.revision,
        batchId: n.batchId,
      })
      return
    }

    if (n.type === 'document.review') {
      dispatch({ type: 'reviewSettled', docId: props.docId, revision: n.revision,
        status: n.status === 'rejected' || n.status === 'reverted' ? 'reverted' : 'confirmed' })
    } else if (n.type === 'event:document.created') {
      dispatch({ type: 'review', status: 'pending' })
    } else if (n.type === 'document.conflict') {
      // 其它标签页的 409：漏帧事件做锚点可达性校验，给出精确告警；
      // 本地未提交 patch 的重放由 flushPatches 的 409 分支负责（§6.3）。
      const r = rebasePatches(localPatches(), n.missedEvents, n.revision, current.revision)
      dispatch({ type: 'conflict', docId: props.docId,
        message: r.missing.length > 0
          ? `事件链缺失 r${r.missing.join('/r')}，请刷新后重试`
          : r.dropped.length > 0
            ? `并发修改导致 ${r.dropped.length} 处本地改动锚点失效，请刷新后重试`
            : '检测到并发修改，请刷新后重试',
        token: gen })
    }

    if (n.revision > current.revision || n.type === 'document.review') {
      // C2：服务端 HEAD 只能覆盖干净基准。本地已有未提交末态时改成显式冲突，
      // 不用一次 GET 静默吞掉用户手改；GET 期间新输入同理（epoch 守卫）。
      if (draftRef.current !== confirmedRef.current) {
        dispatch({ type: 'conflict', docId: props.docId,
          message: '远端文稿已更新，且本地有未保存改动；请刷新后再发送', token: gen })
        return
      }
      const epoch = draftEpoch.current
      void (async () => {
        // P2-08 / C9：revision 跳号说明漏帧，先按 since 增量补拉校验事件链；
        // 链不连续则明确告警，不用一份可能不完整的 HEAD 静默覆盖本地内容。
        if (n.revision > current.revision + 1) {
          try {
            const pulled = await listEvents(props.token, props.sessionId, props.docId, current.revision)
            const c = checkEventContinuity(pulled.events, current.revision, pulled.headRevision)
            if (!c.ok) {
              dispatch({ type: 'conflict', docId: props.docId,
                message: `事件链缺失 r${c.missing.join('/r')}，请刷新后重试`, token: gen })
              return
            }
          } catch { /* 补拉失败继续走 GET，最终内容仍以 HEAD 为准 */ }
        }
        try {
          const snap = await getDocument(props.token, props.sessionId, props.docId)
          if (generation.current !== gen) return
          headHashRef.current = snap.contentHash
          if (draftEpoch.current !== epoch) {
            confirmedRef.current = snap.content
            dispatch({ type: 'conflict', docId: props.docId,
              message: '远端文稿已更新，且本地有未保存改动；请刷新后再发送', token: gen })
            return
          }
          dispatch({ type: 'committed', docId: props.docId, revision: snap.revision, token: gen })
          dispatch({ type: 'loaded', docId: props.docId, revision: snap.revision, content: snap.content, title: snap.doc.title, batchId: snap.pendingBatchId, token: gen })
        } catch { /* 保留当前内容，不静默清空 */ }
      })()
    }
  }, [props.notice, props.docId, props.sessionId, props.token, localPatches,
    state.view, state.view === 'document' ? state.load : null])

  // ── 自动保存 + 409 重放 + 提交途中新输入收敛（P2-06 / P2-08 / V2 §5）──
  // 不变式：返回 ok 时 confirmedRef 必须追上 draftRef，否则 settleDraft 不能
  // 告诉发送出口「已结算」。commit 途中用户继续输入时重算 diff 再提交；
  // 409 只重放一次；409 重放导致 HEAD 变化才回拉 GET，且回拉期间的新输入
  // 显式报冲突，不静默覆盖。总步数有上限，持续输入不会把结算拖成死循环。
  const flushPatches = useCallback(async (
    initial: NodePatch[], baseRevision: number, gen: number, submitted: JSONNode,
  ): Promise<{ ok: boolean; revision: number; contentHash: string }> => {
    let pending = initial
    let base = baseRevision
    let committedDraft = submitted
    let realigned = false
    let rebaseUsed = false
    let revision = baseRevision
    let contentHash = headHashRef.current
    const fail = (): { ok: false; revision: number; contentHash: string } =>
      ({ ok: false, revision, contentHash })

    for (let step = 0; step < 4; step += 1) {
      try {
        // 二次提交（迟到输入 / 409 重放）回到保存中，不能让 UI 提前显示已保存。
        if (step > 0) dispatch({ type: 'savePending', docId: props.docId, token: gen })
        const res = await commitDocument(props.token, props.sessionId, props.docId, {
          baseRevision: base, patches: pending, actor: 'user',
          batchId: stateRef.current.view === 'document' ? stateRef.current.batchId : null,
        })
        revision = res.envelope.revision
        contentHash = res.envelope.contentHash
        headHashRef.current = contentHash
        dispatch({ type: 'saved', docId: props.docId, revision, token: gen })

        if (realigned) {
          const epoch = draftEpoch.current
          const dirtyBeforeGet = draftRef.current !== committedDraft
          const snap = await getDocument(props.token, props.sessionId, props.docId)
          if (generation.current !== gen) return { ok: true, revision, contentHash }
          revision = snap.revision
          contentHash = snap.contentHash
          headHashRef.current = contentHash
          confirmedRef.current = snap.content
          committedDraft = snap.content
          if (dirtyBeforeGet || draftEpoch.current !== epoch) {
            dispatch({ type: 'conflict', docId: props.docId,
              message: '文稿已提交，但远端版本同时更新且本地有新输入；请刷新后重试', token: gen })
            return fail()
          }
          dispatch({
            type: 'loaded', docId: props.docId, revision,
            content: snap.content, title: snap.doc.title,
            batchId: snap.pendingBatchId, token: gen,
          })
          realigned = false
        } else if (generation.current === gen) {
          confirmedRef.current = committedDraft
        }

        const nextDraft = draftRef.current
        if (!nextDraft || !confirmedRef.current) return { ok: true, revision, contentHash }
        const nextPatches = diffContent(confirmedRef.current, nextDraft)
        if (nextPatches.length === 0) return { ok: true, revision, contentHash }
        if (generation.current !== gen) return { ok: true, revision, contentHash }
        pending = nextPatches
        committedDraft = nextDraft
        base = revision
      } catch (e) {
        const retryable = e instanceof DocumentApiError
          && e.code === 'REVISION_CONFLICT' && !rebaseUsed
        if (!retryable) {
          dispatch({
            type: 'conflict', docId: props.docId,
            message: e instanceof DocumentApiError ? e.message : String(e), token: gen,
          })
          return fail()
        }
        const detail = (e as DocumentApiError).detail ?? {}
        let head = typeof detail.headRevision === 'number' ? detail.headRevision : base
        let missed: DocEvent[] = Array.isArray(detail.missedEvents)
          ? (detail.missedEvents as DocEvent[]) : []
        if (missed.length === 0) {
          try {
            const pulled = await listEvents(props.token, props.sessionId, props.docId, base)
            missed = pulled.events
            head = pulled.headRevision
          } catch { /* 补拉失败：仍按错误体的 headRevision 重放，不静默清空 */ }
        }
        const r = rebasePatches(pending, missed, head, base)
        if (r.replayable.length === 0) {
          dispatch({ type: 'conflict', docId: props.docId,
            message: `并发修改导致 ${r.dropped.length} 处锚点失效，请刷新后重试`, token: gen })
          return fail()
        }
        dispatch({ type: 'committed', docId: props.docId, revision: head, token: gen })
        pending = r.replayable
        base = r.newBaseRevision
        realigned = true
        rebaseUsed = true
      }
    }
    dispatch({ type: 'conflict', docId: props.docId,
      message: '文稿持续编辑中，请稍后重试', token: gen })
    return fail()
  }, [props.docId, props.sessionId, props.token])

  // V2 §5：结算主体。409 rebase 与提交途中新输入的收敛都在 flushPatches 内。
  const settleDraftOnce = useCallback(async (expectedDocId?: string): Promise<Settlement> => {
    const before = stateRef.current
    if (before.view !== 'document') {
      return {
        ok: false,
        docId: expectedDocId ?? props.docId,
        revision: 0,
        contentHash: headHashRef.current,
        reason: 'not-document',
      }
    }
    const fail = (reason: NonNullable<Settlement['reason']>): Settlement => ({
      ok: false,
      docId: expectedDocId ?? props.docId,
      revision: before.revision,
      contentHash: headHashRef.current,
      reason,
    })
    if (expectedDocId && expectedDocId !== props.docId) return fail('stale-handle')
    if (before.reviewContent) return fail('review-mode')

    const gen = generation.current
    if (saveTimer.current) {
      clearTimeout(saveTimer.current)
      saveTimer.current = null
    }
    const patches = localPatches()
    const submitted = draftRef.current
    if (patches.length === 0 || !submitted) {
      return {
        ok: true,
        docId: props.docId,
        revision: before.revision,
        contentHash: headHashRef.current,
      }
    }
    dispatch({ type: 'savePending', docId: props.docId, token: gen })
    const result = await flushPatches(patches, before.revision, gen, submitted)
    const after = stateRef.current
    if (!result.ok || generation.current !== gen) {
      const reason = after.view === 'document' && after.save === 'conflict' ? 'conflict' : 'network'
      return fail(reason)
    }
    if (after.view !== 'document') return fail('stale-handle')
    return {
      ok: true,
      docId: props.docId,
      revision: result.revision,
      contentHash: result.contentHash,
    }
  }, [props.docId, flushPatches, localPatches])

  // 防抖 timer 与发送出口可能同时触发结算；后者复用同一结果，避免两次 commit。
  const settleDraft = useCallback(async (expectedDocId?: string): Promise<Settlement> => {
    if (expectedDocId && expectedDocId !== props.docId) {
      return { ok: false, docId: expectedDocId, revision: 0,
        contentHash: headHashRef.current, reason: 'stale-handle' }
    }
    if (settleInFlightRef.current) return settleInFlightRef.current
    const running = settleDraftOnce(expectedDocId).finally(() => {
      settleInFlightRef.current = null
    })
    settleInFlightRef.current = running
    return running
  }, [props.docId, settleDraftOnce])

  const queueDraft = useCallback((content: JSONNode) => {
    const s = stateRef.current
    if (s.view !== 'document' || s.load !== 'ready' || s.reviewContent) return
    // 只保留末态：逐字输入反复覆盖同一个引用，防抖到期只算一次 diff。
    draftEpoch.current += 1
    draftRef.current = content
    setCharCount(countChars(content))
    if (saveTimer.current) clearTimeout(saveTimer.current)
    saveTimer.current = setTimeout(() => { void settleDraft(props.docId) }, SAVE_DEBOUNCE_MS)
  }, [props.docId, settleDraft])

  useEffect(() => () => { if (saveTimer.current) clearTimeout(saveTimer.current) }, [])

  // ── Confirm / Reject（P2-05）──
  const settle = useCallback(async (kind: 'confirm' | 'revert') => {
    const current = stateRef.current
    // 审阅视图只读，不会产生待结算草稿；settleDraft 的 review-mode 拒绝是
    // 发送 / 导出出口的守卫，不能挡住 confirm / revert 自身。
    const settled = current.view === 'document' && current.reviewContent
      ? { ok: true as const, docId: props.docId, revision: current.revision,
          contentHash: headHashRef.current }
      : await settleDraft(props.docId)
    if (!settled.ok) return
    const s = stateRef.current
    if (s.view !== 'document' || !s.batchId) return
    dispatch({ type: 'review', status: 'settling' })
    try {
      const res = kind === 'confirm'
        ? await confirmDocument(props.token, props.sessionId, props.docId, s.batchId)
        : await revertDocument(props.token, props.sessionId, props.docId, s.batchId)
      dispatch({
        type: 'reviewSettled', docId: props.docId,
        revision: res.envelope.revision,
        status: kind === 'confirm' ? 'confirmed' : 'reverted',
      })
      const snap = await getDocument(props.token, props.sessionId, props.docId)
      headHashRef.current = snap.contentHash
      dispatch({ type: 'loaded', docId: props.docId, revision: snap.revision, content: snap.content, title: snap.doc.title, batchId: snap.pendingBatchId, token: generation.current })
    } catch (e) {
      dispatch({ type: 'review', status: 'none' })
      dispatch({ type: 'conflict', docId: props.docId, message: e instanceof Error ? e.message : String(e), token: generation.current })
    }
  }, [props.docId, props.sessionId, props.token, settleDraft])

  // ── 导出（§9）──
  // 先把当前编辑末态提交成服务端 HEAD，再由服务端读取结构化内容导出；
  // 不把可能停在防抖、提交失败或审阅差异视图的浏览器 DOM 当内容源。
  const doExport = useCallback(async () => {
    const current = stateRef.current
    if (current.view !== 'document') return
    const gen = generation.current

    dispatch({ type: 'export', status: 'running' })
    try {
      const settled = await settleDraft(props.docId)
      if (!settled.ok || generation.current !== gen) {
        const message = settled.reason === 'review-mode'
          ? '审阅视图不是交付内容，请先全部接受或全部拒绝后再导出'
          : settled.reason === 'conflict'
            ? '文稿存在版本冲突，请刷新后重试'
            : '文稿尚未保存，导出已取消'
        dispatch({ type: 'export', status: 'error', message })
        return
      }

      const result = await exportDocument(props.token, props.sessionId, props.docId)
      if (generation.current !== gen || stateRef.current.view !== 'document') return
      downloadBlob(result.blob, `${stateRef.current.title}.docx`)
      dispatch({ type: 'export', status: 'done', degraded: result.degraded })
    } catch (e) {
      dispatch({
        type: 'export', status: 'error',
        message: e instanceof Error ? e.message : '导出失败',
      })
    }
  }, [props.docId, props.sessionId, props.token, settleDraft])

  // ── 段落引用（§16 / P2-07）──
  const quoteToChat = useCallback(async () => {
    const s = stateRef.current
    if (s.view !== 'document' || !s.quote?.selection.length) return
    dispatch({ type: 'quotePending', pending: true })
    try {
      const settled = await settleDraft(props.docId)
      if (!settled.ok) {
        dispatch({ type: 'quotePending', pending: false })
        return
      }
      const { quote } = await createQuote(
        props.token, props.sessionId, props.docId, s.quote.selection, settled.revision,
      )
      props.onInsertDocChip?.({ kind: 'doc', value: quote.quoteId })
      dispatch({ type: 'quoteClear' })
    } catch {
      dispatch({ type: 'quotePending', pending: false })
    }
  }, [props.docId, props.sessionId, props.token, props.onInsertDocChip, settleDraft])

  // V2 §5.1：句柄注册只发生在 loaded 之后；切文档 / 卸载由 cleanup 注销。
  const settleReady = state.view === 'document' && state.load === 'ready' && state.docId === props.docId
  useEffect(() => {
    const emit = onSettleReadyRef.current
    if (!emit) return
    if (!settleReady) {
      emit(null)
      return
    }
    const registeredGeneration = generation.current
    emit({
      docId: props.docId,
      handle: {
        settleDraft: (expectedDocId?: string) => {
          if (generation.current === registeredGeneration) return settleDraft(expectedDocId)
          const current = stateRef.current
          return Promise.resolve({
            ok: false,
            docId: expectedDocId ?? props.docId,
            revision: current.view === 'document' ? current.revision : 0,
            contentHash: headHashRef.current,
            reason: 'stale-handle' as const,
          })
        },
      },
    })
    return () => emit(null)
  }, [props.docId, settleReady, settleDraft])

  if (state.view !== 'document') return null
  const s = state

  return (
    <Surface bordered={false} className="prismdoc-panel flex h-full min-h-0 w-full min-w-0 flex-col">
      {/* 顶部导航栏：与 file viewer 同一套网格（左版本 / 中标题 / 右关闭） */}
      <Surface
        bordered={false}
        className="grid shrink-0 grid-cols-[auto_1fr_auto] items-center gap-3 px-4 py-2.5"
        style={{ borderBottom: '1px solid var(--c-border)' }}
      >
        <div
          className="flex shrink-0 items-center text-[length:var(--fs-sm)] font-medium text-[var(--c-text-secondary)]"
          title="文稿版本：每次保存修改后自动递增"
        >
          版本 {s.revision}
        </div>
        <div className="flex min-w-0 items-center justify-center gap-2 overflow-hidden">
          <FileText size={15} className="shrink-0 text-[var(--c-text-secondary)]/50" />
          <span className="truncate text-[length:var(--fs-md)] font-semibold text-[var(--c-text)]" title={s.title}>
            {s.title || '文稿'}
          </span>
        </div>
        <div className="flex shrink-0 items-center gap-1 justify-self-end">
          {props.onClose && (
            <button
              type="button"
              onClick={props.onClose}
              className="btn btn-icon btn-ghost"
              title="关闭"
              aria-label="关闭文稿"
            >
              <X size={16} className="text-[var(--c-text-secondary)]" />
            </button>
          )}
        </div>
      </Surface>

      {/* 工具栏：与 file viewer 第二行工具条同一套容器样式 */}
      <div className="shrink-0 border-b border-[var(--c-border)]/25 bg-[var(--c-surface-2)]/45 px-4 py-2">
        <PrismDocToolbar
          editor={editor}
          readOnly={Boolean(s.reviewContent)}
          onExportWord={() => void doExport()}
          typography={typography}
          onTypographyChange={setTypography}
        />
      </div>

      {s.reviewContent && (
        <div className="flex shrink-0 items-center gap-2 border-b border-[var(--c-border)]/25 bg-[var(--c-success)]/10 px-4 py-2 text-[length:var(--fs-sm)] text-[var(--c-text)]">
          已进入 Diff Mode，发现 {reviewCount} 处修改
        </div>
      )}

      {s.load === 'loading' && <div className="p-4 text-[length:var(--fs-sm)]">正在载入文稿…</div>}
      {s.load === 'error' && (
        <div className="p-4 text-[length:var(--fs-sm)] text-[var(--c-error)]">{s.error ?? '载入失败'}</div>
      )}
      {s.load === 'ready' && s.content && (
        <div className="min-h-0 flex-1 overflow-y-auto">
          <PrismDocEditor
            content={s.reviewContent ?? s.content}
            editable={!s.reviewContent}
            onChange={queueDraft}
            onSelectNodes={(ids) => dispatch({ type: 'quoteSelection', nodeIds: ids })}
            onEditorReady={setEditor}
            selectedNodeIds={s.quote?.selection ?? []}
            onQuote={
              s.quote && s.quote.selection.length > 0 && !s.reviewContent
                ? () => void quoteToChat()
                : undefined
            }
            quotePending={s.quote?.pending}
            hostClassName={typographyClass}
          />
        </div>
      )}

      {/* 底部：左字符数 / 右保存状态；审阅时中央浮条执行全部接受 / 全部拒绝 */}
      <div className="relative flex shrink-0 items-center gap-2 border-t border-[var(--c-border)] px-4 py-2 text-[length:var(--fs-sm)]">
        <span className="text-[var(--c-text-secondary)]">{charCount} 字符</span>
        <span className="flex-1" />
        <span className={s.save === 'conflict' || s.export === 'error' ? 'text-[var(--c-error)]' : 'text-[var(--c-success)]'}>
          {exportStatusText(s.export, s.exportDegraded) ?? (
            s.export === 'error'
              ? (s.error ?? '导出失败')
              : s.save === 'pending'
                ? '保存中…'
                : s.save === 'saved'
                  ? '已保存'
                  : s.save === 'conflict'
                    ? (s.error ?? '版本冲突')
                    : ''
          )}
        </span>
        {s.batchId && s.review !== 'none' && (
          <div className="absolute bottom-full left-1/2 mb-2 flex -translate-x-1/2 items-center gap-1 rounded-[var(--radius-card)] border border-[var(--c-border)] bg-[var(--c-surface)] p-1 shadow-lg">
            <button
              type="button"
              className="btn btn-sm"
              disabled={s.review === 'settling'}
              onClick={() => void settle('revert')}
            >
              全部拒绝
            </button>
            <button
              type="button"
              className="btn btn-sm btn-primary"
              disabled={s.review === 'settling'}
              onClick={() => void settle('confirm')}
            >
              全部接受
            </button>
          </div>
        )}
      </div>
    </Surface>
  )
}
