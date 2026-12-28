/**
 * 写作看板弹层 —— 新建 / 导入 / 重命名 / 删除。
 *
 * DOM 类名沿用 `personal.css`；数据操作全部走 `lib/articleStore`，
 * 成功后只通过回调通知上层刷新看板 / 打开文章。
 */

import { useEffect, useRef, useState } from 'react'
import type { MouseEvent, ReactNode } from 'react'
import { ENVELOPE_NAME_MAX } from '@/lib/workbenchEnvelope'
import { ApiError } from '../../api/client'
import {
  DEFAULT_TEMPLATE_ID,
  createArticle,
  deleteArticle,
  importMarkdown,
  renameArticle,
} from '../../lib/articleStore'
import { TEMPLATES } from '../../templates/templates'
import { FALLBACK_TITLE } from '../../lib/articleMeta'
import {
  FilePlus,
  PaperThumb,
  Pencil,
  Trash2,
  Upload,
  showToast,
} from './ui'

export type WritingModalState =
  | { kind: 'new' }
  | { kind: 'import' }
  | { kind: 'rename'; articleId: string; title: string }
  | { kind: 'delete'; articleId: string; title: string }

function errorMessage(error: unknown, fallback: string): string {
  if (error instanceof ApiError) return error.message
  return fallback
}

/** 弹层公共壳：遮罩点击关闭、Esc 关闭、挂载后聚焦首个输入框并全选。 */
function ModalShell({
  small,
  onClose,
  children,
}: {
  small?: boolean
  onClose: () => void
  children: ReactNode
}) {
  const ref = useRef<HTMLDivElement>(null)

  useEffect(() => {
    const root = ref.current
    const target = root?.querySelector<HTMLInputElement>('.input--block')
    target?.focus()
    target?.select?.()
  }, [])

  useEffect(() => {
    const handleKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.stopPropagation()
        onClose()
      }
    }
    document.addEventListener('keydown', handleKey)
    return () => document.removeEventListener('keydown', handleKey)
  }, [onClose])

  const handleMask = (event: MouseEvent<HTMLDivElement>) => {
    if (event.target === event.currentTarget) onClose()
  }

  return (
    <div className="modal-mask" data-mask onClick={handleMask} ref={ref}>
      <div className={small ? 'modal modal--sm' : 'modal'} role="dialog" aria-modal="true">
        {children}
      </div>
    </div>
  )
}

/* ── 新建 ─────────────────────────────────────────────── */

export function NewArticleModal({
  onClose,
  onCreated,
}: {
  onClose: () => void
  onCreated: (id: string) => void
}) {
  const [title, setTitle] = useState('')
  const [templateId, setTemplateId] = useState(DEFAULT_TEMPLATE_ID)
  const [busy, setBusy] = useState(false)

  const submit = async () => {
    if (busy) return
    setBusy(true)
    try {
      const meta = await createArticle(title.trim() || FALLBACK_TITLE, templateId)
      onCreated(meta.id)
    } catch (error) {
      showToast(errorMessage(error, '创建失败，请重试'))
      setBusy(false)
    }
  }

  return (
    <ModalShell small onClose={onClose}>
      <div className="modal-head">
        <span className="modal-ico">
          <FilePlus />
        </span>
        <div>
          <h2>新建文章</h2>
          <div className="sub">文章会创建一个独立工作区，正文与图片都保存在里面。</div>
        </div>
      </div>
      <div className="form-field">
        <label htmlFor="personal-new-title">标题</label>
        <input
          id="personal-new-title"
          className="input input--block"
          placeholder="未命名文章"
          value={title}
          maxLength={ENVELOPE_NAME_MAX}
          autoFocus
          onChange={(event) => setTitle(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === 'Enter') void submit()
          }}
        />
      </div>
      <div className="form-field">
        <label>样式模板</label>
        <div className="theme-pick">
          {TEMPLATES.slice(0, 8).map((tpl) => (
            <button
              type="button"
              key={tpl.id}
              className={tpl.id === templateId ? 'theme-opt active' : 'theme-opt'}
              onClick={() => setTemplateId(tpl.id)}
            >
              <PaperThumb tpl={tpl} title="标题" small />
              <span>{tpl.name}</span>
            </button>
          ))}
        </div>
        <div className="form-hint">进入写作后可随时在预览栏切换全部 {TEMPLATES.length} 套模板</div>
      </div>
      <div className="modal-acts">
        <button type="button" className="btn" onClick={onClose}>
          取消
        </button>
        <button type="button" className="btn btn-primary" disabled={busy} onClick={() => void submit()}>
          创建并开始写作
        </button>
      </div>
    </ModalShell>
  )
}

/* ── 导入 ─────────────────────────────────────────────── */

interface PendingImportFile {
  name: string
  size: string
  content: string
  checked: boolean
}

function readFileText(file: File): Promise<string> {
  return new Promise((resolve) => {
    const reader = new FileReader()
    reader.onload = () => resolve(typeof reader.result === 'string' ? reader.result : '')
    reader.onerror = () => resolve('')
    reader.readAsText(file)
  })
}

export function ImportModal({
  onClose,
  onImported,
}: {
  onClose: () => void
  onImported: () => void
}) {
  const [files, setFiles] = useState<PendingImportFile[]>([])
  const [busy, setBusy] = useState(false)

  const handleFiles = async (list: FileList | null) => {
    if (!list || list.length === 0) return
    const pending = Array.from(list).map((file) => ({
      file,
      name: file.name,
      size: `${(file.size / 1024).toFixed(1)} KB`,
    }))
    const next: PendingImportFile[] = []
    for (const item of pending) {
      next.push({
        name: item.name,
        size: item.size,
        content: await readFileText(item.file),
        checked: true,
      })
    }
    setFiles(next)
  }

  const checked = files.filter((file) => file.checked)

  const submit = async () => {
    if (busy || checked.length === 0) return
    setBusy(true)
    try {
      const result = await importMarkdown(checked.map((file) => ({ name: file.name, text: file.content })))
      const message =
        result.failed > 0
          ? `已导入 ${result.ok} 篇，${result.failed} 篇失败`
          : `已导入 ${result.ok} 篇`
      showToast(message)
      onImported()
    } catch (error) {
      showToast(errorMessage(error, '导入失败，请重试'))
      setBusy(false)
    }
  }

  return (
    <ModalShell onClose={onClose}>
      <div className="modal-head">
        <span className="modal-ico">
          <Upload />
        </span>
        <div>
          <h2>导入 Markdown</h2>
          <div className="sub">每个文件会生成一篇文章，标题取首个一级标题，没有则用文件名。</div>
        </div>
      </div>
      <label className="dropzone">
        <span className="dropzone__ico">
          <Upload />
        </span>
        <span>点击选择 .md / .txt 文件</span>
        <span className="muted">支持一次选择多个文件</span>
        <input
          type="file"
          accept=".md,.markdown,.txt"
          multiple
          hidden
          onChange={(event) => {
            void handleFiles(event.target.files)
            event.target.value = ''
          }}
        />
      </label>
      {files.length > 0 && (
        <div className="import-list">
          {files.map((file, index) => (
            <label className="import-file" key={`${file.name}-${index}`}>
              <input
                type="checkbox"
                checked={file.checked}
                onChange={(event) => {
                  const value = event.target.checked
                  setFiles((prev) =>
                    prev.map((item, i) => (i === index ? { ...item, checked: value } : item)),
                  )
                }}
              />
              <span className="grow">{file.name}</span>
              <span className="mono">{file.size}</span>
            </label>
          ))}
        </div>
      )}
      <div className="modal-acts">
        <button type="button" className="btn" onClick={onClose}>
          取消
        </button>
        <button
          type="button"
          className="btn btn-primary"
          disabled={busy || checked.length === 0}
          onClick={() => void submit()}
        >
          导入 {checked.length} 篇
        </button>
      </div>
    </ModalShell>
  )
}

/* ── 重命名 ───────────────────────────────────────────── */

export function RenameArticleModal({
  articleId,
  title,
  onClose,
  onRenamed,
}: {
  articleId: string
  title: string
  onClose: () => void
  onRenamed: () => void
}) {
  const [value, setValue] = useState(title)
  const [busy, setBusy] = useState(false)

  const submit = async () => {
    if (busy) return
    if (!value.trim()) {
      onClose()
      return
    }
    setBusy(true)
    try {
      await renameArticle(articleId, value)
      showToast('已重命名')
      onRenamed()
    } catch (error) {
      showToast(errorMessage(error, '重命名失败，请重试'))
      setBusy(false)
    }
  }

  return (
    <ModalShell small onClose={onClose}>
      <div className="modal-head">
        <span className="modal-ico">
          <Pencil />
        </span>
        <div>
          <h2>重命名文章</h2>
          <div className="sub">标题可包含任意标点；工作区名会自动净化同步。</div>
        </div>
      </div>
      <div className="form-field">
        <label htmlFor="personal-rename-title">标题</label>
        <input
          id="personal-rename-title"
          className="input input--block"
          value={value}
          maxLength={ENVELOPE_NAME_MAX}
          autoFocus
          onChange={(event) => setValue(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === 'Enter') void submit()
          }}
        />
      </div>
      <div className="modal-acts">
        <button type="button" className="btn" onClick={onClose}>
          取消
        </button>
        <button type="button" className="btn btn-primary" disabled={busy} onClick={() => void submit()}>
          保存
        </button>
      </div>
    </ModalShell>
  )
}

/* ── 删除 ─────────────────────────────────────────────── */

export function DeleteArticleModal({
  articleId,
  title,
  onClose,
  onDeleted,
}: {
  articleId: string
  title: string
  onClose: () => void
  onDeleted: () => void
}) {
  const [value, setValue] = useState('')
  const [busy, setBusy] = useState(false)

  const canDelete = value.trim() === title

  const submit = async () => {
    if (busy || !canDelete) return
    setBusy(true)
    try {
      const result = await deleteArticle(articleId)
      showToast(result.failedSessions > 0 ? '文章已删除，部分会话清理失败' : '已删除文章')
      onDeleted()
    } catch (error) {
      showToast(errorMessage(error, '删除失败，请重试'))
      setBusy(false)
    }
  }

  return (
    <ModalShell small onClose={onClose}>
      <div className="modal-head">
        <span className="modal-ico danger">
          <Trash2 />
        </span>
        <div>
          <h2>删除文章</h2>
          <div className="sub">
            将删除工作区 <span className="mono">{articleId}</span> 及其中的正文与图片，无法恢复。
          </div>
        </div>
      </div>
      <div className="danger-box">
        请输入文章标题 <b>{title}</b> 以确认删除。
      </div>
      <div className="form-field" style={{ marginTop: 13 }}>
        <input
          className="input input--block"
          placeholder="输入完整标题"
          value={value}
          autoFocus
          onChange={(event) => setValue(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === 'Enter') void submit()
          }}
        />
      </div>
      <div className="modal-acts">
        <button type="button" className="btn" onClick={onClose}>
          取消
        </button>
        <button
          type="button"
          className="btn btn-danger"
          disabled={busy || !canDelete}
          onClick={() => void submit()}
        >
          确认删除
        </button>
      </div>
    </ModalShell>
  )
}
