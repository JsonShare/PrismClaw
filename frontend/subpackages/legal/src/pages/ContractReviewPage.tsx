import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { submitHandoff } from '@/domains/handoff'
import { requestConversationOpen } from '@/domains/conversation-nav'
import {
  CONTRACT_REVIEW_EXPERT_ID,
  CONTRACT_REVIEW_SKILL_ID,
  CONTRACT_TYPE_GROUPS,
  STANCE_LABEL,
  STANCE_OPTIONS,
  STRICTNESS_LABEL,
  STRICTNESS_OPTIONS,
} from '../data/contractReviewExpert'
import {
  ALLOWED_EXT,
  MAX_SIZE,
  MAX_TEXT_CHARS,
  TEXT_SOURCE_NAME,
  buildReviewText,
  clearHistoryStorage,
  extOf,
  formatSize,
  formatWhen,
  makeSubmitRecord,
  readHistory,
  readReviewer,
  saveSubmitRecord,
  writeReviewer,
} from '../lib/contractReviewText'
import type { SourceKind } from '../lib/contractReviewText'
import type { ReviewForm, ReviewNotice, Stance, Strictness, SubmitRecord } from '../types/contractReview'

type FileSource = { kind: 'file'; name: string; sizeBytes: number; file: File }
type TextSource = { kind: 'text'; name: string; text: string }
type ReviewSource = FileSource | TextSource

const BLOCK_REASON: Record<SourceKind, string> = {
  file: '请先选择要审查的合同文件。',
  text: '请先粘贴要审查的合同文本。',
}

/**
 * 合同审查页（legal 域第 4 页）：只收集「合同输入源 + 四项参数」，经 handoff 交给核心建会话。
 *
 * 域不落盘：文件模式交原始 `File`，文本模式把粘贴内容物化为 `粘贴合同.md` 的 `File`，
 * 两者复用 `files` 通道，由核心上传到会话绑定的工作区（见 domain-package-template.md §5.6.1）。
 * 输入源不存 mimeType / 服务端 path，不新增 handoff 字段。
 * 交付物与 audit job 契约见 `legal/docs/合同审查最终交付物_完整实现方案.md`。
 */
export function ContractReviewPage() {
  const [form, setForm] = useState<ReviewForm>(() => ({
    stance: 'neutral',
    strictness: 'normal',
    contractType: '',
    reviewer: readReviewer(),
  }))
  const [sourceKind, setSourceKind] = useState<SourceKind>('file')
  const [fileSource, setFileSource] = useState<FileSource | null>(null)
  const [pastedText, setPastedText] = useState('')
  const [notice, setNotice] = useState<ReviewNotice | null>(null)
  const [history, setHistory] = useState<SubmitRecord[]>(() => readHistory())
  const [isDrag, setIsDrag] = useState(false)

  const inputRef = useRef<HTMLInputElement | null>(null)
  const uploadRef = useRef<HTMLDivElement | null>(null)
  const textRef = useRef<HTMLTextAreaElement | null>(null)
  const mountedRef = useRef(true)

  /** 唯一真源：输入源由当前 tab 与该 tab 的内容派生，不存第二份状态。 */
  const source = useMemo<ReviewSource | null>(() => {
    if (sourceKind === 'file') return fileSource
    if (!pastedText.trim()) return null
    return {
      kind: 'text',
      name: TEXT_SOURCE_NAME,
      text: pastedText,
    }
  }, [sourceKind, fileSource, pastedText])

  const switchKind = useCallback((kind: SourceKind) => {
    setSourceKind(kind)
    setNotice(null)
  }, [])

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
    }
  }, [])

  const patchForm = useCallback((patch: Partial<ReviewForm>) => {
    setForm((prev) => ({ ...prev, ...patch }))
  }, [])

  /* ── 选择：只做本地校验，不落盘；上传由核心在会话工作区完成 ────── */

  const pickFile = useCallback((picked: File | undefined) => {
    if (!picked) return
    const ext = extOf(picked.name)
    if (!ALLOWED_EXT.includes(ext)) {
      setNotice({ kind: 'err', message: '不支持的文件格式，请选择 docx 或 pdf。' })
      return
    }
    if (picked.size > MAX_SIZE) {
      setNotice({ kind: 'err', message: '文件超过 50M，请压缩后再试。' })
      return
    }
    if (picked.size === 0) {
      setNotice({ kind: 'err', message: '文件内容为空，请重新选择。' })
      return
    }
    setFileSource({
      kind: 'file',
      name: picked.name,
      sizeBytes: picked.size,
      file: picked,
    })
    setNotice(null)
  }, [])

  const openPicker = useCallback(() => inputRef.current?.click(), [])

  /* ── 提交前置条件的唯一判定源：按钮与守卫都读它 ─────────── */

  const sendBlockReason = source ? null : BLOCK_REASON[sourceKind]
  const canSubmit = sendBlockReason === null

  const handleSubmit = useCallback(() => {
    if (sendBlockReason) {
      setNotice({ kind: 'warn', message: sendBlockReason })
      const target = sourceKind === 'file' ? uploadRef.current : textRef.current
      target?.scrollIntoView({ behavior: 'smooth', block: 'center' })
      return
    }
    if (!source) return
    const selected = source
    const handoffFile = selected.kind === 'file'
      ? selected.file
      : new File([selected.text], selected.name, { type: 'text/markdown' })

    const result = submitHandoff({
      domainKey: 'legal',
      text: buildReviewText(form, { kind: selected.kind, name: selected.name }),
      files: [handoffFile],
      expertId: CONTRACT_REVIEW_EXPERT_ID,
      skillIds: [CONTRACT_REVIEW_SKILL_ID],
      autoSend: true,
      onComplete: (completion) => {
        if (completion.status !== 'committed') return
        const next = saveSubmitRecord(
          makeSubmitRecord(form, selected.name, {
            sessionId: completion.sessionId,
            workspaceId: completion.workspaceId,
          }),
        )
        if (mountedRef.current) setHistory(next)
      },
    })

    if (!result.accepted) {
      setNotice({ kind: 'err', message: `交接未受理（${result.reason ?? '未知原因'}），请检查后重试。` })
      return
    }
    setNotice(null)
  }, [source, sourceKind, form, sendBlockReason])

  /* ── 本地提交记录：点击直接跳转对应历史会话 ─────────────────
     记录只在 committed 时写入，必带 sessionId/workspaceId；缺定位字段的
     记录由 isSubmitRecord 过滤，不会进入列表。 */

  const openHistory = useCallback((record: SubmitRecord) => {
    const accepted = requestConversationOpen({
      sessionId: record.sessionId,
      workspaceId: record.workspaceId,
    })
    if (!accepted) {
      setNotice({ kind: 'err', message: '无法打开历史会话，请稍后重试。' })
    }
  }, [])

  const handleClearHistory = useCallback(() => {
    setHistory([])
    clearHistoryStorage()
  }, [])

  return (
    <div className="legal-page cr-page">
      <div className="legal-stage">
        <header className="legal-head">
          <h1 className="legal-head__title">合同审查</h1>
        </header>

        {notice ? (
          <div className={`cr-notice is-${notice.kind}`} role="alert">
            {notice.message}
          </div>
        ) : null}

        <section className="cr-block">
          <div className="legal-seg legal-seg--draft" role="tablist" aria-label="合同输入方式">
            <button
              type="button"
              role="tab"
              aria-selected={sourceKind === 'file'}
              className={`legal-seg__item${sourceKind === 'file' ? ' is-active' : ''}`}
              onClick={() => switchKind('file')}
            >
              合同文件
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={sourceKind === 'text'}
              className={`legal-seg__item${sourceKind === 'text' ? ' is-active' : ''}`}
              onClick={() => switchKind('text')}
            >
              粘贴文本
            </button>
          </div>
          <div className="cr-input-body">
          {sourceKind === 'file' ? (
            fileSource ? (
              <div className="cr-file-card">
                <div className="cr-file-summary">
                  <span className="cr-file-badge">
                    <FileGlyph />
                  </span>
                  <div className="cr-file-main">
                    <div className="cr-file-name" title={fileSource.name}>
                      {fileSource.name}
                    </div>
                    <div className="cr-file-meta">
                      {extOf(fileSource.name).toUpperCase()} · {formatSize(fileSource.sizeBytes)}
                    </div>
                  </div>
                </div>
                <button className="cr-file-btn" type="button" onClick={openPicker}>
                  重新上传
                </button>
              </div>
            ) : (
              <div
                ref={uploadRef}
                className={`cr-upload${isDrag ? ' is-drag' : ''}`}
                role="button"
                tabIndex={0}
                aria-label="选择或拖入合同文件"
                onClick={openPicker}
                onKeyDown={(event) => {
                  if (event.key === 'Enter' || event.key === ' ') {
                    event.preventDefault()
                    openPicker()
                  }
                }}
                onDragEnter={(event) => {
                  event.preventDefault()
                  setIsDrag(true)
                }}
                onDragOver={(event) => {
                  event.preventDefault()
                  setIsDrag(true)
                }}
                onDragLeave={(event) => {
                  event.preventDefault()
                  setIsDrag(false)
                }}
                onDrop={(event) => {
                  event.preventDefault()
                  setIsDrag(false)
                  pickFile(event.dataTransfer.files[0])
                }}
              >
                <span className="cr-upload-icon">
                  <UploadGlyph />
                </span>
                <div className="cr-upload-title">点击选择文件，或拖拽到此处</div>
                <div className="cr-upload-desc">支持 docx、pdf，文件最大不超过 50M</div>
                <div className="cr-formats">
                  <span className="cr-fmt">Word</span>
                  <span className="cr-fmt">PDF</span>
                  <span className="cr-fmt">≤ 50M</span>
                </div>
              </div>
            )
          ) : (
            <div className="cr-source-text-wrap">
              <textarea
                ref={textRef}
                className="cr-source-text"
                aria-label="粘贴合同文本"
                placeholder="将合同全文粘贴到此处…"
                maxLength={MAX_TEXT_CHARS}
                value={pastedText}
                onChange={(event) => setPastedText(event.target.value)}
              />
              <div className="cr-source-meta">
                <span>粘贴文本作为审查原件，只产出审查意见书（无原件副本，不生成修订版 / 批注版）</span>
                <span>{pastedText.length} / {MAX_TEXT_CHARS}</span>
              </div>
            </div>
          )}
          <input
            ref={inputRef}
            className="cr-hidden"
            type="file"
            accept=".docx,.pdf"
            multiple={false}
            onChange={(event) => {
              pickFile(event.target.files?.[0])
              event.target.value = ''
            }}
          />
          </div>
        </section>

        <section className="cr-block">
          <div className="cr-block-label">
            <b>填写审查信息</b>
          </div>
          <div className="cr-cfg">
            <div className="cr-cfg-row">
              <div className="cr-cfg-k">我方立场</div>
              <div className="cr-cfg-v">
                <SegGroup
                  ariaLabel="我方立场"
                  value={form.stance}
                  options={STANCE_OPTIONS}
                  onChange={(value: Stance) => patchForm({ stance: value })}
                />
              </div>
              <div className="cr-cfg-tip" title="决定风险条款偏向哪一方评估">
                按此立场评估风险
              </div>
            </div>
            <div className="cr-cfg-row">
              <div className="cr-cfg-k">审查口径</div>
              <div className="cr-cfg-v">
                <SegGroup
                  ariaLabel="审查口径"
                  value={form.strictness}
                  options={STRICTNESS_OPTIONS}
                  onChange={(value: Strictness) => patchForm({ strictness: value })}
                />
              </div>
              <div className="cr-cfg-tip" title="从严会列出更多优化项">
                影响提出的条目数量
              </div>
            </div>
            <div className="cr-cfg-row">
              <div className="cr-cfg-k">合同类型</div>
              <div className="cr-cfg-v">
                <select
                  className="cr-sel"
                  aria-label="合同类型"
                  value={form.contractType}
                  onChange={(event) => patchForm({ contractType: event.target.value })}
                >
                  <option value="">未指定（由专家按合同标题判断）</option>
                  {CONTRACT_TYPE_GROUPS.map((group) => (
                    <optgroup key={group.label} label={group.label}>
                      {group.options.map((option) => (
                        <option key={option} value={option}>
                          {option}
                        </option>
                      ))}
                    </optgroup>
                  ))}
                </select>
              </div>
              <div className="cr-cfg-tip" title="预先给出类型可免去专家再次确认路由">
                明确类型可免二次确认
              </div>
            </div>
            <div className="cr-cfg-row">
              <div className="cr-cfg-k">审阅人(可选)</div>
              <div className="cr-cfg-v">
                <input
                  className="cr-inp"
                  aria-label="审阅人"
                  maxLength={30}
                  placeholder="可留空，留空时对话落款为「未署名审阅」"
                  value={form.reviewer}
                  onChange={(event) => {
                    const value = event.target.value
                    patchForm({ reviewer: value })
                    writeReviewer(value.trim())
                  }}
                />
              </div>
              <div className="cr-cfg-tip" title="只在本机暂存输入初值，不从账号代填">
                用于对话回复落款
              </div>
            </div>
          </div>
        </section>

        <div className="cr-action">
          <button
            className="cr-start"
            type="button"
            disabled={!canSubmit}
            title={sendBlockReason ?? undefined}
            onClick={handleSubmit}
          >
            开始审查
          </button>
        </div>

        <section className="cr-history">
          <div className="cr-history-head">
            <div className="cr-history-title">本地提交记录</div>
            <div className="cr-history-side">
              <span className="cr-history-count">{history.length} 条</span>
              <button className="cr-btn-ghost" type="button" onClick={handleClearHistory}>
                清空历史
              </button>
            </div>
          </div>
          <div className="cr-history-list">
            {history.length === 0 ? (
              <div className="cr-history-empty">暂无提交记录 · 提供合同内容后点击「开始审查」</div>
            ) : (
              history.map((record) => (
                <div key={record.id} className="cr-hr">
                  <button
                    type="button"
                    className="cr-hr-open"
                    title="打开历史会话"
                    onClick={() => openHistory(record)}
                  >
                    <span className={`cr-hr-badge${extOf(record.fileName) === 'pdf' ? ' is-pdf' : ''}`}>
                      <FileGlyph />
                    </span>
                    <span className="cr-hr-main">
                      <span className="cr-hr-name">{record.fileName}</span>
                      <span className="cr-hr-meta">
                        {formatWhen(record.createdAt)} · {STANCE_LABEL[record.stance]} ·{' '}
                        {STRICTNESS_LABEL[record.strictness]} · {record.contractType || '类型未指定'}
                      </span>
                    </span>
                    <span className="cr-chip">已提交</span>
                    <ChevronGlyph />
                  </button>
                </div>
              ))
            )}
          </div>
        </section>
      </div>
    </div>
  )
}

function SegGroup<T extends string>(props: {
  value: T
  options: readonly { value: T; label: string }[]
  onChange: (value: T) => void
  ariaLabel: string
}) {
  return (
    <div className="cr-seg" role="group" aria-label={props.ariaLabel}>
      {props.options.map((option) => (
        <button
          key={option.value}
          type="button"
          className={props.value === option.value ? 'is-active' : ''}
          aria-pressed={props.value === option.value}
          onClick={() => props.onChange(option.value)}
        >
          {option.label}
        </button>
      ))}
    </div>
  )
}

function UploadGlyph() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.75} strokeLinecap="round" strokeLinejoin="round">
      <path d="M12 16V4M7 9l5-5 5 5M4 16v3a1 1 0 001 1h14a1 1 0 001-1v-3" />
    </svg>
  )
}

function FileGlyph() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.75} strokeLinecap="round" strokeLinejoin="round">
      <path d="M14 2H6a2 2 0 00-2 2v16a2 2 0 002 2h12a2 2 0 002-2V8z" />
      <path d="M14 2v6h6" />
    </svg>
  )
}

function ChevronGlyph() {
  return (
    <svg className="cr-hr-arrow" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.75} strokeLinecap="round" strokeLinejoin="round">
      <path d="M9 18l6-6-6-6" />
    </svg>
  )
}
