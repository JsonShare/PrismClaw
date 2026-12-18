import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import {
  Trash2,
  Plus,
  ChevronDown,
  LoaderCircle,
  X,
  ShieldOff,
  Pencil,
} from 'lucide-react'
import { FolderIcon, UploadIcon } from '../icons/SystemIcons'
import { PrimaryButton } from '../ui/PrimaryButton'
import { HairlineDivider } from '../ui/HairlineDivider'
import ConfirmModal from '../modals/ConfirmModal'
import { DEFAULT_WORKSPACE_ID, DEFAULT_WORKSPACE_NAME, type Workspace } from '../../types'

interface ServerWorkspaceManagerProps {
  workspaceId?: string
  workspaces?: Workspace[]
  isLoading?: boolean
  onSelectWorkspace?: (id: string) => void
  onCreateWorkspace?: (name: string) => Promise<void>
  onUploadFiles?: (files: File[]) => Promise<void>
  onRemoveWorkspace?: (id: string) => Promise<{ ok: boolean; failedSessions?: number }>
  /** 工作区改名（G1）；未传则不显示重命名入口（如定时任务页） */
  onRenameWorkspace?: (id: string, name: string) => Promise<void>
}

/** Read a dropped file/folder tree into a flat File[] list, attaching the
 *  original relative path (folder structure) onto each File as `relativePath`. */
async function filesFromDataTransfer(dt: DataTransfer): Promise<File[]> {
  const entries = Array.from(dt.items)
    .map((it) => (it as any).webkitGetAsEntry?.())
    .filter(Boolean)

  if (entries.length === 0) {
    return Array.from(dt.files)
  }

  const out: File[] = []
  const readEntry = async (entry: any): Promise<void> => {
    const full = (entry.fullPath || entry.name || '').replace(/^\/+/, '')
    if (entry.isFile) {
      const file: File = await new Promise((res, rej) => entry.file(res, rej))
      try {
        Object.defineProperty(file, 'relativePath', { value: full || file.name })
      } catch {
        /* ignore non-configurable */
      }
      out.push(file)
    } else if (entry.isDirectory) {
      const reader = entry.createReader()
      let batch: any[] = []
      await new Promise<void>((res, rej) => {
        const read = () =>
          reader.readEntries((es: any[]) => {
            if (es.length === 0) res()
            else {
              batch = batch.concat(es)
              read()
            }
          }, rej)
        read()
      })
      for (const child of batch) await readEntry(child)
    }
  }

  for (const e of entries) await readEntry(e)
  return out
}

/** 工作区名称校验（新建/重命名共用，与后端 PATCH/POST 校验同规则）；返回错误文案或 null。
 * 空白只收半角/全角空格，不收 \s 全集（换行/制表符会破坏排版）；两端正则逐字一致。 */
function validateWorkspaceName(name: string): string | null {
  const trimmed = name.trim()
  if (!trimmed) return '请输入工作区名称'
  if (trimmed.length > 64) return '名称过长（最多 64 字符）'
  if (!/^[\u4e00-\u9fa5a-zA-Z0-9 \u3000_-]+$/.test(trimmed)) return '名称仅支持中英文、数字、空格、_、-'
  return null
}

/** 工作区菜单条目（菜单式：默认无背景，active 靠左侧短竖线 + 文字加重，操作图标 hover 才显隐） */
function WorkspaceMenuItem({
  name,
  icon,
  isActive,
  showSync,
  showRename,
  showDelete,
  onSelect,
  onSync,
  onRename,
  onDelete,
  title,
}: {
  name: string
  icon: ReactNode
  isActive: boolean
  showSync?: boolean
  showRename?: boolean
  showDelete?: boolean
  onSelect: () => void
  onSync?: () => void
  onRename?: () => void
  onDelete?: () => void
  title?: string
}) {
  return (
    <div
      className={`group relative flex items-center gap-2.5 rounded-[var(--radius-md)] pl-3 pr-1.5 py-1.5 transition-colors ${
        isActive
          ? 'bg-[var(--c-surface-2)]/40'
          : 'hover:bg-[var(--c-surface-2)]/30'
      }`}
    >
      {/* active 左侧短竖线 */}
      {isActive && (
        <span className="absolute left-0.5 top-1/2 -translate-y-1/2 h-4 w-0.5 rounded-full bg-[var(--c-accent)]" />
      )}
      <button
        type="button"
        onClick={onSelect}
        title={title}
        className="flex min-w-0 flex-1 items-center gap-2.5 text-left cursor-pointer"
      >
        <span className="flex shrink-0 items-center justify-center">{icon}</span>
        <span
          className={`min-w-0 flex-1 truncate text-[length:var(--fs-sm)] ${
            isActive
              ? 'font-semibold text-[var(--c-text)]'
              : 'text-[var(--c-text-secondary)]'
          }`}
        >
          {name}
        </span>
      </button>
      {/* 操作图标：默认透明，整条 hover/group-hover 时显隐，避免常驻红图标带来的视觉噪音 */}
      <div className="flex shrink-0 items-center gap-0.5 opacity-0 transition-opacity group-hover:opacity-100">
        {showSync && onSync && (
          <button
            type="button"
            onClick={onSync}
            title="上传文件或文件夹"
            aria-label="上传文件或文件夹"
            className="btn btn-icon btn-ghost"
          >
            <UploadIcon size={14} />
          </button>
        )}
        {showRename && onRename && (
          <button
            type="button"
            onClick={onRename}
            title="重命名"
            aria-label="重命名"
            className="btn btn-icon btn-ghost"
          >
            <Pencil size={14} strokeWidth={1.8} />
          </button>
        )}
        {showDelete && onDelete && (
          <button
            type="button"
            onClick={onDelete}
            title="删除目录"
            aria-label="删除目录"
            className="btn btn-icon btn-ghost"
          >
            <Trash2 size={14} strokeWidth={1.8} />
          </button>
        )}
      </div>
    </div>
  )
}

export default function ServerWorkspaceManager({
  workspaceId,
  workspaces = [],
  isLoading = false,
  onSelectWorkspace,
  onCreateWorkspace,
  onUploadFiles,
  onRemoveWorkspace,
  onRenameWorkspace,
}: ServerWorkspaceManagerProps) {
  const [open, setOpen] = useState(false)
  const [mode, setMode] = useState<'menu' | 'create' | 'rename' | 'upload'>('menu')
  const [createName, setCreateName] = useState('')
  const [createError, setCreateError] = useState<string | null>(null)
  const [isCreating, setIsCreating] = useState(false)
  // 重命名（G1）：renameTarget 非空且 mode='rename' 时展示改名面板
  const [renameTarget, setRenameTarget] = useState<{ id: string; name: string } | null>(null)
  const [dragging, setDragging] = useState(false)
  // 删除二次确认（G2）：pendingDelete 非空即弹 ConfirmModal；删除无回收站，必须先确认
  const [pendingDelete, setPendingDelete] = useState<{ id: string; name: string } | null>(null)
  const [isDeleting, setIsDeleting] = useState(false)
  const [deleteError, setDeleteError] = useState<string | null>(null)
  // G3 规则 7：删除成功但部分会话清理失败（failed_sessions > 0）时不静默，
  // 菜单列表顶部常驻警告，直到菜单关闭。
  const [deleteWarning, setDeleteWarning] = useState<string | null>(null)
  const wrapperRef = useRef<HTMLDivElement>(null)
  const fileInputRef = useRef<HTMLInputElement>(null)
  const folderInputRef = useRef<HTMLInputElement>(null)

  const currentWorkspace = useMemo(
    () => workspaces.find((w) => w.id === workspaceId),
    [workspaces, workspaceId],
  )
  // 默认工作区是内置项：即使外部数据带回了 name='default' 也不显示原始 id
  const displayName = workspaceId === DEFAULT_WORKSPACE_ID
    ? DEFAULT_WORKSPACE_NAME
    : (currentWorkspace?.name || workspaceId || DEFAULT_WORKSPACE_NAME)

  // 确认弹层打开时暂停菜单的 outside-click / Escape 关闭：
  // ConfirmModal 是 fixed 定位非 portal，点击弹层会冒泡到 document 监听，
  // 不暂停会导致点弹层按钮时菜单先关、按钮失效；Escape 也应只关弹层不连带关菜单。
  const confirmOpen = pendingDelete !== null
  useEffect(() => {
    if (!open) return
    function onDocumentClick(event: MouseEvent) {
      if (confirmOpen) return
      const target = event.target
      if (!(target instanceof Node)) return
      if (wrapperRef.current && !wrapperRef.current.contains(target)) {
        closeAll()
      }
    }
    function onKey(event: KeyboardEvent) {
      if (confirmOpen) return
      if (event.key === 'Escape') closeAll()
    }
    document.addEventListener('mousedown', onDocumentClick)
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('mousedown', onDocumentClick)
      document.removeEventListener('keydown', onKey)
    }
  }, [open, confirmOpen])

  const closeAll = useCallback(() => {
    setOpen(false)
    setMode('menu')
    setCreateName('')
    setCreateError(null)
    setRenameTarget(null)
    setDeleteWarning(null)
  }, [])

  const handleSelect = useCallback((id: string) => {
    onSelectWorkspace?.(id)
    closeAll()
  }, [closeAll, onSelectWorkspace])

  const handleSync = useCallback((id: string) => {
    if (workspaceId !== id) {
      onSelectWorkspace?.(id)
    }
    setMode('upload')
  }, [workspaceId, onSelectWorkspace])

  // 点垃圾桶不再直接删除，只弹二次确认（删除无回收站，后端 rmtree 不可逆）
  const handleRemove = useCallback((id: string) => {
    const target = workspaces.find((w) => w.id === id)
    setDeleteError(null)
    setIsDeleting(false)
    setPendingDelete({ id, name: target?.name || id })
  }, [workspaces])

  const handleConfirmDelete = useCallback(async () => {
    if (!pendingDelete || isDeleting) return
    setIsDeleting(true)
    setDeleteError(null)
    try {
      const result = await onRemoveWorkspace?.(pendingDelete.id)
      if (result && result.ok === false) {
        // DELETE 200 但删除未完成（rmtree 全失败，目录与 meta 保留可重试）：
        // 与 G2 失败语义一致，弹层不关、错误复用 deleteError 通道可见
        setDeleteError('删除未完成，请重试')
        return
      }
      setPendingDelete(null)
      // G3 规则 7：部分会话清理失败不静默，警告保留至菜单关闭
      setDeleteWarning(result?.failedSessions ? '工作区已删除，但部分会话清理失败' : null)
    } catch (err) {
      // 失败不关闭弹层：错误留在弹层内可见（旧实现 catch{} 吞错，此处消灭）
      setDeleteError(err instanceof Error ? err.message : '删除失败')
    } finally {
      setIsDeleting(false)
    }
  }, [pendingDelete, isDeleting, onRemoveWorkspace])

  const handleCancelDelete = useCallback(() => {
    // 删除在途不响应取消：请求无法中止，关掉弹层会让失败错误无处可见
    if (isDeleting) return
    setPendingDelete(null)
    setDeleteError(null)
  }, [isDeleting])

  const handleCreate = useCallback(async () => {
    const trimmed = createName.trim()
    const invalid = validateWorkspaceName(createName)
    if (invalid) {
      setCreateError(invalid)
      return
    }

    setIsCreating(true)
    setCreateError(null)
    try {
      await onCreateWorkspace?.(trimmed)
      closeAll()
    } catch (err) {
      const msg = err instanceof Error ? err.message : '创建失败'
      setCreateError(msg)
    } finally {
      setIsCreating(false)
    }
  }, [createName, onCreateWorkspace, closeAll])

  // 进入改名面板：预填当前名称，校验/提交/失败展示与新建面板同模式
  const handleStartRename = useCallback((id: string) => {
    const target = workspaces.find((w) => w.id === id)
    setRenameTarget({ id, name: target?.name || id })
    setCreateName(target?.name || id)
    setCreateError(null)
    setMode('rename')
  }, [workspaces])

  const handleRename = useCallback(async () => {
    if (!renameTarget || isCreating) return
    const trimmed = createName.trim()
    const invalid = validateWorkspaceName(createName)
    if (invalid) {
      setCreateError(invalid)
      return
    }

    setIsCreating(true)
    setCreateError(null)
    try {
      await onRenameWorkspace?.(renameTarget.id, trimmed)
      closeAll()
    } catch (err) {
      // 失败留在面板内显示错误（复用 createError 模式），不关闭面板
      const msg = err instanceof Error ? err.message : '重命名失败'
      setCreateError(msg)
    } finally {
      setIsCreating(false)
    }
  }, [renameTarget, createName, isCreating, onRenameWorkspace, closeAll])

  const handleFilePick = useCallback((event: React.ChangeEvent<HTMLInputElement>) => {
    const files = Array.from(event.target.files ?? [])
    event.target.value = ''
    if (files.length === 0) return
    closeAll()
    void onUploadFiles?.(files)
  }, [closeAll, onUploadFiles])

  const handleFolderPick = useCallback((event: React.ChangeEvent<HTMLInputElement>) => {
    const files = Array.from(event.target.files ?? [])
    event.target.value = ''
    if (files.length === 0) return
    closeAll()
    void onUploadFiles?.(files)
  }, [closeAll, onUploadFiles])

  const handleDrop = useCallback(async (event: React.DragEvent<HTMLDivElement>) => {
    const dt = event.dataTransfer
    const files = await filesFromDataTransfer(dt)
    if (files.length === 0) return
    closeAll()
    void onUploadFiles?.(files)
  }, [closeAll, onUploadFiles])

  const nonDefaultWorkspaces = workspaces.filter((w) => w.id !== DEFAULT_WORKSPACE_ID)

  return (
    <>
    <div ref={wrapperRef} className="relative inline-flex">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className={`h-8 px-2 flex items-center gap-2 rounded-[var(--radius-control)] transition-colors cursor-pointer outline-none
                    hover:text-[var(--c-text)]
                    ${open ? 'text-[var(--c-text)]' : 'text-[var(--c-text-secondary)]'}`}
      >
        <FolderIcon size={14} />
        <span className="text-[length:var(--fs-sm)] font-medium truncate max-w-[180px]">{displayName}</span>
        <ChevronDown size={14} className={`shrink-0 transition-transform duration-200 ${open ? 'rotate-180' : ''}`} />
      </button>

      {open && (
        <div
          role="menu"
          className="overlay-panel absolute left-0 bottom-full mb-2 z-30 w-[280px]
                     rounded-[var(--radius-card)]
                     overflow-hidden flex flex-col animate-in fade-in slide-in-from-bottom-2 duration-200"
        >
          {mode === 'menu' && (
            <div className="p-2 max-h-[400px] overflow-y-auto">
              {/* G3 规则 7：删除完成但部分会话清理失败的警告（保留至菜单关闭） */}
              {deleteWarning && (
                <p className="mb-1.5 px-1 text-[length:var(--fs-sm)] text-[var(--c-warning)]">{deleteWarning}</p>
              )}
              {/* 工作区列表（菜单式：默认无背景，active 靠左侧短竖线 + 文字加重） */}
              <div className="space-y-0.5">
                {/* 默认工作区 */}
                <WorkspaceMenuItem
                  name={DEFAULT_WORKSPACE_NAME}
                  icon={<FolderIcon size={16} className="text-[var(--c-text-secondary)]/70" />}
                  isActive={workspaceId === DEFAULT_WORKSPACE_ID}
                  showSync={!!onUploadFiles}
                  onSelect={() => handleSelect(DEFAULT_WORKSPACE_ID)}
                  onSync={() => handleSync(DEFAULT_WORKSPACE_ID)}
                />
                {/* 其他工作区 */}
                {nonDefaultWorkspaces.map((w) => (
                  <WorkspaceMenuItem
                    key={w.id}
                    name={w.name || w.id}
                    title={w.name || w.id}
                    icon={
                      w.trusted === false ? (
                        <span title="不受信任">
                          <ShieldOff size={14} className="text-[var(--c-error)] shrink-0" />
                        </span>
                      ) : (
                        <FolderIcon size={16} className="text-[var(--c-text-secondary)]/70" />
                      )
                    }
                    isActive={w.id === workspaceId}
                    showSync={!!onUploadFiles}
                    showRename={!!onRenameWorkspace}
                    showDelete={!!onRemoveWorkspace}
                    onSelect={() => handleSelect(w.id)}
                    onSync={() => handleSync(w.id)}
                    onRename={() => handleStartRename(w.id)}
                    onDelete={() => handleRemove(w.id)}
                  />
                ))}
              </div>

              {!isLoading && nonDefaultWorkspaces.length === 0 && (
                <div className="px-3 py-2 text-[length:var(--fs-sm)] text-[var(--c-text-secondary)]/60 text-center">
                  暂无其他工作区
                </div>
              )}

              {isLoading && (
                <div className="px-3 py-2 flex items-center justify-center gap-2 text-[length:var(--fs-sm)] text-[var(--c-text-secondary)]/70">
                  <LoaderCircle size={14} className="animate-spin" />
                  加载工作区中...
                </div>
              )}

              {/* 新建工作目录 */}
              {onCreateWorkspace && (
                <>
                  <HairlineDivider className="mx-1 my-1.5" />
                  <button
                    type="button"
                    onClick={() => setMode('create')}
                    className="flex w-full items-center gap-2 rounded-[var(--radius-control)] px-3 py-2 text-[length:var(--fs-sm)] text-[var(--c-text-secondary)] transition-colors hover:bg-[var(--c-surface-2)]/40 hover:text-[var(--c-text)] cursor-pointer"
                  >
                    <Plus size={15} strokeWidth={1.8} />
                    <span>新建工作目录</span>
                  </button>
                </>
              )}
            </div>
          )}

          {mode === 'create' && (
            <div className="p-3">
              <span className="mb-3 block text-[length:var(--fs-sm)] font-medium text-[var(--c-text)]">新建工作区</span>

              <input
                type="text"
                value={createName}
                onChange={(e) => { setCreateName(e.target.value); setCreateError(null) }}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' && !isCreating) void handleCreate()
                }}
                placeholder="请输入工作区名称"
                autoFocus
                className="h-9 w-full rounded-[var(--radius-md)] bg-[var(--c-surface-2)]/40 px-3 text-[length:var(--fs-md)] text-[var(--c-text)] placeholder:text-[var(--c-text-secondary)]/60 outline-none transition-all focus:ring-1 focus:ring-[var(--c-accent)]"
              />

              {createError && (
                <p className="mt-2 text-[length:var(--fs-sm)] text-[var(--c-error)]">{createError}</p>
              )}

              <div className="mt-3 flex justify-end gap-2">
                <button
                  type="button"
                  onClick={() => { setMode('menu'); setCreateError(null); setCreateName('') }}
                  className="btn btn-sm btn-ghost"
                >
                  取消
                </button>
                {/* 主色实心按钮：颜色/禁用态由 .btn-primary 接管 */}
                <button
                  type="button"
                  onClick={() => void handleCreate()}
                  disabled={isCreating || !createName.trim()}
                  className="btn btn-sm btn-primary"
                >
                  {isCreating && <LoaderCircle size={12} className="animate-spin" />}
                  创建
                </button>
              </div>
            </div>
          )}

          {mode === 'rename' && renameTarget && (
            <div className="p-3">
              <span className="mb-3 block text-[length:var(--fs-sm)] font-medium text-[var(--c-text)]">重命名工作区</span>

              <input
                type="text"
                value={createName}
                onChange={(e) => { setCreateName(e.target.value); setCreateError(null) }}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' && !isCreating) void handleRename()
                }}
                placeholder="请输入工作区名称"
                autoFocus
                className="h-9 w-full rounded-[var(--radius-md)] bg-[var(--c-surface-2)]/40 px-3 text-[length:var(--fs-md)] text-[var(--c-text)] placeholder:text-[var(--c-text-secondary)]/60 outline-none transition-all focus:ring-1 focus:ring-[var(--c-accent)]"
              />

              {createError && (
                <p className="mt-2 text-[length:var(--fs-sm)] text-[var(--c-error)]">{createError}</p>
              )}

              <div className="mt-3 flex justify-end gap-2">
                <button
                  type="button"
                  onClick={() => { setMode('menu'); setCreateError(null); setCreateName(''); setRenameTarget(null) }}
                  className="btn btn-sm btn-ghost"
                >
                  取消
                </button>
                <button
                  type="button"
                  onClick={() => void handleRename()}
                  disabled={isCreating || !createName.trim()}
                  className="btn btn-sm btn-primary"
                >
                  {isCreating && <LoaderCircle size={12} className="animate-spin" />}
                  保存
                </button>
              </div>
            </div>
          )}

          {mode === 'upload' && (
            <div className="p-4">
              <div className="flex items-center justify-between mb-3">
                <span className="text-[length:var(--fs-sm)] font-semibold text-[var(--c-text)]">上传文件</span>
                <button
                  type="button"
                  onClick={() => setMode('menu')}
                  className="btn btn-icon btn-ghost"
                  title="返回"
                  aria-label="返回"
                >
                  <X size={14} className="text-[var(--c-text-secondary)]" />
                </button>
              </div>

              <div
                onDragOver={(e) => {
                  e.preventDefault()
                  setDragging(true)
                }}
                onDragLeave={(e) => {
                  e.preventDefault()
                  setDragging(false)
                }}
                onDrop={(e) => {
                  e.preventDefault()
                  setDragging(false)
                  void handleDrop(e)
                }}
                className={`mb-3 rounded-[var(--radius-card)] py-10 px-3 text-center transition-colors ${
                  dragging ? 'bg-[var(--c-surface-2)]/70' : ''
                }`}
              >
                <div className="text-[length:var(--fs-sm)] text-[var(--c-text-secondary)]/60 leading-relaxed">
                  支持上传文档、表格、图片等文件<br />
                  或将文件 / 文件夹拖拽到此处
                </div>
              </div>

              <input
                ref={fileInputRef}
                type="file"
                multiple
                onChange={handleFilePick}
                className="hidden"
              />

              <input
                ref={folderInputRef}
                type="file"
                multiple
                /* @ts-ignore: webkitdirectory is widely supported */
                webkitdirectory=""
                /* @ts-ignore */
                directory=""
                onChange={handleFolderPick}
                className="hidden"
              />

              <div className="flex items-center justify-center gap-3">
                <PrimaryButton
                  type="button"
                  onClick={() => folderInputRef.current?.click()}
                >
                  <UploadIcon size={15} className="text-[var(--c-btn-primary-fg)]" />
                  上传文件夹
                </PrimaryButton>

                <PrimaryButton
                  type="button"
                  onClick={() => fileInputRef.current?.click()}
                >
                  <UploadIcon size={15} className="text-[var(--c-btn-primary-fg)]" />
                  上传文件
                </PrimaryButton>
              </div>
            </div>
          )}
        </div>
      )}
    </div>

    {/* G2 删除二次确认：失败留在弹层内显示错误；删除在途禁用取消与确认防误触，
        确认按钮显示「删除中…」忙碌态 */}
    <ConfirmModal
      open={pendingDelete !== null}
      title="删除工作区？"
      message={`将永久删除工作区"${pendingDelete?.name ?? ''}"及其全部文件与该工作区的全部会话，且无法撤销。`}
      confirmLabel={isDeleting ? '删除中…' : '删除'}
      cancelLabel="取消"
      destructive
      confirmDisabled={isDeleting}
      cancelDisabled={isDeleting}
      error={deleteError}
      onConfirm={() => void handleConfirmDelete()}
      onCancel={handleCancelDelete}
    />
    </>
  )
}
