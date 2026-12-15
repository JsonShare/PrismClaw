import { useCallback, useEffect, useRef, useState, type DragEvent } from 'react'
import { FileText, Plus, Sparkles, X } from 'lucide-react'
import sendIcon from '@/images/other_icon/send.png'
import { attachmentBlockReason, submitHandoff } from '@/domains/handoff'
import { RECORD_EXPERT_ID, RECORD_SKILL } from '../data/expert'
import { RECORD_QUERIES } from '../data/recordQueries'
import { RecordTaskSettings } from '../components/TaskSettings'
import {
  DEFAULT_RECORD_SETTINGS,
  MAX_BODY_CHARS,
  buildRecordTaskText,
  loadRecordSettings,
  recordSummary,
  saveRecordSettings,
  type InputKind,
  type RecordSettings,
} from '../lib/taskTemplates'

/**
 * 病历页的附件：**只选不传**。
 *
 * 与翻译页同一口径：域不上传文件（2026-12-04 线上故障：域上传硬编码
 * `workspace_id=default`，而会话建在另一个工作区，附件 path 按会话工作区解析
 * 后指向不存在的目录，模型报 `file not found`）。这里只保留浏览器 `File`
 * 引用，交给核心上传到「会话绑定的工作区」。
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

/** 单文件上限，与翻译页一致 */
const MAX_FILE_BYTES = 50 * 1024 * 1024

/**
 * 智能病历页。
 *
 * 只做**收集**：写资料、选文件、整理任务设置，然后交给核心会话。页面只组装
 * 用户可见的任务文本，不代写技能执行流程；会话、追问、产物管理和流式均归核心。
 *
 * 与翻译页的差异只有两处：`accept` 多一个 webp（影像为主输入），
 * 专家/技能换成 `record-med`。其余结构与样式完全复用。
 */
export function RecordPage() {
  const [bodyText, setBodyText] = useState('')
  const [attachments, setAttachments] = useState<MedFile[]>([])
  const [notice, setNotice] = useState<string | null>(null)
  const [dragOver, setDragOver] = useState(false)
  const [settings, setSettings] = useState<RecordSettings>(loadRecordSettings)
  const [submitting, setSubmitting] = useState(false)
  const submittingRef = useRef(false)
  const mountedRef = useRef(true)

  useEffect(() => {
    mountedRef.current = true
    return () => { mountedRef.current = false }
  }, [])

  const bodyRef = useRef<HTMLTextAreaElement | null>(null)
  const fileInputRef = useRef<HTMLInputElement | null>(null)

  /**
   * 发送前置条件的**唯一判定源**：null = 可以发，否则是给用户看的原因。
   *
   * 按钮的 `disabled` / `title` 读 `sendBlockReason`；`handleSend` 对同一组
   * 条件做出口守卫，避免将来增加键盘入口时绕过校验。
   *
   * 判定口径：提交中、附件超过核心上限、或既无正文也无附件时阻止发送。
   */
  const attachmentReason = attachmentBlockReason(
    attachments.map((item) => ({ type: item.file.type, size: item.file.size })),
  )
  const sendBlockReason = submitting
    ? '正在创建会话，请稍候'
    : attachmentReason
      ?? (!bodyText.trim() && attachments.length === 0 ? '请上传资料或粘贴报告文本' : null)
  const canSend = sendBlockReason === null
  const inputKind: InputKind = attachments.length > 0 ? 'file' : 'text'
  const fileNames = attachments.map((item) => item.name)
  const taskPreview = buildRecordTaskText({ settings, kind: inputKind, fileNames, bodyText })
  const summary = recordSummary(settings, inputKind)

  const updateSettings = useCallback((next: RecordSettings) => {
    setSettings(next)
    saveRecordSettings(next)
  }, [])
  const resetSettings = useCallback(() => {
    updateSettings({
      ...DEFAULT_RECORD_SETTINGS,
      focus: [...DEFAULT_RECORD_SETTINGS.focus],
    })
  }, [updateSettings])

  /* ── 正文自动增高 ─────────────────────────────────────────── */

  const autoGrow = useCallback(() => {
    const el = bodyRef.current
    if (!el) return
    const max = parseFloat(getComputedStyle(el).maxHeight) || 220
    el.style.height = 'auto'
    el.style.height = `${Math.min(el.scrollHeight, max)}px`
  }, [])

  useEffect(() => {
    autoGrow()
  }, [bodyText, autoGrow])

  /* ── 附件：只选择，不落盘 ─────────────────────────────────── */

  const handleFilesPicked = useCallback((files: File[]) => {
    if (submittingRef.current || files.length === 0) return
    const accepted: MedFile[] = []
    let rejected: string | null = null
    for (const file of files) {
      if (file.size === 0) {
        rejected = `「${file.name}」是空文件`
        continue
      }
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

  /* ── 拖拽上传（composer 级 drop）──────────────────────────── */

  // 用计数器而不是 relatedTarget 判断「是否真的离开」：子元素之间移动也会
  // 触发 dragleave，relatedTarget 在部分浏览器下为 null，会误清高亮。
  const dragCounterRef = useRef(0)

  const handleDragEnter = useCallback((event: DragEvent<HTMLDivElement>) => {
    if (submittingRef.current) return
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

  /* ── 正文输入 ─────────────────────────────────────────────── */

  const handleBodyChange = useCallback((value: string) => {
    setBodyText(value)
    setNotice(null)
  }, [])

  /* ── 推荐问题 ─────────────────────────────────────────────── */

  const handlePickQuery = useCallback((index: number) => {
    setBodyText(RECORD_QUERIES[index].source)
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
    // ref 防止同一事件循环内重复点击；state 负责按钮与提示文案。
    if (submittingRef.current) return
    if (attachmentReason) {
      setNotice(attachmentReason)
      return
    }
    if (!bodyText.trim() && attachments.length === 0) {
      setNotice('请上传资料或粘贴报告文本，再发送')
      bodyRef.current?.focus()
      return
    }

    const kind: InputKind = attachments.length > 0 ? 'file' : 'text'
    submittingRef.current = true
    setSubmitting(true)
    setNotice('正在校验技能并创建会话…')
    const result = submitHandoff({
      domainKey: 'medical',
      text: buildRecordTaskText({
        settings,
        kind,
        fileNames: attachments.map((item) => item.name),
        bodyText,
      }),
      // 附件是**未落盘**的 File 实例：交给核心上传到「会话绑定的工作区」
      files: attachments.map((item) => item.file),
      expertId: RECORD_EXPERT_ID,
      skillIds: [RECORD_SKILL],
      // 病历页是明确的执行意图：落地新任务页后直接发送，不再要求二次点击
      autoSend: true,
      onComplete: (completion) => {
        if (completion.status === 'committed' || !mountedRef.current) return
        submittingRef.current = false
        setSubmitting(false)
        const reason = completion.status === 'failed'
          ? `交接失败（${completion.reason}），输入已保留，请检查后重试。`
          : `交接已取消（${completion.reason}），输入已保留，请重新发送。`
        setNotice(reason)
      },
    })

    if (!result.accepted) {
      submittingRef.current = false
      setSubmitting(false)
      setNotice(`交接未受理（${result.reason ?? '未知原因'}），输入已保留。`)
      return
    }
    // committed 时核心已切到会话页，本组件会卸载；不要清空正文或 File 引用。
  }, [attachments, attachmentReason, bodyText, settings])

  return (
    <div className="med-page">
      <div className="med-stage">
        <header className="med-head">
          <h1 className="med-head__title">智能病历</h1>
        </header>

        <RecordTaskSettings
          settings={settings}
          kind={inputKind}
          summary={summary}
          preview={taskPreview}
          disabled={submitting}
          onChange={updateSettings}
          onReset={resetSettings}
        />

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
                    title={submitting ? '正在提交，暂不能移除' : '移除'}
                    aria-label={`移除 ${item.name}`}
                    disabled={submitting}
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
              placeholder="请上传病历资料（出院记录、化验单、影像或病理报告），或粘贴报告文本"
              aria-label="病历资料"
              maxLength={MAX_BODY_CHARS}
              readOnly={submitting}
              spellCheck={false}
              onChange={(event) => handleBodyChange(event.target.value)}
            />
          </div>

          <div className="med-composer__footer">
            <div className="med-composer__left">
              <button
                type="button"
                className="med-icon-btn"
                title={submitting ? '正在提交，请稍候' : '上传文件'}
                aria-label="上传文件"
                disabled={submitting}
                onClick={() => fileInputRef.current?.click()}
              >
                <Plus size={18} strokeWidth={2} />
              </button>
              <input
                ref={fileInputRef}
                type="file"
                multiple
                hidden
                disabled={submitting}
                // 比翻译页多 webp：病历页以影像为主输入，核心预览链路已支持 webp
                accept=".png,.jpg,.jpeg,.webp,.pdf,.doc,.docx,.txt,.xls,.xlsx"
                onChange={(event) => {
                  handleFilesPicked(Array.from(event.target.files ?? []))
                  event.target.value = ''
                }}
              />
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

        {(notice || attachmentReason) && (
          <div className="med-hint" role="status" aria-live="polite">
            {attachmentReason ?? notice}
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
            {RECORD_QUERIES.map((q, index) => (
              <button
                key={q.summary}
                type="button"
                className="med-card"
                title={q.source}
                disabled={submitting}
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
