import { useCallback, useEffect, useRef, useState, type DragEvent } from 'react'
import { FileText, Plus, Sparkles, X } from 'lucide-react'
import sendIcon from '@/images/other_icon/send.png'
import { submitHandoff } from '@/domains/handoff'
import { TARGET_LANGUAGES, type TargetLanguage } from '../data/directions'
import { MEDICAL_TRANSLATION_EXPERT_ID, MEDICAL_TRANSLATION_SKILL } from '../data/expert'
import { QUERIES } from '../data/queries'
import { SegGroup } from '../components/SegGroup'
import { buildTranslationText } from '../lib/translationText'
import {
  ALLOWED_EXT,
  MAX_SIZE,
  MAX_TEXT_CHARS,
  TEXT_SOURCE_NAME,
  extOf,
  formatSize,
} from '../lib/translationText'
import type { TranslateForm } from '../types/translation'

/**
 * 医学翻译页：用户常规操作只有「选目标语言 + 贴原文」。
 *
 * 咨询框只放**待翻译原文**（自由文本，不做场景分类），交付要求由预填参数经
 * `buildTranslationText` 统一组装。原文不进任务指令：粘贴原文物化为
 * `粘贴原文.txt` 走 files 通道，与附件同路（2026-12-04 故障红线：域不落盘，
 * 上传由核心在会话工作区完成）。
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

export function TranslatePage() {
  const [form, setForm] = useState<TranslateForm>(() => ({
    target: 'English',
    extra: '',
  }))
  const [bodyText, setBodyText] = useState('')
  const [attachments, setAttachments] = useState<MedFile[]>([])
  const [notice, setNotice] = useState<string | null>(null)
  const [dragOver, setDragOver] = useState(false)

  const bodyRef = useRef<HTMLTextAreaElement | null>(null)
  const extraRef = useRef<HTMLTextAreaElement | null>(null)
  const fileInputRef = useRef<HTMLInputElement | null>(null)

  /**
   * 发送前置条件的**唯一判定源**：null = 可以发，否则是给用户看的原因。
   * 按钮的 `disabled` / `title` 与 `handleSend` 的守卫都读它。
   */
  const sendBlockReason =
    !bodyText.trim() && attachments.length === 0 ? '请粘贴原文或上传材料' : null
  const canSend = sendBlockReason === null

  const patchForm = useCallback((patch: Partial<TranslateForm>) => {
    setForm((prev) => ({ ...prev, ...patch }))
    setNotice(null)
  }, [])

  /* ── 文本区自动增高 ───────────────────────────────────────── */

  const autoGrow = useCallback((el: HTMLTextAreaElement | null) => {
    if (!el) return
    const max = parseFloat(getComputedStyle(el).maxHeight) || 220
    el.style.height = 'auto'
    el.style.height = `${Math.min(el.scrollHeight, max)}px`
  }, [])

  useEffect(() => {
    autoGrow(bodyRef.current)
  }, [bodyText, autoGrow])

  useEffect(() => {
    autoGrow(extraRef.current)
  }, [form.extra, autoGrow])

  /* ── 附件：只选择，不落盘 ─────────────────────────────────── */

  const pickFiles = useCallback((picked: File[]) => {
    if (picked.length === 0) return
    const accepted: MedFile[] = []
    let rejected: string | null = null
    for (const file of picked) {
      if (!ALLOWED_EXT.includes(extOf(file.name))) {
        rejected = `「${file.name}」不是支持的格式`
        continue
      }
      if (file.size > MAX_SIZE) {
        rejected = `「${file.name}」超过 50M，请压缩后再试`
        continue
      }
      if (file.size === 0) {
        rejected = `「${file.name}」内容为空，请重新选择`
        continue
      }
      accepted.push({ id: nextFileId(), name: file.name, sizeBytes: file.size, file })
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
    if (!Array.from(event.dataTransfer?.types ?? []).includes('Files')) return
    dragCounterRef.current += 1
    setDragOver(true)
  }, [])

  const handleDragOver = useCallback((event: DragEvent<HTMLDivElement>) => {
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
      pickFiles(Array.from(event.dataTransfer?.files ?? []))
    },
    [pickFiles],
  )

  /* ── 示例卡：把示例原文填进咨询框，用户可自由改写 ────────────── */

  const handlePickQuery = useCallback((index: number) => {
    const q = QUERIES[index]
    // 原文语种本就不同，方向跟着变，否则示例翻成它自己
    setForm((prev) => ({ ...prev, target: q.target }))
    setBodyText(q.source)
    setNotice(null)
    bodyRef.current?.focus()
  }, [])

  /* ── 发送：组装 → 交接 ─────────────────────────────────────── */

  const handleSend = useCallback(() => {
    if (sendBlockReason) {
      setNotice(`${sendBlockReason}，再发送`)
      bodyRef.current?.focus()
      return
    }

    const pasted = bodyText.trim()
    // 原文物化为 粘贴原文.txt 走 files 通道，与附件同路；任务指令单独组装进 text
    const handoffFiles = attachments.map((item) => item.file)
    if (pasted) handoffFiles.push(new File([pasted], TEXT_SOURCE_NAME, { type: 'text/plain' }))
    const names = [...attachments.map((item) => item.name)]
    if (pasted) names.push(TEXT_SOURCE_NAME)
    const inputLabel =
      attachments.length > 0 && pasted ? '附件上传 + 粘贴文本' : attachments.length > 0 ? '附件上传' : '粘贴文本'

    const result = submitHandoff({
      domainKey: 'medical',
      text: buildTranslationText(form, {
        label: inputLabel,
        name: names.join('、'),
        // 只有真实上传才算「要文件」；纯粘贴默认给正文译文
        uploaded: attachments.length > 0,
      }),
      files: handoffFiles,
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
    // 原文是一次性的，清空；表单参数保留，便于连续翻译
    setBodyText('')
    setAttachments([])
  }, [attachments, bodyText, form, sendBlockReason])

  return (
    <div className="med-page">
      <div className="med-stage">
        <header className="med-head">
          <h1 className="med-head__title">医学翻译</h1>
        </header>

        {/* ── 预填参数：唯一必动项是目标语言，其余可选/自动 ──── */}
        <section className="med-form" aria-label="翻译要求">
          <div className="med-form__head">翻译要求</div>

          <div className="med-form__row">
            <span className="med-form__label">翻译语言</span>
            <SegGroup
              ariaLabel="翻译语言"
              value={form.target}
              options={TARGET_LANGUAGES.map((item) => ({ value: item, label: `翻译成 ${item}` }))}
              onChange={(target: TargetLanguage) => patchForm({ target })}
            />
          </div>

          <div className="med-form__row med-form__row--col">
            <span className="med-form__label">补充信息</span>
            <textarea
              ref={extraRef}
              className="med-form__extra"
              value={form.extra}
              placeholder="术语要求、目标市场、必须保留的缩写或限定语"
              aria-label="补充信息"
              spellCheck={false}
              onChange={(event) => patchForm({ extra: event.target.value })}
            />
            <span className="med-form__hint">自由填写；术语优先按此翻译，需要文件或指定格式也在此说明</span>
          </div>
        </section>

        {/* ── 咨询框：只放待翻译原文 ────────────────────────── */}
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
              maxLength={MAX_TEXT_CHARS}
              placeholder="粘贴待翻译的原文（摘要、方案、图注或提醒），或上传文件"
              aria-label="待翻译原文"
              spellCheck={false}
              onChange={(event) => {
                setBodyText(event.target.value)
                setNotice(null)
              }}
            />
            <span className="med-sheet__count">{bodyText.length} / {MAX_TEXT_CHARS}</span>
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
                  pickFiles(Array.from(event.target.files ?? []))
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
                title={`填入示例原文（翻译语言同步为 ${q.target}）`}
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
