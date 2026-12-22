import { useCallback, useMemo, useRef, useState, type DragEvent } from 'react'
import { FileText, Plus, X } from 'lucide-react'
import sendIcon from '@/images/other_icon/send.png'
import { submitHandoff } from '@/domains/handoff'
import { DocGrid } from '../components/DocGrid'
import { ElementGrid } from '../components/ElementGrid'
import { ModeTabs } from '../components/ModeTabs'
import { SlotField } from '../components/SlotField'
import type { ElementGroupKey } from '../data/element'
import { expertIdFor, skillIdsFor } from '../data/expert'
import { DOC_TEMPLATES, expandTemplate, hasTemplate, templateSlots } from '../data/templates'
import { FREE_DRAFT_DOC, type TraditionalCategory } from '../data/traditional'
import { assembleElementText, assembleFromTemplate, emptySlots, missingKeySlots } from '../lib/assemble'
import type { ComposerMode, ElementPick } from '../types'

type Notice =
  | { kind: 'missing'; total: number; keyCount: number }
  | { kind: 'error'; message: string }

/**
 * 咨询框占位语，逐字取自原型 `phText()`（`法律文书起草_界面还原原型.html:325-330`）。
 *
 * 原型只有两种：
 *   传统文书「请上传传统文书，或提供案件情况说明和相关材料」
 *   要素式  「选择文书类型后，上传传统文书，或上传案件材料并说明背景情况」
 * 但原型在「自由起草」被选中时，会把该模板的正文句当占位层（`:427`：无填空位 →
 * 编辑器留空、那句话只做占位），所以这里多一档。
 */
const PLACEHOLDER = {
  traditional: '请上传传统文书，或提供案件情况说明和相关材料',
  element: '选择文书类型后，上传传统文书，或上传案件材料并说明背景情况',
  freeDraft: '请介绍案件背景、您的立场、您的要求和文书类型。描述越详细，起草越高效',
} as const

/**
 * 起草页的附件：**只选不传**。
 *
 * 域不再上传文件（2026-12-04 线上故障：域上传硬编码 `workspace_id=default`，
 * 而会话建在另一个工作区，附件 path 按会话工作区解析后指向不存在的目录，
 * 模型报 `file not found`）。现在只保留浏览器 `File` 引用，交给核心上传到
 * 「会话绑定的工作区」。
 *
 * 字段说明：
 *   - `file` 是原始 `File` 实例，交接时原样传给核心（`HandoffPayload.files`）
 *   - 其余字段只用于本地展示（文件名 / 大小）
 *   - 没有 `status` 三态：域侧不存在「上传中 / 已上传 / 失败」，
 *     上传进度与失败重试都由核心侧负责
 */
interface DraftFile {
  id: string
  name: string
  sizeBytes: number
  file: File
}

let fileSeq = 0
function nextFileId(): string {
  fileSeq += 1
  return `f_${Date.now().toString(36)}_${fileSeq}`
}

/** 附件卡上的大小文案（沿用原附件条的刻度：B / KB / MB） */
function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes}B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)}KB`
  return `${(bytes / 1024 / 1024).toFixed(1)}MB`
}

/**
 * 文书起草页。
 *
 * 只做**收集**：选类型、填信息、选文件，然后交给核心的新建任务页。
 * 会话、追问、产物管理全部是核心的（交接契约 §2 红线：不调 /api/sessions、
 * 不拼 prompt、不管流式）。
 *
 * 附件只**选择**不落盘：交接时把 `File` 交给核心，由核心上传到会话工作区
 * （域上传会落错工作区，见 `DraftFile` 的注释）。
 */
export function DraftPage() {
  const [mode, setMode] = useState<ComposerMode>('traditional')
  const [category, setCategory] = useState<TraditionalCategory>('all')
  const [elementGroup, setElementGroup] = useState<ElementGroupKey>('all')
  const [docType, setDocType] = useState<string | null>(null)
  const [slotValues, setSlotValues] = useState<Record<string, string>>({})
  const [bodyText, setBodyText] = useState('')
  const [elementPick, setElementPick] = useState<ElementPick | null>(null)
  const [attachments, setAttachments] = useState<DraftFile[]>([])
  const [notice, setNotice] = useState<Notice | null>(null)
  const [flashSlot, setFlashSlot] = useState<{ id: string; signal: number }>({ id: '', signal: 0 })
  const [isDrag, setIsDrag] = useState(false)

  const sheetRef = useRef<HTMLDivElement | null>(null)
  const bodyRef = useRef<HTMLTextAreaElement | null>(null)
  const fileInputRef = useRef<HTMLInputElement | null>(null)
  /** enter/leave 计数：指针掠过输入区内部子元素时不撤销高亮（与核心 ChatArea 同款） */
  const dragCounterRef = useRef(0)

  const template = hasTemplate(docType) ? DOC_TEMPLATES[docType] : null
  const slots = useMemo(() => (template ? templateSlots(template) : []), [template])
  const parts = useMemo(() => (template ? expandTemplate(template) : []), [template])

  const text = useMemo(() => {
    if (mode === 'element') return assembleElementText(bodyText, elementPick)
    if (template) return assembleFromTemplate(template, slotValues)
    // 传统模式下「没选文书类型」与「选了自由起草」走同一条文本路径。
    // 设计稿的咨询框一进来就能写（占位语就是「请上传传统文书，或提供案件情况说明和
    // 相关材料」），不选类型直接描述案情是主用法之一 —— 这段正文必须能发出去，
    // 否则输入框就是个死框。
    return bodyText.trim()
  }, [mode, bodyText, elementPick, template, slotValues])

  /**
   * 发送前置条件的**唯一判定源**：null = 可以发，否则是给用户看的原因。
   *
   * 按钮的 `disabled` / `title` 与 `handleSend` 的守卫都读它。之前这两处各写一套
   * （`canSend` 只算正文、`title` 另写一串三元、`handleSend` 里又是两道 if），
   * 结果出现"按钮亮着、点下去被守卫拦下"的死按钮——条件一旦分叉就必然对不上。
   *
   * 判定口径按设计稿的 `hasContent()`（原型 `:332`）：**有正文，或有已选择的附件**。
   * 传统模式不再要求先选文书类型——原型第一句占位语就是「请上传传统文书」，
   * 只传文件让系统起草是主路径；核心的 handoff 通道与 ChatArea 都接受纯附件
   * （`submitHandoff` 只在 text 与 files 同时为空时拒绝）。附件是**已选中**就算：
   * 域侧不再有上传过程，落盘由核心负责，文件始终随消息发出。
   * 要素式仍要求先选案由：没有案由时 `assembleElementText` 不补那句收尾语，
   * 模型只能猜要写哪种文书。
   */
  const sendBlockReason =
    mode === 'element' && !elementPick
      ? '请先选择案由与文书类型'
      : !text.trim() && attachments.length === 0
        ? mode === 'element'
          ? '请补充案件情况或上传材料'
          : '请填写正文或上传材料'
        : null
  const canSend = sendBlockReason === null
  /** 占位语：选了模板时不显示（显示的是模板正文），其余情况按上面三档取 */
  const bodyPlaceholder =
    mode === 'element'
      ? PLACEHOLDER.element
      : docType === FREE_DRAFT_DOC
        ? PLACEHOLDER.freeDraft
        : PLACEHOLDER.traditional

  /* ── 附件：只选择，不落盘 ─────────────────────────────────── */

  const handleFilesPicked = useCallback((files: File[]) => {
    if (files.length === 0) return
    const created: DraftFile[] = files.map((file) => ({
      id: nextFileId(),
      name: file.name,
      sizeBytes: file.size,
      file,
    }))
    setAttachments((prev) => [...prev, ...created])
  }, [])

  /**
   * 拖放文件到输入区：与点击选择共用 `handleFilesPicked`，所以拖入多份文件
   * 和点选多份文件行为一致。enter/leave 用计数配对，指针掠过输入区内部的
   * 附件卡、按钮等子元素时不会误撤高亮（同核心 ChatArea 的写法）。
   */
  const handleDragEnter = useCallback((event: DragEvent<HTMLDivElement>) => {
    if (!Array.from(event.dataTransfer?.types ?? []).includes('Files')) return
    event.preventDefault()
    dragCounterRef.current += 1
    setIsDrag(true)
  }, [])

  const handleDragOver = useCallback((event: DragEvent<HTMLDivElement>) => {
    if (!Array.from(event.dataTransfer?.types ?? []).includes('Files')) return
    // 不 preventDefault，浏览器不会把这次拖动当作可放置，drop 就不会触发
    event.preventDefault()
  }, [])

  const handleDragLeave = useCallback((_event: DragEvent<HTMLDivElement>) => {
    dragCounterRef.current = Math.max(0, dragCounterRef.current - 1)
    if (dragCounterRef.current === 0) setIsDrag(false)
  }, [])

  const handleDrop = useCallback(
    (event: DragEvent<HTMLDivElement>) => {
      event.preventDefault()
      dragCounterRef.current = 0
      setIsDrag(false)
      handleFilesPicked(Array.from(event.dataTransfer?.files ?? []))
    },
    [handleFilesPicked],
  )

  const handleRemoveFile = useCallback((id: string) => {
    setAttachments((prev) => prev.filter((item) => item.id !== id))
  }, [])

  /* ── 选择与输入 ───────────────────────────────────────────── */

  const resetContent = useCallback(() => {
    setDocType(null)
    setSlotValues({})
    setBodyText('')
    setElementPick(null)
    setNotice(null)
  }, [])

  const handleModeChange = useCallback(
    (next: ComposerMode) => {
      setMode(next)
      // 两种模式的字段不通用（模板槽位 vs 要素自述），切换即清空填写内容；
      // 附件是两种模式共用的，保留
      resetContent()
    },
    [resetContent],
  )

  const focusSlot = useCallback((slotId: string) => {
    const el = sheetRef.current?.querySelector<HTMLElement>(`[data-legal-slot="${slotId}"]`)
    if (!el) return
    el.scrollIntoView({ block: 'nearest' })
    el.focus({ preventScroll: true })
    setFlashSlot((prev) => ({ id: slotId, signal: prev.signal + 1 }))
  }, [])

  const handleSelectDoc = useCallback(
    (name: string) => {
      setDocType(name)
      setSlotValues({})
      setBodyText('')
      setNotice(null)
      // 选完卡片把视线拉回输入区：卡片列表可能已经滚到很下面了
      sheetRef.current?.scrollIntoView({ block: 'nearest' })
      if (name === FREE_DRAFT_DOC) window.setTimeout(() => bodyRef.current?.focus(), 0)
    },
    [],
  )

  const handleSlotChange = useCallback(
    (slotId: string, value: string) => {
      const next = { ...slotValues, [slotId]: value }
      setSlotValues(next)
      // 补齐后自动收起提示：提示条存在的意义是催填，填完了还挂着就是噪音
      if (template && emptySlots(template, next).length === 0) setNotice(null)
    },
    [slotValues, template],
  )

  const focusNextSlot = useCallback(
    (slotId: string) => {
      const index = slots.findIndex((slot) => slot.id === slotId)
      const next = slots[index + 1]
      if (next) focusSlot(next.id)
    },
    [focusSlot, slots],
  )

  /* ── 发送：组装 → 交接 ─────────────────────────────────────── */

  const handleSend = useCallback(
    () => {
      // 与按钮的置灰条件同源（`sendBlockReason`）。按钮置灰后这里正常走不到，
      // 但 `handleSend` 是提交的唯一出口，条件放在出口而不是只放在按钮上：
      // 将来加键盘发送时不会静默发出去一个空载荷。
      if (sendBlockReason) {
        setNotice({ kind: 'error', message: `${sendBlockReason}，再发送` })
        bodyRef.current?.focus()
        return
      }

      const finalText = text.trim()

      const empty = template ? emptySlots(template, slotValues) : []
      // 补全字段为空时起草信息不足，硬阻断发送。
      if (empty.length > 0) {
        const missing = missingKeySlots(template, slotValues)
        setNotice({ kind: 'missing', total: empty.length, keyCount: missing.length })
        focusSlot(empty[0].id)
        return
      }

      // 附件是**未落盘**的 File 实例：交给核心上传到「会话绑定的工作区」。
      // 域不再自己上传（域上传会落到别的工作区，导致 `file not found`）。
      const files: File[] = attachments.map((item) => item.file)

      // submitHandoff 是同步的（模块级状态 + 订阅），不存在 await 窗口，
      // 所以这里不设 loading 态 —— 设了也只是在同一次事件里 true→false，纯装饰。
      const result = submitHandoff({
        domainKey: 'legal',
        text: finalText,
        files,
        expertId: expertIdFor(docType, mode, elementPick),
        skillIds: skillIdsFor(mode, docType, elementPick),
        // 起草页是明确的执行意图：落地新任务页后直接发送，不再要求用户二次点击。
        // 核心消费 prefill 后走与发送按钮同一个 submit（架构规范 §5.6）。
        autoSend: true,
        back: true,
      })

      if (!result.accepted) {
        setNotice({ kind: 'error', message: `交接未受理（${result.reason ?? '未知原因'}）` })
        return
      }
      setNotice(null)
      // 深链参数不在这里清：URL 归 LegalWorkbenchApp 管，它在本域卸载时统一擦掉
      // ?domain=legal&page=draft。放在这里只覆盖"发送"一条出口，
      // 用户点侧栏切走时参数会留在地址栏，刷新就被拽回起草页。
    },
    [
      attachments,
      docType,
      elementPick,
      focusSlot,
      mode,
      sendBlockReason,
      slotValues,
      template,
      text,
    ],
  )

  /** 提示条上「去填写」：跳到第一个空槽 */
  const handleNoticeAction = useCallback(() => {
    const empty = emptySlots(template, slotValues)
    if (empty[0]) focusSlot(empty[0].id)
  }, [focusSlot, slotValues, template])

  const selectedLabel =
    mode === 'element'
      ? elementPick
        ? `${elementPick.caseType}·${elementPick.subType}`
        : null
      : docType

  return (
    <div className="legal-page">
      <div className="legal-stage">
        <header className="legal-head">
          <h1 className="legal-head__title">文书起草</h1>
        </header>

        <ModeTabs mode={mode} onChange={handleModeChange} />

        {/* 整个输入区都是放置目标：正文、附件条、底部工具行都在里面 */}
        <div
          className={`legal-composer${isDrag ? ' is-drag' : ''}`}
          onDragEnter={handleDragEnter}
          onDragOver={handleDragOver}
          onDragLeave={handleDragLeave}
          onDrop={handleDrop}
        >
          {/* 附件条：只显示「已选择」。域侧不再上传文件（落盘由核心在会话绑定的工作区
              完成），因此没有「上传中 / 失败重试」这些状态可言——文件交给核心后由它
              统一处理失败。样式沿用 legal-file 类名，结构与合同审查页的文件卡一致：
              图标 + 文件名 + 大小 + 移除。 */}
          {attachments.length > 0 && (
            <div className="legal-files">
              {attachments.map((item) => (
                <div key={item.id} className="legal-file" title={item.name}>
                  <span className="legal-file__icon" aria-hidden="true">
                    <FileText size={18} />
                  </span>
                  <span className="legal-file__info">
                    <span className="legal-file__name">{item.name}</span>
                    <span className="legal-file__meta">{formatSize(item.sizeBytes)}</span>
                  </span>
                  <button
                    type="button"
                    className="legal-file__remove"
                    title="移除"
                    aria-label={`移除 ${item.name}`}
                    onClick={() => handleRemoveFile(item.id)}
                  >
                    <X size={12} />
                  </button>
                </div>
              ))}
            </div>
          )}

          <div className="legal-sheet" ref={sheetRef}>
            {mode === 'traditional' && template ? (
              <p className="legal-sheet__prose">
                {parts.map((part, index) =>
                  part.kind === 'text' ? (
                    <span key={index}>{part.text}</span>
                  ) : (
                    <SlotField
                      key={index}
                      slot={part.slot}
                      value={slotValues[part.slot.id] ?? ''}
                      onChange={(value) => handleSlotChange(part.slot.id, value)}
                      onEnter={() => focusNextSlot(part.slot.id)}
                      flashSignal={flashSlot.id === part.slot.id ? flashSlot.signal : 0}
                    />
                  ),
                )}
              </p>
            ) : (
              <textarea
                ref={bodyRef}
                className="legal-sheet__text"
                value={bodyText}
                placeholder={bodyPlaceholder}
                aria-label={mode === 'element' ? '案件情况' : '文书内容'}
                spellCheck={false}
                onChange={(event) => setBodyText(event.target.value)}
              />
            )}
          </div>

          {notice && (
            <div
              className={`legal-hint${notice.kind === 'error' ? ' is-error' : ''}`}
              role="status"
              aria-live="polite"
            >
              <span className="legal-hint__text">
                {notice.kind === 'missing' &&
                  `还有 ${notice.total} 处信息未填写${
                    notice.keyCount > 0 ? `，其中 ${notice.keyCount} 处为关键要素` : ''
                  }`}
                {notice.kind === 'error' && notice.message}
              </span>
              {notice.kind === 'missing' && (
                <span className="legal-hint__actions">
                  <button type="button" className="legal-hint__btn" onClick={handleNoticeAction}>
                    去填写
                  </button>
                </span>
              )}
            </div>
          )}

          <div className="legal-composer__footer">
            <div className="legal-composer__left">
              <button
                type="button"
                className="legal-icon-btn"
                title="上传文件"
                aria-label="上传文件"
                onClick={() => fileInputRef.current?.click()}
              >
                <Plus size={18} strokeWidth={2} />
              </button>
              <input
                ref={fileInputRef}
                type="file"
                multiple
                hidden
                accept=".png,.jpg,.jpeg,.pdf,.doc,.docx,.txt,.xls,.xlsx"
                onChange={(event) => {
                  handleFilesPicked(Array.from(event.target.files ?? []))
                  event.target.value = ''
                }}
              />
              {selectedLabel && (
                <span className="legal-chip" title={selectedLabel}>
                  <span className="legal-chip__dot" aria-hidden="true" />
                  <span className="legal-chip__text">{selectedLabel}</span>
                </span>
              )}
            </div>
            <div className="legal-composer__right">
              <button
                type="button"
                className="legal-send"
                disabled={!canSend}
                title={sendBlockReason ?? '发送'}
                aria-label="发送"
                onClick={handleSend}
              >
                {/* 与核心输入区同一枚发送图标（同一张 PNG + mask 渲染），
                    保证两处观感一致；颜色由 currentColor 决定，随按钮态走 */}
                <span
                  aria-hidden="true"
                  className="legal-send__icon"
                  style={{
                    WebkitMaskImage: `url("${sendIcon}")`,
                    maskImage: `url("${sendIcon}")`,
                    WebkitMaskRepeat: 'no-repeat',
                    maskRepeat: 'no-repeat',
                    WebkitMaskPosition: 'center',
                    maskPosition: 'center',
                    WebkitMaskSize: 'contain',
                    maskSize: 'contain',
                  }}
                />
              </button>
            </div>
          </div>
        </div>

        {mode === 'traditional' ? (
          <DocGrid
            category={category}
            selected={docType}
            onCategoryChange={setCategory}
            onSelect={handleSelectDoc}
          />
        ) : (
          <ElementGrid
            group={elementGroup}
            pick={elementPick}
            onGroupChange={setElementGroup}
            onPick={(pick) => {
              setElementPick(pick)
              setNotice(null)
              window.setTimeout(() => bodyRef.current?.focus(), 0)
            }}
          />
        )}
      </div>
    </div>
  )
}
