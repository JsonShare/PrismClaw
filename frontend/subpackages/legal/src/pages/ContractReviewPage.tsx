import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { ChevronRight, Clock3, Search } from 'lucide-react'
import { submitHandoff } from '@/domains/handoff'
import { requestConversationOpen } from '@/domains/conversation-nav'
import { getAuthUserId } from '@/lib/system-adapter'
import FileIcon from '@/components/file/FileIcon'
import { ModalShell } from '@/components/modals/ModalShell'
import {
  contractReviewRoute,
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
 * 交付物与 audit job 契约见 `legal/docs/02-合同审查.md`。
 */
export function ContractReviewPage() {
  // 身份快照：挂载时捕获一次，域不订阅登录状态；仅用于 localStorage 按用户隔离 key
  const [userId] = useState(() => getAuthUserId())
  const [form, setForm] = useState<ReviewForm>(() => ({
    stance: 'neutral',
    strictness: 'normal',
    contractType: '',
    reviewer: readReviewer(userId),
  }))
  const [sourceKind, setSourceKind] = useState<SourceKind>('file')
  const [fileSource, setFileSource] = useState<FileSource | null>(null)
  const [pastedText, setPastedText] = useState('')
  const [notice, setNotice] = useState<ReviewNotice | null>(null)
  const [history, setHistory] = useState<SubmitRecord[]>(() => readHistory(userId))
  const [historyOpen, setHistoryOpen] = useState(false)
  const [historyQuery, setHistoryQuery] = useState('')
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

  const recentHistory = useMemo(() => history.slice(0, 3), [history])
  const filteredHistory = useMemo(() => {
    const query = historyQuery.trim().toLocaleLowerCase('zh-CN')
    if (!query) return history
    return history.filter((record) => (
      [
        record.fileName,
        record.contractType,
        record.reviewer,
        STANCE_LABEL[record.stance],
        STRICTNESS_LABEL[record.strictness],
      ].some((value) => value.toLocaleLowerCase('zh-CN').includes(query))
    ))
  }, [history, historyQuery])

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

  useEffect(() => {
    setHistory(readHistory(userId))
    setForm((prev) => ({ ...prev, reviewer: readReviewer(userId) }))
  }, [userId])

  useEffect(() => {
    if (!historyOpen) return
    setHistoryQuery('')
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setHistoryOpen(false)
    }
    document.addEventListener('keydown', onKeyDown)
    return () => document.removeEventListener('keydown', onKeyDown)
  }, [historyOpen])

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
    const submitUserId = userId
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

    const route = contractReviewRoute(form.contractType)
    const result = submitHandoff({
      domainKey: 'legal',
      text: buildReviewText(form, { kind: selected.kind, name: selected.name }),
      files: [handoffFile],
      expertId: route.expertId,
      skillIds: route.skillIds,
      autoSend: true,
      back: true,
      onComplete: (completion) => {
        if (completion.status !== 'committed' || !submitUserId) return
        // 延迟回传期间切换账号：记录仍归属原账号，但不能写进当前账号的视图/存储。
        if (getAuthUserId() !== submitUserId) return
        const next = saveSubmitRecord(
          submitUserId,
          makeSubmitRecord(form, selected.name, {
            sessionId: completion.sessionId,
            workspaceId: completion.workspaceId,
          }),
        )
        if (mountedRef.current && getAuthUserId() === submitUserId) setHistory(next)
      },
    })

    if (!result.accepted) {
      setNotice({ kind: 'err', message: `交接未受理（${result.reason ?? '未知原因'}），请检查后重试。` })
      return
    }
    setNotice(null)
  }, [source, sourceKind, form, sendBlockReason, userId])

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
      return
    }
    setHistoryOpen(false)
  }, [])

  const handleClearHistory = useCallback(() => {
    setHistory([])
    setHistoryQuery('')
    setHistoryOpen(false)
    clearHistoryStorage(userId)
  }, [userId])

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
                  placeholder="可留空，留空时使用默认审阅人「PrismClaw」"
                  value={form.reviewer}
                  onChange={(event) => {
                    const value = event.target.value
                    patchForm({ reviewer: value })
                    writeReviewer(userId, value.trim())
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

        <section className="cr-history" aria-labelledby="cr-recent-title">
          <div className="cr-history-head">
            <h2 className="cr-history-title" id="cr-recent-title">
              <Clock3 size={20} strokeWidth={1.8} aria-hidden="true" />
              最近任务
            </h2>
            {history.length > 0 ? (
              <button
                className="cr-history-all"
                type="button"
                onClick={() => setHistoryOpen(true)}
              >
                全部
                <ChevronRight size={17} strokeWidth={1.7} aria-hidden="true" />
              </button>
            ) : null}
          </div>
          {history.length === 0 ? (
            <div className="cr-history-empty">暂无任务 · 提供合同内容后点击「开始审查」</div>
          ) : (
            <div className="cr-recent-list">
              {recentHistory.map((record) => (
                <RecentTaskRow
                  key={record.id}
                  record={record}
                  onOpen={openHistory}
                />
              ))}
            </div>
          )}
        </section>
      </div>

      <ModalShell
        open={historyOpen}
        onClose={() => setHistoryOpen(false)}
        title="历史任务"
        maxWidth="max-w-[1120px]"
        panelClassName="cr-history-modal modal-opaque"
        headerRight={history.length > 0 ? (
          <button className="cr-btn-ghost" type="button" onClick={handleClearHistory}>
            清空历史
          </button>
        ) : undefined}
      >
        <div className="cr-history-modal-body">
          <div className="cr-history-toolbar">
            <label className="cr-history-search">
              <Search size={16} strokeWidth={1.8} aria-hidden="true" />
              <input
                type="search"
                value={historyQuery}
                onChange={(event) => setHistoryQuery(event.target.value)}
                placeholder="搜索合同信息"
                aria-label="搜索合同信息"
              />
            </label>
            <span className="cr-history-count">
              {historyQuery ? `${filteredHistory.length} / ${history.length} 条` : `${history.length} 条`}
            </span>
          </div>

          {history.length === 0 ? (
            <div className="cr-history-empty">暂无历史任务</div>
          ) : filteredHistory.length === 0 ? (
            <div className="cr-history-empty">没有匹配的历史任务</div>
          ) : (
            <div className="cr-history-table-wrap">
              <table className="cr-history-table">
                <thead>
                  <tr>
                    <th scope="col">合同名称</th>
                    <th scope="col">提交时间</th>
                    <th scope="col">状态</th>
                    <th scope="col">
                      <span className="sr-only">操作</span>
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {filteredHistory.map((record) => (
                    <tr key={record.id}>
                      <td>
                        <button
                          type="button"
                          className="cr-history-task"
                          title="打开历史会话"
                          onClick={() => openHistory(record)}
                        >
                          <FileIcon filename={record.fileName} size={26} />
                          <span className="cr-history-task-text">
                            <span className="cr-history-task-name">{record.fileName}</span>
                            <span className="cr-history-task-meta">
                              {STANCE_LABEL[record.stance]} · {STRICTNESS_LABEL[record.strictness]} · {record.contractType || '类型未指定'}
                            </span>
                          </span>
                        </button>
                      </td>
                      <td className="cr-history-time">{formatWhen(record.createdAt)}</td>
                      <td>
                        <span className="cr-status-submitted">已提交</span>
                      </td>
                      <td className="cr-history-action-cell">
                        <button
                          type="button"
                          className="cr-history-open"
                          onClick={() => openHistory(record)}
                          aria-label={`打开 ${record.fileName} 的历史会话`}
                          title="打开历史会话"
                        >
                          <ChevronRight size={17} aria-hidden="true" />
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </ModalShell>
    </div>
  )
}

function RecentTaskRow({
  record,
  onOpen,
}: {
  record: SubmitRecord
  onOpen: (record: SubmitRecord) => void
}) {
  return (
    <div className="cr-recent-row">
      <button
        type="button"
        className="cr-recent-open"
        title="打开历史会话"
        onClick={() => onOpen(record)}
      >
        <FileIcon filename={record.fileName} size={28} />
        <span className="cr-recent-name">{record.fileName}</span>
        <span className="cr-recent-time">{formatWhen(record.createdAt)}</span>
        <span className="cr-status-submitted">已提交</span>
        <ChevronRight className="cr-recent-arrow" size={18} strokeWidth={1.7} aria-hidden="true" />
      </button>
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
