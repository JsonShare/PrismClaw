import { useCallback, useEffect, useMemo, useRef, useState, type DragEvent } from 'react'
import { FileText, Plus, X } from 'lucide-react'
import sendIcon from '@/images/other_icon/send.png'
import { submitHandoff } from '@/domains/handoff'
import { requestConversationOpen } from '@/domains/conversation-nav'
import { RECORD_EXPERT_ID, RECORD_SKILL } from '../data/expert'
import { SegGroup } from '../components/SegGroup'
import { buildRecordText } from '../lib/recordText'
import {
  ALLOWED_EXT,
  MAX_SIZE,
  MAX_TEXT_CHARS,
  MODE_OPTIONS,
  MATERIAL_OPTIONS,
  SORT_OPTIONS,
  TEXT_SOURCE_NAME,
  clearHistoryStorage,
  extOf,
  formatSize,
  formatWhen,
  makeSubmitRecord,
  readHistory,
  saveSubmitRecord,
} from '../lib/recordText'
import type { RecordForm, RecordMode, RecordNotice, SortOrder, SubmitRecord } from '../types/record'

/**
 * 智能病历页：只收集「预填参数 + 输入源」，经 handoff 交给核心建会话。
 *
 * 与 legal 合同审查同构（交接契约 §2 红线：不调 /api/sessions、不拼技能契约、
 * 不管流式）。参数只有 text 一条通道：`buildRecordText(form, source)` 组装纯文本，
 * 不新增 handoff 字段；文件不落盘（2026-12-04 故障教训），交核心上传到会话工作区。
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

type FileSource = { kind: 'file'; name: string; files: File[] }
type TextSource = { kind: 'text'; text: string }
type RecordSource = FileSource | TextSource

const BLOCK_REASON: Record<'file' | 'text', string> = {
  file: '请先上传病历资料',
  text: '请先粘贴要整理的报告文本',
}

export function RecordPage() {
  const [form, setForm] = useState<RecordForm>(() => ({
    mode: 'panorama',
    materials: [],
    sortOrder: 'desc',
    extra: '',
  }))
  const [sourceKind, setSourceKind] = useState<'file' | 'text'>('file')
  const [attachments, setAttachments] = useState<MedFile[]>([])
  const [pastedText, setPastedText] = useState('')
  const [notice, setNotice] = useState<RecordNotice | null>(null)
  const [history, setHistory] = useState<SubmitRecord[]>(() => readHistory())
  const [dragOver, setDragOver] = useState(false)

  const extraRef = useRef<HTMLTextAreaElement | null>(null)
  const pasteRef = useRef<HTMLTextAreaElement | null>(null)
  const fileInputRef = useRef<HTMLInputElement | null>(null)
  const mountedRef = useRef(true)

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
    }
  }, [])

  const patchForm = useCallback((patch: Partial<RecordForm>) => {
    setForm((prev) => ({ ...prev, ...patch }))
    setNotice(null)
  }, [])

  /* ── 输入源唯一真源：由当前 tab 与该 tab 内容派生，不存第二份状态 ── */

  const source = useMemo<RecordSource | null>(() => {
    if (sourceKind === 'file') {
      if (attachments.length === 0) return null
      return {
        kind: 'file',
        name: attachments.map((item) => item.name).join('、'),
        files: attachments.map((item) => item.file),
      }
    }
    if (!pastedText.trim()) return null
    return { kind: 'text', text: pastedText }
  }, [sourceKind, attachments, pastedText])

  const switchKind = useCallback((kind: 'file' | 'text') => {
    setSourceKind(kind)
    setNotice(null)
  }, [])

  /* ── 选择：只做本地校验，不落盘；上传由核心在会话工作区完成 ────── */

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
    setNotice(rejected ? { kind: 'err', message: rejected } : null)
  }, [])

  const openPicker = useCallback(() => fileInputRef.current?.click(), [])

  const handleRemoveFile = useCallback((id: string) => {
    setAttachments((prev) => prev.filter((item) => item.id !== id))
  }, [])

  /* ── 拖拽上传（composer 级 drop）：拖文件即切到文件通道 ───────── */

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
      if (files.length === 0) return
      setSourceKind('file')
      pickFiles(files)
    },
    [pickFiles],
  )

  /* ── 文本区自动增高 ───────────────────────────────────────── */

  const autoGrow = useCallback((el: HTMLTextAreaElement | null) => {
    if (!el) return
    const max = parseFloat(getComputedStyle(el).maxHeight) || 220
    el.style.height = 'auto'
    el.style.height = `${Math.min(el.scrollHeight, max)}px`
  }, [])

  useEffect(() => {
    autoGrow(extraRef.current)
  }, [form.extra, autoGrow])

  useEffect(() => {
    autoGrow(pasteRef.current)
  }, [pastedText, autoGrow])

  /* ── 提交前置条件的唯一判定源：按钮与守卫都读它 ─────────── */

  const sendBlockReason = source ? null : BLOCK_REASON[sourceKind]
  const canSubmit = sendBlockReason === null

  /* ── 提交：组装 → 交接 ───────────────────────────────────── */

  const handleSubmit = useCallback(() => {
    if (sendBlockReason) {
      setNotice({ kind: 'warn', message: `${sendBlockReason}，再发送` })
      return
    }
    const selected = source
    if (!selected) return
    const handoffFiles =
      selected.kind === 'file'
        ? selected.files
        : [new File([selected.text], TEXT_SOURCE_NAME, { type: 'text/markdown' })]
    const sourceName = selected.kind === 'file' ? selected.name : TEXT_SOURCE_NAME

    const result = submitHandoff({
      domainKey: 'medical',
      text: buildRecordText(form, { kind: selected.kind, name: sourceName }),
      files: handoffFiles,
      expertId: RECORD_EXPERT_ID,
      skillIds: [RECORD_SKILL],
      // 病历页是明确的执行意图：落地新任务页后直接发送，不再要求二次点击
      autoSend: true,
      onComplete: (completion) => {
        if (completion.status !== 'committed') return
        const next = saveSubmitRecord(
          makeSubmitRecord(form, sourceName, {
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
    // 资料是一次性的，清空；表单参数保留，便于连续整理
    setAttachments([])
    setPastedText('')
  }, [source, form, sendBlockReason])

  /* ── 本地提交记录：点击直接跳转对应历史会话 ───────────────── */

  const openHistory = useCallback((record: SubmitRecord) => {
    const accepted = requestConversationOpen({
      sessionId: record.sessionId,
      workspaceId: record.workspaceId,
    })
    if (!accepted) setNotice({ kind: 'err', message: '会话入口未就绪，请稍后再试。' })
  }, [])

  const clearHistory = useCallback(() => {
    clearHistoryStorage()
    setHistory([])
  }, [])

  return (
    <div className="med-page">
      <div className="med-stage">
        <header className="med-head">
          <h1 className="med-head__title">智能病历</h1>
        </header>

        {/* ── 预填参数：text 是唯一组装通道 ─────────────────── */}
        <section className="med-form" aria-label="整理要求">
          <div className="med-form__head">整理要求</div>

          <div className="med-form__row">
            <span className="med-form__label">整理形态</span>
            <SegGroup
              ariaLabel="整理形态"
              value={form.mode}
              options={MODE_OPTIONS}
              onChange={(mode: RecordMode) => patchForm({ mode })}
            />
          </div>

          <div className="med-form__row">
            <span className="med-form__label">资料类型</span>
            <div className="med-tags" role="group" aria-label="资料类型">
              {MATERIAL_OPTIONS.map((option) => {
                const active = form.materials.includes(option.value)
                return (
                  <button
                    key={option.value}
                    type="button"
                    className={active ? 'is-active' : ''}
                    aria-pressed={active}
                    title={active ? '取消选择' : '选择'}
                    onClick={() =>
                      patchForm({
                        materials: active
                          ? form.materials.filter((item) => item !== option.value)
                          : [...form.materials, option.value],
                      })
                    }
                  >
                    {option.label}
                  </button>
                )
              })}
              <span className="med-form__hint">
                不选则按{sourceKind === 'file' ? '附件' : '粘贴'}内容判断
              </span>
            </div>
          </div>

          {form.mode === 'timeline' && (
            <div className="med-form__row">
              <span className="med-form__label">时间排序</span>
              <SegGroup
                ariaLabel="时间排序"
                value={form.sortOrder}
                options={SORT_OPTIONS}
                onChange={(sortOrder: SortOrder) => patchForm({ sortOrder })}
              />
            </div>
          )}

          <div className="med-form__row med-form__row--col">
            <span className="med-form__label">补充信息</span>
            <textarea
              ref={extraRef}
              className="med-form__extra"
              value={form.extra}
              placeholder="补充性别、年龄、用药情况等资料里没有的信息，或额外整理要求"
              aria-label="补充信息"
              spellCheck={false}
              onChange={(event) => patchForm({ extra: event.target.value })}
            />
            <span className="med-form__hint">自由填写，原样交给专家；长资料请走上传 / 粘贴，需要文件时在此说明</span>
          </div>
        </section>

        {/* ── 输入源：文件 / 粘贴文本 双通道 ────────────────── */}
        <div
          className={`med-composer${dragOver ? ' is-drag' : ''}`}
          onDragEnter={handleDragEnter}
          onDragOver={handleDragOver}
          onDragLeave={handleDragLeave}
          onDrop={handleDrop}
        >
          <div className="med-tabs" role="tablist" aria-label="输入方式">
            <button
              type="button"
              role="tab"
              aria-selected={sourceKind === 'file'}
              className={sourceKind === 'file' ? 'is-active' : ''}
              onClick={() => switchKind('file')}
            >
              上传文件
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={sourceKind === 'text'}
              className={sourceKind === 'text' ? 'is-active' : ''}
              onClick={() => switchKind('text')}
            >
              粘贴文本
            </button>
          </div>

          {sourceKind === 'file' ? (
            <>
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
              <div className="med-drop-hint">
                拖入文件，或点击左下角 + 选择出院记录、化验单、影像、病理等资料
              </div>
            </>
          ) : (
            <div className="med-sheet">
              <textarea
                ref={pasteRef}
                className="med-sheet__text"
                value={pastedText}
                maxLength={MAX_TEXT_CHARS}
                placeholder="粘贴报告文本（出院记录、化验、影像或病理）"
                aria-label="病历资料文本"
                spellCheck={false}
                onChange={(event) => {
                  setPastedText(event.target.value)
                  setNotice(null)
                }}
              />
              <span className="med-sheet__count">{pastedText.length} / {MAX_TEXT_CHARS}</span>
            </div>
          )}

          <div className="med-composer__footer">
            <div className="med-composer__left">
              {sourceKind === 'file' && (
                <>
                  <button
                    type="button"
                    className="med-icon-btn"
                    title="上传文件"
                    aria-label="上传文件"
                    onClick={openPicker}
                  >
                    <Plus size={18} strokeWidth={2} />
                  </button>
                  <input
                    ref={fileInputRef}
                    type="file"
                    multiple
                    hidden
                    // 病历页以影像为主输入，核心预览链路已支持 webp
                    accept=".png,.jpg,.jpeg,.webp,.pdf,.doc,.docx,.txt,.xls,.xlsx"
                    onChange={(event) => {
                      pickFiles(Array.from(event.target.files ?? []))
                      event.target.value = ''
                    }}
                  />
                </>
              )}
            </div>

            <div className="med-composer__right">
              <button
                type="button"
                className="med-send"
                disabled={!canSubmit}
                title={sendBlockReason ?? '发送'}
                aria-label="发送"
                onClick={handleSubmit}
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
          <div className={`med-hint${notice.kind === 'err' ? ' is-err' : ''}`} role="status" aria-live="polite">
            {notice.message}
          </div>
        )}

        {history.length > 0 && (
          <section className="med-history" aria-label="提交记录">
            <div className="med-history__head">
              <span>提交记录</span>
              <button type="button" className="med-history__clear" onClick={clearHistory}>
                清空
              </button>
            </div>
            <div className="med-history__list">
              {history.map((record) => (
                <button
                  key={record.id}
                  type="button"
                  className="med-history__row"
                  title="打开对应会话"
                  onClick={() => openHistory(record)}
                >
                  <span className="med-history__mode">
                    {MODE_OPTIONS.find((option) => option.value === record.mode)?.label}
                  </span>
                  <span className="med-history__name">{record.fileName}</span>
                  <span className="med-history__time">{formatWhen(record.createdAt)}</span>
                </button>
              ))}
            </div>
          </section>
        )}
      </div>
    </div>
  )
}
