import { useCallback, useEffect, useRef, useState, type DragEvent } from 'react'
import { Check, FileText, Plus, Sparkles, X } from 'lucide-react'
import sendIcon from '@/images/other_icon/send.png'
import { submitHandoff } from '@/domains/handoff'
import { DIRECTIONS, type Direction } from '../data/directions'
import { MEDICAL_TRANSLATION_EXPERT_ID, MEDICAL_TRANSLATION_SKILL } from '../data/expert'
import { QUERIES } from '../data/queries'
import { buildPrompt } from '../lib/prompt'

/**
 * 翻译页的附件：**只选不传**。
 *
 * 域不上传文件（2026-12-04 线上故障：域上传硬编码 `workspace_id=default`，
 * 而会话建在另一个工作区，附件 path 按会话工作区解析后指向不存在的目录，
 * 模型报 `file not found`）。这里只保留浏览器 `File` 引用，交给核心上传到
 * 「会话绑定的工作区」。
 *
 * 没有 `status` 三态：域侧不存在「上传中 / 已上传 / 失败」，上传进度与失败
 * 重试都由核心侧负责。
 */
interface MedFile {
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

/** 单文件上限，与设计稿一致 */
const MAX_FILE_BYTES = 50 * 1024 * 1024

/**
 * 医学翻译页。
 *
 * 只做**收集**：选方向、写原文、选文件，然后交给核心会话。
 * 会话、追问、产物管理全部是核心的（交接契约 §2 红线：不调 /api/sessions、
 * 不拼 prompt 模板给模型、不管流式）。
 *
 * 翻译与审校分开：本页只有翻译入口，没有审校页签。审校走会话追问或专家
 * `quickPrompts`。
 */
export function TranslatePage() {
  const [direction, setDirection] = useState<Direction>('中文 → English')
  /** 当前正文是否由某条推荐问题套模板生成；-1 = 未绑定 */
  const [templateIndex, setTemplateIndex] = useState(-1)
  const [bodyText, setBodyText] = useState('')
  const [attachments, setAttachments] = useState<MedFile[]>([])
  const [notice, setNotice] = useState<string | null>(null)
  const [popOpen, setPopOpen] = useState(false)
  const [dragOver, setDragOver] = useState(false)

  const bodyRef = useRef<HTMLTextAreaElement | null>(null)
  const fileInputRef = useRef<HTMLInputElement | null>(null)
  const chipWrapRef = useRef<HTMLSpanElement | null>(null)

  /**
   * 发送前置条件的**唯一判定源**：null = 可以发，否则是给用户看的原因。
   *
   * 按钮的 `disabled` / `title` 与 `handleSend` 的守卫都读它。条件一旦分叉
   * 就必然对不上，出现「按钮亮着、点下去被守卫拦下」的死按钮。
   *
   * 判定口径：**有正文，或有已选择的附件**。与 `handoff.ts` 一致（只在
   * text 与 files 同时为空时拒绝）。附件是「已选中」就算：域侧没有上传过程，
   * 落盘由核心负责，文件始终随消息发出。
   */
  const sendBlockReason =
    !bodyText.trim() && attachments.length === 0 ? '请填写正文或上传材料' : null
  const canSend = sendBlockReason === null

  /* ── 正文自动增高 ─────────────────────────────────────────── */

  const autoGrow = useCallback(() => {
    const el = bodyRef.current
    if (!el) return
    const max = parseFloat(getComputedStyle(el).maxHeight) || 220
    el.style.height = 'auto'
    el.style.height = `${Math.min(el.scrollHeight, max)}px`
  }, [])

  // 正文变化（含套模板、切方向重写）后同步高度
  useEffect(() => {
    autoGrow()
  }, [bodyText, autoGrow])

  /* ── 附件：只选择，不落盘 ─────────────────────────────────── */

  const handleFilesPicked = useCallback((files: File[]) => {
    if (files.length === 0) return
    const accepted: MedFile[] = []
    let rejected: string | null = null
    for (const file of files) {
      if (file.size > MAX_FILE_BYTES) {
        rejected = `「${file.name}」超过 50MB`
        continue
      }
      accepted.push({
        id: nextFileId(),
        name: file.name,
        sizeBytes: file.size,
        file,
      })
    }
    if (accepted.length > 0) setAttachments((prev) => [...prev, ...accepted])
    setNotice(rejected)
  }, [])

  const handleRemoveFile = useCallback((id: string) => {
    setAttachments((prev) => prev.filter((item) => item.id !== id))
  }, [])

  /* ── 拖拽上传（设计稿 composer 级 drop）────────────────────── */

  // 用计数器而不是 relatedTarget 判断「是否真的离开」：子元素之间移动也会
  // 触发 dragleave，relatedTarget 在部分浏览器下为 null，会误清高亮。
  const dragCounterRef = useRef(0)

  const handleDragEnter = useCallback((event: DragEvent<HTMLDivElement>) => {
    // 只对文件拖拽高亮；拖入选中文字时 types 不含 'Files'
    if (!Array.from(event.dataTransfer?.types ?? []).includes('Files')) return
    dragCounterRef.current += 1
    setDragOver(true)
  }, [])

  const handleDragOver = useCallback((event: DragEvent<HTMLDivElement>) => {
    // 必须 preventDefault，否则浏览器不会触发 drop
    event.preventDefault()
  }, [])

  const handleDragLeave = useCallback(() => {
    dragCounterRef.current = Math.max(0, dragCounterRef.current - 1)
    if (dragCounterRef.current === 0) setDragOver(false)
  }, [])

  const handleDrop = useCallback(
    (event: DragEvent<HTMLDivElement>) => {
      event.preventDefault()
      dragCounterRef.current = 0
      setDragOver(false)
      const files = Array.from(event.dataTransfer?.files ?? [])
      if (files.length > 0) handleFilesPicked(files)
    },
    [handleFilesPicked],
  )

  /* ── 语言方向 ─────────────────────────────────────────────── */

  const handleDirectionChange = useCallback(
    (next: Direction) => {
      setDirection(next)
      // 已套用模板且未改动正文时，开头语随方向同步改写
      if (templateIndex >= 0) {
        setBodyText(buildPrompt(QUERIES[templateIndex], next))
      }
      setPopOpen(false)
    },
    [templateIndex],
  )

  // 浮层：点外部 / Esc / 页面滚动时关闭。
  // 滚动必须关：浮层绝对定位在 `.med-page`（overflow-y: auto）内，页面滚下去后
  // 浮层会被容器上边界裁掉，只剩半截。
  useEffect(() => {
    if (!popOpen) return
    const onPointerDown = (event: MouseEvent) => {
      if (!chipWrapRef.current?.contains(event.target as Node)) setPopOpen(false)
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setPopOpen(false)
    }
    const onScroll = () => setPopOpen(false)
    document.addEventListener('mousedown', onPointerDown)
    document.addEventListener('keydown', onKeyDown)
    // capture 阶段才能捕获任意滚动容器的 scroll（scroll 不冒泡）
    window.addEventListener('scroll', onScroll, true)
    return () => {
      document.removeEventListener('mousedown', onPointerDown)
      document.removeEventListener('keydown', onKeyDown)
      window.removeEventListener('scroll', onScroll, true)
    }
  }, [popOpen])

  /* ── 正文输入 ─────────────────────────────────────────────── */

  const handleBodyChange = useCallback((value: string) => {
    setBodyText(value)
    // 用户改动正文后不再跟随方向重写
    setTemplateIndex(-1)
    setNotice(null)
  }, [])

  /* ── 推荐问题 ─────────────────────────────────────────────── */

  const handlePickQuery = useCallback((index: number) => {
    const q = QUERIES[index]
    // 示例自带方向，点击后同步切换，避免 chip 与正文不一致
    setDirection(q.dir)
    setTemplateIndex(index)
    setBodyText(buildPrompt(q))
    setNotice(null)
    bodyRef.current?.focus()
    // 光标移到末尾，用户可直接续写
    requestAnimationFrame(() => {
      const el = bodyRef.current
      if (el) el.setSelectionRange(el.value.length, el.value.length)
    })
  }, [])

  /* ── 发送：组装 → 交接 ─────────────────────────────────────── */

  const handleSend = useCallback(() => {
    // 与按钮的置灰条件同源。按钮置灰后这里正常走不到，但 `handleSend` 是提交的
    // 唯一出口，条件放在出口而不是只放在按钮上：将来加键盘发送时不会静默发出空载荷。
    if (sendBlockReason) {
      setNotice(`${sendBlockReason}，再发送`)
      bodyRef.current?.focus()
      return
    }

    const result = submitHandoff({
      domainKey: 'medical',
      text: bodyText.trim(),
      // 附件是**未落盘**的 File 实例：交给核心上传到「会话绑定的工作区」
      files: attachments.map((item) => item.file),
      expertId: MEDICAL_TRANSLATION_EXPERT_ID,
      skillIds: [MEDICAL_TRANSLATION_SKILL],
      // 翻译页是明确的执行意图：落地新任务页后直接发送，不再要求二次点击
      autoSend: true,
    })

    if (!result.accepted) {
      setNotice(`交接未受理（${result.reason ?? '未知原因'}）`)
      return
    }
    setNotice(null)
    setBodyText('')
    setTemplateIndex(-1)
    setAttachments([])
  }, [attachments, bodyText, sendBlockReason])

  return (
    <div className="med-page">
      <div className="med-stage">
        <header className="med-head">
          <h1 className="med-head__title">医学翻译</h1>
        </header>

        <div
          className={`med-composer${dragOver ? ' is-drag' : ''}`}
          onDragEnter={handleDragEnter}
          onDragOver={handleDragOver}
          onDragLeave={handleDragLeave}
          onDrop={handleDrop}
        >
          {attachments.length > 0 && (
            <div className="med-files">
              {attachments.map((item) => (
                <div className="med-file" key={item.id} title={item.name}>
                  <span className="med-file__icon" aria-hidden="true">
                    <FileText size={18} strokeWidth={1.6} />
                  </span>
                  <span className="med-file__info">
                    <span className="med-file__name">{item.name}</span>
                    <span className="med-file__meta">{formatSize(item.sizeBytes)}</span>
                  </span>
                  <button
                    type="button"
                    className="med-file__remove"
                    title="移除"
                    aria-label={`移除 ${item.name}`}
                    onClick={() => handleRemoveFile(item.id)}
                  >
                    <X size={8} strokeWidth={1.6} />
                  </button>
                </div>
              ))}
            </div>
          )}

          <div className="med-sheet">
            <textarea
              ref={bodyRef}
              className="med-sheet__text"
              value={bodyText}
              placeholder="请上传原文，或说明要翻译的内容、目标市场与术语要求"
              aria-label="翻译内容"
              spellCheck={false}
              onChange={(event) => handleBodyChange(event.target.value)}
            />
          </div>

          <div className="med-composer__footer">
            <div className="med-composer__left">
              <button
                type="button"
                className="med-icon-btn"
                title="上传文件"
                aria-label="上传文件"
                onClick={() => fileInputRef.current?.click()}
              >
                <Plus size={18} strokeWidth={2} />
              </button>
              <input
                ref={fileInputRef}
                id="med-file-input"
                type="file"
                multiple
                hidden
                accept=".png,.jpg,.jpeg,.pdf,.doc,.docx,.txt,.xls,.xlsx"
                onChange={(event) => {
                  handleFilesPicked(Array.from(event.target.files ?? []))
                  event.target.value = ''
                }}
              />

              <span className="med-chip-wrap" ref={chipWrapRef}>
                <button
                  type="button"
                  className="med-chip"
                  aria-haspopup="listbox"
                  aria-expanded={popOpen}
                  onClick={() => setPopOpen((prev) => !prev)}
                >
                  <i className="med-chip__dot" aria-hidden="true" />
                  <span className="med-chip__text">{direction}</span>
                  <svg
                    className="med-chip__caret"
                    width="10"
                    height="10"
                    viewBox="0 0 16 16"
                    fill="none"
                    aria-hidden="true"
                  >
                    <path
                      d="M4 6.5 8 10.5 12 6.5"
                      stroke="currentColor"
                      strokeWidth="1.6"
                      strokeLinecap="round"
                      strokeLinejoin="round"
                    />
                  </svg>
                </button>
                {popOpen && (
                  <div className="med-pop" role="listbox">
                    {DIRECTIONS.map((item) => {
                      const selected = item === direction
                      return (
                        <button
                          key={item}
                          type="button"
                          className={`med-pop__item${selected ? ' is-sel' : ''}`}
                          role="option"
                          aria-selected={selected}
                          onClick={() => handleDirectionChange(item)}
                        >
                          <span>{item}</span>
                          <Check className="med-pop__check" size={12} strokeWidth={1.7} />
                        </button>
                      )
                    })}
                  </div>
                )}
              </span>
            </div>

            <div className="med-composer__right">
              <button
                type="button"
                className="med-send"
                disabled={!canSend}
                title={sendBlockReason ?? '发送'}
                aria-label="发送"
                onClick={handleSend}
              >
                {/* 与核心输入区同一枚发送图标（同一张 PNG + mask 渲染），
                    颜色由 currentColor 决定，随按钮态走 */}
                <span
                  aria-hidden="true"
                  className="med-send__icon"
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

        {notice && (
          <div className="med-hint" role="status" aria-live="polite">
            {notice}
          </div>
        )}

        <div className="med-catalog">
          <div className="med-catalog__head">
            <span className="med-catalog__rule" aria-hidden="true" />
            <span className="med-catalog__label">
              <Sparkles size={16} strokeWidth={1.3} />
              试一试
            </span>
            <span className="med-catalog__rule med-catalog__rule--r" aria-hidden="true" />
          </div>
          <div className="med-grid">
            {QUERIES.map((q, index) => (
              <button
                key={q.summary}
                type="button"
                className="med-card"
                title={buildPrompt(q)}
                onClick={() => handlePickQuery(index)}
              >
                <span className="med-card__title">
                  {q.summary}
                  <svg
                    className="med-card__arrow"
                    width="15"
                    height="15"
                    viewBox="0 0 16 16"
                    fill="none"
                    aria-hidden="true"
                  >
                    <path
                      d="M5 11 11 5M11 5H6M11 5v5"
                      stroke="currentColor"
                      strokeWidth="1.5"
                      strokeLinecap="round"
                      strokeLinejoin="round"
                    />
                  </svg>
                </span>
              </button>
            ))}
          </div>
        </div>
      </div>
    </div>
  )
}
