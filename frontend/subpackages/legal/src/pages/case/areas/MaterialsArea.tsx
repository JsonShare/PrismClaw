import { useEffect, useMemo, useState, type ReactNode } from 'react'
import {
  Check,
  ChevronRight,
  Eye,
  Folder,
  FolderPlus,
  FolderSearch,
  Move,
  Pencil,
  Plus,
  Upload,
} from 'lucide-react'
import FileIcon from '@/components/file/FileIcon'
import * as api from '../../../api/client'
import type {
  Corruptible,
  EvidenceKind,
  EvidencePoint,
  FileEntry,
  Issue,
  IssueStatus,
  Material,
  SearchMatch,
} from '../../../types/case'
import { useCaseUi, withWriteLock } from '../caseContext'
import {
  btn,
  btnGhost,
  btnPrimary,
  CaseModal,
  chipBase,
  formatDateDisplay,
  formatSize,
  input,
  muted,
  panel,
  panelTitle,
  rowShell,
} from '../ui'
import {
  cleanEntries,
  cleanEvidence,
  cleanMaterials,
  displayPath,
  importanceLabel,
  nextSequenceId,
  stanceLabel,
} from './materialHelpers'
import { EvidenceTab, GapTab, MatrixTab } from './MaterialEvidenceTabs'

/**
 * 材料区（v9.3 单页滚动，子 tab 收敛）：
 *   ① 文件管理器（目录树 + 文件表：新建/重命名/移动/导入/原文，目录权威在 fs）；
 *   ② 证据要点清单；③ 争点与证据；④ 矩阵；⑤ 缺口。
 */
export function MaterialsArea() {
  return (
    <div className="flex flex-col gap-7">
      <FileManagerSection />
      <EvidencePanel />
      <IssuesSection />
      <MatrixTab />
      <GapTab />
    </div>
  )
}

/* ── ② 证据要点清单（EvidenceTab 包面板壳） ─────────────────── */

function EvidencePanel() {
  const { detail } = useCaseUi()
  const count = detail.data.evidencePoints.filter((item) => !item.corrupt).length
  return (
    <section className={panel}>
      <div className={panelTitle}>
        <span>
          证据要点清单{' '}
          <span className="ml-1.5 rounded-[var(--radius-control)] bg-[var(--legal-surface-2)] px-2 py-0.5 text-[length:var(--fs-xs)] font-normal text-[var(--legal-text-2)]">
            {count}
          </span>
        </span>
      </div>
      <EvidenceTab />
    </section>
  )
}

/* ── ① 文件管理器：目录树（fs 权威）+ 文件表 ────────────────── */

interface TreeNode {
  path: string
  name: string
  children: TreeNode[]
}

/** 平铺目录清单（`a`、`a/b`…）→ 嵌套树（父目录先于子目录创建，任意顺序均正确）。 */
function buildTree(dirs: string[]): TreeNode[] {
  const roots: TreeNode[] = []
  for (const dir of dirs) {
    const parts = dir.split('/')
    let level = roots
    let acc = ''
    for (const part of parts) {
      acc = acc ? `${acc}/${part}` : part
      let node = level.find((item) => item.path === acc)
      if (!node) {
        node = { path: acc, name: part, children: [] }
        level.push(node)
      }
      level = node.children
    }
  }
  return roots
}

/** `materials/合同/x.pdf` → `合同`；根级文件 → `''`。 */
function dirOf(material: Material): string {
  const parts = material.path.split('/')
  return parts.length > 2 ? parts.slice(1, -1).join('/') : ''
}

function FileManagerSection() {
  const { caseId, detail, archived, applyDetail, toast } = useCaseUi()
  const data = detail.data
  const materials = cleanMaterials(data)
  const evidenceByMaterial = new Map<string, string[]>()
  for (const point of cleanEvidence(data)) {
    if (!point.materialId) continue
    const list = evidenceByMaterial.get(point.materialId) ?? []
    list.push(point.id)
    evidenceByMaterial.set(point.materialId, list)
  }

  const [dirs, setDirs] = useState<string[]>([])
  const [selectedDir, setSelectedDir] = useState('')
  const [openDirs, setOpenDirs] = useState<Set<string>>(() => new Set())
  const [dirsLoaded, setDirsLoaded] = useState(false)
  const [renamingFile, setRenamingFile] = useState<string | null>(null)
  const [fileRenameValue, setFileRenameValue] = useState('')
  const [renamingDir, setRenamingDir] = useState<string | null>(null)
  const [dirRenameValue, setDirRenameValue] = useState('')
  const [creatingDirParent, setCreatingDirParent] = useState<string | null>(null)
  const [movingId, setMovingId] = useState<string | null>(null)
  const [importing, setImporting] = useState(false)
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [repoint, setRepoint] = useState<string | null>(null)
  const [dragId, setDragId] = useState<string | null>(null)
  const [dragOverDir, setDragOverDir] = useState<string | null>(null)

  /* 目录清单加载（fs 权威）；首次加载默认全展开 */
  useEffect(() => {
    let alive = true
    api
      .fetchMaterialDirs(caseId)
      .then((next) => {
        if (!alive) return
        setDirs(next)
        setOpenDirs((prev) => (prev.size === 0 ? new Set(next) : prev))
        setDirsLoaded(true)
      })
      .catch(() => {
        if (alive) setDirsLoaded(true)
      })
    return () => {
      alive = false
    }
  }, [caseId])

  const refreshDirs = async () => {
    try {
      setDirs(await api.fetchMaterialDirs(caseId))
    } catch {
      // 清单刷新失败不打断主流程（下一次操作会再拉）
    }
  }

  const tree = useMemo(() => buildTree(dirs), [dirs])

  /** 仅 duplicate 有真实语义（影响 AI 输入与证据编号）；organized/pending 是纯手工标记，不展示。 */
  const statusPlain = (item: Material) => (item.status === 'duplicate' ? '重复' : '')

  /** PATCH materials 整体替换的通用包装（写锁内按最新 detail 构建）。 */
  const commitFileRename = async (material: Material) => {
    const name = fileRenameValue.trim()
    if (!name) {
      toast('名称不能为空', 'err')
      return
    }
    try {
      applyDetail(await withWriteLock(() => api.renameMaterial(caseId, material.id, name)))
      setRenamingFile(null)
      toast(`已重命名为「${name}」`)
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err')
    }
  }

  const commitDirRename = async (path: string) => {
    const name = dirRenameValue.trim()
    if (!name) {
      toast('名称不能为空', 'err')
      return
    }
    const parent = path.includes('/') ? path.slice(0, path.lastIndexOf('/')) : ''
    const newPath = parent ? `${parent}/${name}` : name
    try {
      const next = await withWriteLock(() => api.renameMaterialDir(caseId, path, name))
      setDirs(next)
      // 当前选中目录在被改名目录之下 → 前缀同步，避免选中态指向不存在的路径
      setSelectedDir((prev) =>
        prev === path ? newPath : prev.startsWith(`${path}/`) ? newPath + prev.slice(path.length) : prev,
      )
      setOpenDirs((prev) => {
        const merged = new Set<string>()
        for (const item of prev) {
          merged.add(item === path ? newPath : item.startsWith(`${path}/`) ? newPath + item.slice(path.length) : item)
        }
        return merged
      })
      setRenamingDir(null)
      toast(`目录已重命名为「${name}」`)
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err')
    }
  }

  const moveFile = async (materialId: string, dir: string) => {
    try {
      applyDetail(await withWriteLock(() => api.moveMaterial(caseId, materialId, dir)))
      setMovingId(null)
      setDragId(null)
      setDragOverDir(null)
      // 移动后跳到目标目录，文件不会从视野里「消失」
      setSelectedDir(dir)
      void refreshDirs()
      toast('已移动到「' + (dir || '全部材料') + '」')
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err')
      setDragId(null)
      setDragOverDir(null)
    }
  }

  const toggleOpen = (path: string) =>
    setOpenDirs((prev) => {
      const next = new Set(prev)
      if (next.has(path)) next.delete(path)
      else next.add(path)
      return next
    })

  /** 文件行：彩色类型图标 + 纯文件名 + 状态/证据/元信息，参考咨询页右侧栏。 */
  const renderFileRow = (item: Material): ReactNode => {
    const missing = item.file && !item.file.exists
    const evIds = evidenceByMaterial.get(item.id) ?? []
    const isRenaming = renamingFile === item.id
    const fileName = item.path.split('/').pop() ?? item.id
    return (
      <div
        key={item.id}
        role="treeitem"
        aria-selected={selectedId === item.id}
        data-file-row={item.id}
        draggable={!archived && !isRenaming}
        onDragStart={(event) => {
          if ((event.target as HTMLElement).closest('button,input,a')) {
            event.preventDefault()
            return
          }
          setDragId(item.id)
          event.dataTransfer.effectAllowed = 'move'
          event.dataTransfer.setData('text/plain', item.id)
        }}
        onDragEnd={() => {
          setDragId(null)
          setDragOverDir(null)
        }}
        onClick={() => setSelectedId(item.id)}
        className={`group -mx-2 flex min-h-9 items-center gap-2 rounded-[var(--radius-control)] px-2 py-1 text-[length:var(--fs-sm)] cursor-pointer ${
          selectedId === item.id
            ? 'bg-[var(--legal-accent-soft)]'
            : 'hover:bg-[var(--legal-btn-hover)]'
        }`}
      >
        {/* 与目录行 chevron（w-4）等宽占位：让同层文件/文件夹图标对齐 */}
        <span className="w-4 shrink-0" aria-hidden="true" />
        <FileIcon filename={fileName} size={18} className="shrink-0" />
        {isRenaming ? (
          <span className="flex min-w-0 grow items-center gap-1">
            <input
              autoFocus
              value={fileRenameValue}
              onChange={(event) => setFileRenameValue(event.target.value)}
              onClick={(event) => event.stopPropagation()}
              onKeyDown={(event) => {
                if (event.key === 'Enter') {
                  event.preventDefault()
                  void commitFileRename(item)
                } else if (event.key === 'Escape') {
                  event.preventDefault()
                  setRenamingFile(null)
                }
              }}
              aria-label="文件新名称"
              className="h-7 min-w-0 grow rounded border border-[var(--legal-accent)] bg-[var(--legal-surface)] px-2 text-[length:var(--fs-sm)] text-[var(--legal-text)] outline-none"
            />
            <button
              type="button"
              aria-label="确认文件名"
              className="grid h-7 w-7 shrink-0 place-items-center rounded text-[var(--legal-text-2)] hover:bg-[var(--legal-btn-hover)]"
              onClick={(event) => {
                event.stopPropagation()
                void commitFileRename(item)
              }}
            >
              <Check size={13} />
            </button>
          </span>
        ) : (
          <span className="min-w-0 grow">
            <span className="block truncate text-[var(--legal-text)]">{fileName}</span>
            {missing ? (
              <span className="block text-[length:var(--fs-xs)] text-[var(--legal-danger)]">
                文件缺失
                {!archived && (
                  <button
                    type="button"
                    className="ml-1 underline underline-offset-2"
                    onClick={(event) => {
                      event.stopPropagation()
                      setRepoint(item.id)
                    }}
                  >
                    重新指向
                  </button>
                )}
              </span>
            ) : (
              <span className="block truncate text-[length:var(--fs-xs)] text-[var(--legal-text-3)]">
                {statusPlain(item) && <span>{statusPlain(item)}</span>}
                {evIds.length > 0 && <span> · 证据 {evIds.join('、')}</span>}
                {item.file?.size != null && <span> · {formatSize(item.file.size)}</span>}
                {item.file?.mtime && <span> · {formatDateDisplay(item.file.mtime)}</span>}
              </span>
            )}
          </span>
        )}
        {!archived && (
          <span className="flex shrink-0 items-center gap-0.5 opacity-0 transition-opacity group-hover:opacity-100 group-focus-within:opacity-100">
            <button
              type="button"
              aria-label={`重命名 ${displayPath(item.path)}`}
              title="重命名文件"
              className="grid h-7 w-7 place-items-center rounded text-[var(--legal-text-3)] hover:bg-[var(--legal-btn-hover)] hover:text-[var(--legal-text)]"
              onClick={(event) => {
                event.stopPropagation()
                setFileRenameValue(item.path.split('/').pop() ?? item.id)
                setRenamingFile(item.id)
              }}
            >
              <Pencil size={14} />
            </button>
            <button
              type="button"
              aria-label={`移动 ${displayPath(item.path)}`}
              title="移动到目录"
              className="grid h-7 w-7 place-items-center rounded text-[var(--legal-text-3)] hover:bg-[var(--legal-btn-hover)] hover:text-[var(--legal-text)]"
              onClick={(event) => {
                event.stopPropagation()
                setMovingId(item.id)
              }}
            >
              <Move size={14} />
            </button>
          </span>
        )}
      </div>
    )
  }

  /** 统一树节点：目录行 + 其直属文件 + 递归子目录（每层一条竖向导引线）。 */
  const renderDirNode = (node: TreeNode, isRoot = false): ReactNode => {
    const path = node.path
    const open = isRoot || openDirs.has(path)
    const selected = selectedDir === path
    const childDirs = node.children
    const files = materials.filter((item) => dirOf(item) === path)
    const hasChildren = childDirs.length > 0 || files.length > 0
    const isRenaming = !isRoot && renamingDir === path
    const dropKey = path || '@root'
    return (
      <div key={dropKey} data-dir-node={dropKey}>
        <div
          role="treeitem"
          aria-selected={selected}
          aria-expanded={hasChildren ? open : undefined}
          className={`group -mx-2 flex h-9 items-center gap-2 rounded-[var(--radius-control)] px-2 text-[length:var(--fs-sm)] cursor-pointer ${
            selected
              ? 'bg-[var(--legal-accent-soft)] text-[var(--legal-accent)]'
              : 'text-[var(--legal-text-2)] hover:bg-[var(--legal-btn-hover)]'
          } ${dragOverDir === dropKey ? 'ring-1 ring-[var(--legal-accent)]' : ''}`}
          onClick={() => {
            setSelectedDir(path)
            if (!isRoot && hasChildren) toggleOpen(path)
          }}
          onDragOver={(event) => {
            if (!dragId) return
            event.preventDefault()
            setDragOverDir(dropKey)
          }}
          onDragLeave={() => setDragOverDir((prev) => (prev === dropKey ? null : prev))}
          onDrop={(event) => {
            event.preventDefault()
            if (dragId) void moveFile(dragId, path)
          }}
        >
          {hasChildren ? (
            <button
              type="button"
              aria-label="展开/收起"
              className="grid h-4 w-4 shrink-0 place-items-center rounded hover:bg-[var(--legal-btn-hover)]"
              onClick={(event) => {
                event.stopPropagation()
                if (!isRoot) toggleOpen(path)
              }}
            >
              <ChevronRight
                size={14}
                className={`transition-transform ${open ? 'rotate-90' : ''}`}
                aria-hidden="true"
              />
            </button>
          ) : (
            <span className="w-4 shrink-0" />
          )}
          <Folder size={17} className="shrink-0" aria-hidden="true" />
          {isRenaming ? (
            <input
              autoFocus
              value={dirRenameValue}
              onChange={(event) => setDirRenameValue(event.target.value)}
              onClick={(event) => event.stopPropagation()}
              onKeyDown={(event) => {
                if (event.key === 'Enter') {
                  event.preventDefault()
                  void commitDirRename(node.path)
                } else if (event.key === 'Escape') {
                  event.preventDefault()
                  setRenamingDir(null)
                }
              }}
              aria-label="文件夹新名称"
              className="h-7 min-w-0 grow rounded border border-[var(--legal-accent)] bg-[var(--legal-surface)] px-2 text-[length:var(--fs-sm)] text-[var(--legal-text)] outline-none"
            />
          ) : (
            <span className="min-w-0 grow truncate">{node.name}</span>
          )}
          {!archived && !isRenaming && (
            <span className="flex shrink-0 items-center opacity-0 transition-opacity group-hover:opacity-100 group-focus-within:opacity-100">
              <button
                type="button"
                aria-label={`在 ${node.name} 新建子文件夹`}
                title="新建子文件夹"
                className="grid h-6 w-6 place-items-center rounded text-[var(--legal-text-3)] hover:bg-[var(--legal-btn-hover)] hover:text-[var(--legal-text)]"
                onClick={(event) => {
                  event.stopPropagation()
                  setCreatingDirParent(path)
                }}
              >
                <FolderPlus size={14} />
              </button>
              {!isRoot && (
                <button
                  type="button"
                  aria-label={`重命名文件夹 ${node.name}`}
                  title="重命名文件夹"
                  className="grid h-6 w-6 place-items-center rounded text-[var(--legal-text-3)] hover:bg-[var(--legal-btn-hover)] hover:text-[var(--legal-text)]"
                  onClick={(event) => {
                    event.stopPropagation()
                    setDirRenameValue(node.name)
                    setRenamingDir(node.path)
                  }}
                >
                  <Pencil size={14} />
                </button>
              )}
            </span>
          )}
        </div>
        {open && hasChildren && (
          <div className="relative pl-7">
            <span
              aria-hidden
              className="pointer-events-none absolute bottom-1 left-3 top-1 w-px bg-[var(--legal-line)]"
            />
            <div className="space-y-0.5">
              {files.map((item) => renderFileRow(item))}
              {childDirs.map((child) => renderDirNode(child))}
            </div>
          </div>
        )}
      </div>
    )
  }

  const selectedMaterial = selectedId ? materials.find((m) => m.id === selectedId) : null
  const repointMaterial = repoint ? materials.find((m) => m.id === repoint) : null

  return (
    <section className={panel}>
      <div className={panelTitle}>
        <span>
          案件材料{' '}
          <span className="ml-1.5 rounded-[var(--radius-control)] bg-[var(--legal-surface-2)] px-2 py-0.5 text-[length:var(--fs-xs)] font-normal text-[var(--legal-text-2)]">
            {materials.length}
          </span>
        </span>
        <span className="ml-auto flex gap-2">
          <button
            type="button"
            className={btn}
            disabled={archived}
            onClick={() => setCreatingDirParent(selectedDir)}
          >
            <span className="flex items-center gap-1.5">
              <FolderPlus size={14} aria-hidden="true" /> 新建文件夹
            </span>
          </button>
          <button
            type="button"
            className={btnPrimary}
            disabled={archived}
            onClick={() => setImporting(true)}
          >
            <span className="flex items-center gap-1.5">
              <Upload size={14} aria-hidden="true" /> 导入文件
            </span>
          </button>
        </span>
      </div>

      <div
        role="tree"
        aria-label="材料目录"
        data-file-table
        className="-mx-2 rounded-[var(--radius-control)] bg-[var(--legal-surface-2)] p-2"
      >
        {renderDirNode({ path: '', name: '全部材料', children: tree }, true)}
        {dirsLoaded && tree.length === 0 && materials.length === 0 && (
          <div className="flex flex-col items-center gap-2 py-10 text-center text-[var(--legal-text-3)]">
            <Folder size={26} className="opacity-40" aria-hidden="true" />
            <span>暂无材料</span>
            <span className="text-[length:var(--fs-xs)]">点右上角「导入文件」上传材料</span>
          </div>
        )}
      </div>

      {creatingDirParent !== null && (
        <NewDirModal
          parent={creatingDirParent}
          onClose={() => setCreatingDirParent(null)}
          onCreated={async (path) => {
            await refreshDirs()
            // 创建后选中新目录（树与右侧空态联动，与原型语义一致）
            setSelectedDir(path)
          }}
        />
      )}
      {movingId && (
        <MoveFileModal
          materialId={movingId}
          dirs={dirs}
          defaultDir={selectedDir}
          onClose={() => setMovingId(null)}
          onMoved={(target) => {
            // 与拖拽落点同语义：移动后跳到目标目录，文件不从视野里「消失」
            setSelectedDir(target)
            void refreshDirs()
          }}
        />
      )}
      {importing && (
        <ImportFilesModal
          defaultDir={selectedDir}
          onClose={() => setImporting(false)}
          onImported={refreshDirs}
        />
      )}
      {selectedMaterial && (
        <MaterialDetailModal material={selectedMaterial} onClose={() => setSelectedId(null)} />
      )}
      {repointMaterial && (
        <RepointModal
          material={repointMaterial}
          onClose={() => setRepoint(null)}
          onSaved={() => {
            setRepoint(null)
            toast('资料路径已更新')
          }}
        />
      )}
    </section>
  )
}

/* ── 新建文件夹（父目录固定，位置文案明示） ─────────────────── */

function NewDirModal({
  parent,
  onClose,
  onCreated,
}: {
  parent: string
  onClose: () => void
  onCreated: (path: string) => Promise<void>
}) {
  const { caseId, toast } = useCaseUi()
  const [name, setName] = useState('')
  const [busy, setBusy] = useState(false)

  const submit = async () => {
    const value = name.trim()
    if (!value) {
      toast('请输入文件夹名称', 'err')
      return
    }
    setBusy(true)
    try {
      const path = parent ? `${parent}/${value}` : value
      await withWriteLock(() => api.createMaterialDir(caseId, path))
      await onCreated(path)
      toast(`文件夹「${value}」已创建`)
      onClose()
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err')
    } finally {
      setBusy(false)
    }
  }

  return (
    <CaseModal title="新建文件夹" sub="用于材料分类归档" onClose={onClose} maxWidth={440}>
      <div className="flex flex-col gap-3">
        <label className="flex flex-col gap-1">
          <span className="text-[length:var(--fs-sm)] text-[var(--legal-text-2)]">文件夹名称</span>
          <input
            value={name}
            onChange={(event) => setName(event.target.value)}
            placeholder="例如：庭审材料"
            maxLength={60}
            className={input}
            autoFocus
          />
        </label>
        <p className="text-[length:var(--fs-xs)] text-[var(--legal-text-3)]">
          位置：全部材料{parent ? ` / ${parent.replace(/\//g, ' / ')}` : ''}
        </p>
        <div className="flex justify-end gap-2">
          <button type="button" className={btn} onClick={onClose} disabled={busy}>
            取消
          </button>
          <button
            type="button"
            className={btnPrimary}
            onClick={() => void submit()}
            disabled={busy || !name.trim()}
          >
            {busy ? '创建中…' : '创建'}
          </button>
        </div>
      </div>
    </CaseModal>
  )
}

/* ── 移动文件（等价于拖拽的可访问路径） ─────────────────────── */

function MoveFileModal({
  materialId,
  dirs,
  defaultDir,
  onClose,
  onMoved,
}: {
  materialId: string
  dirs: string[]
  defaultDir: string
  onClose: () => void
  onMoved: (targetDir: string) => void
}) {
  const { caseId, detail, applyDetail, toast } = useCaseUi()
  const material = detail.data.materials.find((item) => !item.corrupt && item.id === materialId)
  const currentDir = material ? dirOf(material) : ''
  const [target, setTarget] = useState(defaultDir)
  const [busy, setBusy] = useState(false)

  const submit = async () => {
    if (target === currentDir) {
      toast(`文件已在「${target || '全部材料'}」，未移动`)
      onClose()
      return
    }
    setBusy(true)
    try {
      applyDetail(await withWriteLock(() => api.moveMaterial(caseId, materialId, target)))
      onMoved(target)
      toast(`已移动到「${target || '全部材料'}」`)
      onClose()
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err')
    } finally {
      setBusy(false)
    }
  }

  return (
    <CaseModal title="移动文件" sub="调整文件所在目录（物理移动并同步登记路径）" onClose={onClose} maxWidth={440}>
      <div className="flex flex-col gap-3">
        <label className="flex flex-col gap-1">
          <span className="text-[length:var(--fs-sm)] text-[var(--legal-text-2)]">目标目录</span>
          <select
            value={target}
            onChange={(event) => setTarget(event.target.value)}
            aria-label="目标目录"
            className={input}
          >
            <option value="">全部材料（根目录）</option>
            {dirs.map((dir) => (
              <option key={dir} value={dir}>
                {dir}
              </option>
            ))}
          </select>
        </label>
        <div className="flex justify-end gap-2">
          <button type="button" className={btn} onClick={onClose} disabled={busy}>
            取消
          </button>
          <button
            type="button"
            className={btnPrimary}
            onClick={() => void submit()}
            disabled={busy || target === currentDir}
          >
            {busy ? '移动中…' : '确认移动'}
          </button>
        </div>
      </div>
    </CaseModal>
  )
}

/* ── 增量导入（upload_project + reconcile；支持多次续传语义） ── */

function ImportFilesModal({
  defaultDir,
  onClose,
  onImported,
}: {
  defaultDir: string
  onClose: () => void
  onImported: () => Promise<void>
}) {
  const { caseId, applyDetail, toast } = useCaseUi()
  const [files, setFiles] = useState<File[]>([])
  const [dir, setDir] = useState(defaultDir)
  const [dirs, setDirs] = useState<string[]>([])
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    let alive = true
    api
      .fetchMaterialDirs(caseId)
      .then((next) => {
        if (alive) setDirs(next)
      })
      .catch(() => undefined)
    return () => {
      alive = false
    }
  }, [caseId])

  const submit = async () => {
    if (!files.length) {
      toast('请先选择文件', 'err')
      return
    }
    setBusy(true)
    try {
      const result = await withWriteLock(async () => {
        const targetPath = dir ? `materials/${dir}` : 'materials'
        const uploaded = await api.uploadProject(
          caseId,
          targetPath,
          files.map((file) => ({ file, relativeName: file.name })),
        )
        await api.reconcileCase(caseId, {
          uploaded: uploaded.files.map((item) => ({
            path: item.path,
            originalName: item.original_name,
          })),
          skipped: uploaded.skipped.map((item) => ({ name: item.name, code: item.code })),
        })
        // reconcile 只回 materials 子集，整案回填走一次 GET（与详情同形状）
        applyDetail(await api.fetchCase(caseId))
        return uploaded
      })
      const okCount = result.files.length
      const skipCount = result.skipped.length
      await onImported()
      toast(
        skipCount > 0
          ? `已导入 ${okCount} 份，跳过 ${skipCount} 份（类型/命名不合规）`
          : `已导入 ${okCount} 份新材料`,
      )
      onClose()
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err')
    } finally {
      setBusy(false)
    }
  }

  return (
    <CaseModal
      title="导入文件"
      sub="上传到工作区 materials/ 并对账登记（支持多次增量导入；同名文件将生成副本如实展示）"
      onClose={onClose}
    >
      <div className="flex flex-col gap-3">
        <label className="flex flex-col gap-1">
          <span className="text-[length:var(--fs-sm)] text-[var(--legal-text-2)]">选择文件（可多选）</span>
          <input
            type="file"
            multiple
            onChange={(event) => setFiles(Array.from(event.target.files ?? []))}
            className="text-[length:var(--fs-sm)] text-[var(--legal-text-2)] file:mr-3 file:cursor-pointer file:rounded-[var(--radius-control)] file:bg-[var(--legal-surface-2)] file:px-3 file:py-1.5 file:text-[length:var(--fs-sm)]"
          />
        </label>
        <label className="flex flex-col gap-1">
          <span className="text-[length:var(--fs-sm)] text-[var(--legal-text-2)]">导入到目录</span>
          <select
            value={dir}
            onChange={(event) => setDir(event.target.value)}
            aria-label="导入到目录"
            className={input}
          >
            <option value="">全部材料（根目录）</option>
            {dirs.map((item) => (
              <option key={item} value={item}>
                {item}
              </option>
            ))}
          </select>
        </label>
        {files.length > 0 && (
          <ul className="flex max-h-40 flex-col gap-1 overflow-y-auto rounded-[var(--radius-control)] bg-[var(--legal-surface-2)] p-2">
            {files.map((file) => (
              <li
                key={`${file.name}-${file.size}`}
                className="flex items-center justify-between gap-2 text-[length:var(--fs-xs)]"
              >
                <span className="min-w-0 truncate text-[var(--legal-text)]">{file.name}</span>
                <span className="mono shrink-0 text-[var(--legal-text-3)]">
                  {formatSize(file.size)}
                </span>
              </li>
            ))}
          </ul>
        )}
        <div className="flex justify-end gap-2">
          <button type="button" className={btn} onClick={onClose} disabled={busy}>
            取消
          </button>
          <button
            type="button"
            className={btnPrimary}
            onClick={() => void submit()}
            disabled={busy || files.length === 0}
          >
            {busy ? '导入中…' : '开始导入'}
          </button>
        </div>
      </div>
    </CaseModal>
  )
}

/* ── ③ 争点与证据（原 issues 区并入） ────── */

const ISSUE_STATUS_OPTIONS: IssueStatus[] = ['待梳理', '已梳理', '缺口待补']

function IssuesSection() {
  const { detail, archived } = useCaseUi()
  const issues = cleanEntries(detail.data.issues)
  const [creating, setCreating] = useState(false)
  const [editing, setEditing] = useState<Issue | null>(null)

  return (
    <section className={panel}>
      <div className={panelTitle}>
        <span>争点与证据</span>
        <span className="ml-auto flex gap-2">
          <button
            type="button"
            className={btn}
            disabled={archived}
            onClick={() => setCreating(true)}
          >
            <span className="flex items-center gap-1.5">
              <Plus size={14} aria-hidden="true" /> 新建争点
            </span>
          </button>
        </span>
      </div>
      {issues.length === 0 ? (
        <p className={muted}>暂无争点</p>
      ) : (
        <ul className="flex flex-col gap-3">
          {issues.map((issue) => (
            <li
              key={issue.id}
              className={`${rowShell} flex items-start gap-2 py-1.5`}
            >
              <span className={`${muted} mono shrink-0`}>{issue.id}</span>
              <div className="min-w-0 grow">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-medium text-[var(--legal-text)]">{issue.title}</span>
                  <span
                    className={`${chipBase} ${
                      issue.status === '缺口待补'
                        ? 'bg-[var(--legal-warn-bg)] text-[var(--legal-warn-text)]'
                        : issue.status === '已梳理'
                          ? 'bg-[var(--legal-success-soft)] text-[var(--legal-success)]'
                          : 'bg-[var(--legal-surface-2)] text-[var(--legal-text-2)]'
                    }`}
                  >
                    {issue.status}
                  </span>
                  {!archived && (
                    <button
                      type="button"
                      className={`${btnGhost} ml-auto`}
                      onClick={() => setEditing(issue)}
                    >
                      编辑
                    </button>
                  )}
                </div>
                <p className="mt-1 text-[length:var(--fs-xs)] text-[var(--legal-text-2)]">
                  我方：{issue.claimantView || '—'}
                </p>
                <p className="text-[length:var(--fs-xs)] text-[var(--legal-text-2)]">
                  对方：{issue.opponentView || '—'}
                </p>
              </div>
            </li>
          ))}
        </ul>
      )}

      {creating && <NewIssueModal onClose={() => setCreating(false)} />}
      {editing && <EditIssueModal issue={editing} onClose={() => setEditing(null)} />}
    </section>
  )
}

/* ── 新建争点（I 编号 max+1，issues 整体替换） ──────────── */

function NewIssueModal({ onClose }: { onClose: () => void }) {
  const { detail, patch, applyDetail, toast } = useCaseUi()
  const [title, setTitle] = useState('')
  const [claimantView, setClaimantView] = useState('')
  const [opponentView, setOpponentView] = useState('')
  const [busy, setBusy] = useState(false)

  const submit = async () => {
    if (!title.trim() || busy) return
    setBusy(true)
    try {
      let createdId = ''
      applyDetail(
        await patch((latest) => {
          const existing = cleanEntries(latest.data.issues)
          const issue: Issue = {
            id: nextSequenceId(
              existing.map((item) => item.id),
              'I',
            ),
            title: title.trim(),
            claimantView: claimantView.trim(),
            opponentView: opponentView.trim(),
            status: '待梳理',
          }
          createdId = issue.id
          return { issues: [...existing, issue] }
        }),
      )
      toast(`已新建争点（${createdId}）`)
      onClose()
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err')
    } finally {
      setBusy(false)
    }
  }

  return (
    <CaseModal
      title="新建争点"
      sub={`新争点编号 ${nextSequenceId(
        cleanEntries(detail.data.issues).map((item) => item.id),
        'I',
      )}`}
      onClose={onClose}
    >
      <div className="flex flex-col gap-3">
        <label className="flex flex-col gap-1">
          <span className="text-[length:var(--fs-sm)] text-[var(--legal-text-2)]">争点标题</span>
          <input
            value={title}
            onChange={(event) => setTitle(event.target.value)}
            placeholder="例如：违约金是否过高"
            className={input}
            autoFocus
          />
        </label>
        <label className="flex flex-col gap-1">
          <span className="text-[length:var(--fs-sm)] text-[var(--legal-text-2)]">我方观点</span>
          <textarea
            value={claimantView}
            onChange={(event) => setClaimantView(event.target.value)}
            rows={2}
            className={`${input} resize-y`}
          />
        </label>
        <label className="flex flex-col gap-1">
          <span className="text-[length:var(--fs-sm)] text-[var(--legal-text-2)]">对方观点</span>
          <textarea
            value={opponentView}
            onChange={(event) => setOpponentView(event.target.value)}
            rows={2}
            className={`${input} resize-y`}
          />
        </label>
        <div className="flex justify-end gap-2">
          <button type="button" className={btn} onClick={onClose} disabled={busy}>
            取消
          </button>
          <button
            type="button"
            className={btnPrimary}
            onClick={() => void submit()}
            disabled={busy || !title.trim()}
          >
            {busy ? '保存中…' : '创建'}
          </button>
        </div>
      </div>
    </CaseModal>
  )
}

/* ── 编辑争点（title/双观点/status 三值，issues 整体替换） ── */

function EditIssueModal({ issue, onClose }: { issue: Issue; onClose: () => void }) {
  const { patch, applyDetail, toast } = useCaseUi()
  const [title, setTitle] = useState(issue.title)
  const [claimantView, setClaimantView] = useState(issue.claimantView)
  const [opponentView, setOpponentView] = useState(issue.opponentView)
  const [status, setStatus] = useState<IssueStatus>(issue.status)
  const [busy, setBusy] = useState(false)

  const submit = async () => {
    if (!title.trim() || busy) return
    setBusy(true)
    try {
      applyDetail(
        await patch((latest) => ({
          issues: cleanEntries(latest.data.issues).map((item) =>
            item.id === issue.id
              ? {
                  ...item,
                  title: title.trim(),
                  claimantView: claimantView.trim(),
                  opponentView: opponentView.trim(),
                  status,
                }
              : item,
          ),
        })),
      )
      toast(`${issue.id} 已更新`)
      onClose()
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), 'err')
    } finally {
      setBusy(false)
    }
  }

  return (
    <CaseModal title="编辑争点" sub={`${issue.id} · 状态可在三值间调整`} onClose={onClose}>
      <div className="flex flex-col gap-3">
        <label className="flex flex-col gap-1">
          <span className="text-[length:var(--fs-sm)] text-[var(--legal-text-2)]">争点标题</span>
          <input
            value={title}
            onChange={(event) => setTitle(event.target.value)}
            className={input}
            autoFocus
          />
        </label>
        <label className="flex flex-col gap-1">
          <span className="text-[length:var(--fs-sm)] text-[var(--legal-text-2)]">我方观点</span>
          <textarea
            value={claimantView}
            onChange={(event) => setClaimantView(event.target.value)}
            rows={2}
            className={`${input} resize-y`}
          />
        </label>
        <label className="flex flex-col gap-1">
          <span className="text-[length:var(--fs-sm)] text-[var(--legal-text-2)]">对方观点</span>
          <textarea
            value={opponentView}
            onChange={(event) => setOpponentView(event.target.value)}
            rows={2}
            className={`${input} resize-y`}
          />
        </label>
        <label className="flex flex-col gap-1">
          <span className="text-[length:var(--fs-sm)] text-[var(--legal-text-2)]">状态</span>
          <select
            value={status}
            onChange={(event) => setStatus(event.target.value as IssueStatus)}
            aria-label="争点状态"
            className={input}
          >
            {ISSUE_STATUS_OPTIONS.map((value) => (
              <option key={value} value={value}>
                {value}
              </option>
            ))}
          </select>
        </label>
        <div className="flex justify-end gap-2">
          <button type="button" className={btn} onClick={onClose} disabled={busy}>
            取消
          </button>
          <button
            type="button"
            className={btnPrimary}
            onClick={() => void submit()}
            disabled={busy || !title.trim()}
          >
            {busy ? '保存中…' : '保存'}
          </button>
        </div>
      </div>
    </CaseModal>
  )
}

/* ── 材料详情弹层 ─────────────────────────────────────── */

const RAW_LIMIT = 25 * 1024 * 1024

const EVIDENCE_KIND_OPTIONS: Array<{ value: EvidenceKind; label: string }> = [
  { value: 'FACT', label: '事实' },
  { value: 'CLAIM', label: '主张' },
  { value: 'ANALYSIS', label: '分析' },
  { value: 'ISSUE', label: '争点' },
  { value: 'TODO_VERIFY', label: '待核' },
]

function MaterialDetailModal({ material, onClose }: { material: Corruptible<Material>; onClose: () => void }) {
  const { detail, archived, patch, applyDetail, toast } = useCaseUi()

  /* 弹层内三视图：详情 / 选入证据目录 / 标为重复（不叠第二层弹层） */
  const [view, setView] = useState<'detail' | 'addEvidence' | 'markDuplicate'>('detail')
  const [busy, setBusy] = useState(false)
  // 选入证据目录表单
  const [kind, setKind] = useState<EvidenceKind>('FACT')
  const [title, setTitle] = useState('')
  const [sourcePage, setPage] = useState('')
  const [content, setContent] = useState('')
  const [provePurpose, setProvePurpose] = useState('')
  const [fact, setFact] = useState('')
  // 标为重复
  const [dupTarget, setDupTarget] = useState('')
  // 无 size 事实时 HEAD 预探 413 → 降级提示下载
  const [previewBlocked, setPreviewBlocked] = useState(false)

  if (material.corrupt) {
    return (
      <CaseModal title="资料详情" onClose={onClose}>
        <p className="text-[length:var(--fs-sm)] text-[var(--legal-danger)]">数据损坏条目，无法展示详情。</p>
      </CaseModal>
    )
  }
  const linked = detail.data.evidencePoints.filter(
    (point) => !point.corrupt && point.materialId === material.id,
  )
  const nextEId = nextSequenceId(cleanEvidence(detail.data).map((point) => point.id), 'E', 3)
  const rows: Array<[string, string]> = [
    ...(material.status === 'duplicate'
      ? ([['状态', `重复${material.duplicateOf ? `（重复于 ${material.duplicateOf}）` : ''}`]] as Array<[string, string]>)
      : []),
    ['文件夹', `${material.folder || '根目录'} · 来源 ${material.source} · 收件 ${formatDateDisplay(material.receivedAt) || '—'}`],
    ['大小 / 时间', material.file?.exists ? `${formatSize(material.file.size)} · ${formatDateDisplay(material.file.mtime) || '—'}` : '文件缺失'],
    ['重要性', material.importance ? importanceLabel(material.importance) : '—'],
    ['分类 / 立场', material.category || material.stance ? `${material.category ?? '—'} · ${stanceLabel(material.stance)}` : '—'],
    ['提交阶段', material.submitStage || '—'],
    ['备注', material.note || '—'],
  ]

  const fail = (error: unknown) => toast(error instanceof Error ? error.message : String(error), 'err')

  /* ── 创建面：选入证据目录（建 E 编号，整体替换 evidencePoints） ── */
  const createEvidence = async () => {
    if (!title.trim() || busy) return
    setBusy(true)
    try {
      let createdId = ''
      applyDetail(
        await patch((latest) => {
          // 编号与既有清单都按最新 detail 取，避免并发写产生重号
          const existing = cleanEvidence(latest.data)
          const point: EvidencePoint = {
            id: nextSequenceId(existing.map((item) => item.id), 'E', 3),
            materialId: material.id,
            sourcePage: sourcePage.trim() ? (Number.isInteger(Number(sourcePage)) ? Number(sourcePage) : null) : null,
            kind,
            title: title.trim(),
            content: content.trim(),
            provePurpose: provePurpose.trim(),
            fact: fact.trim(),
            verifyStatus: '待核',
          }
          createdId = point.id
          return { evidencePoints: [...existing, point] }
        }),
      )
      toast(`已选入证据目录（${createdId}）`)
      setTitle('')
      setPage('')
      setContent('')
      setProvePurpose('')
      setFact('')
      setKind('FACT')
      setView('detail')
    } catch (error) {
      fail(error)
    } finally {
      setBusy(false)
    }
  }

  /* ── 移出证据目录（编号不复用；同批清掉指向这些编号的关联行） ── */
  const removeFromEvidence = async () => {
    if (busy) return
    const ids = new Set(linked.map((point) => point.id))
    setBusy(true)
    try {
      applyDetail(
        await patch((latest) => ({
          evidencePoints: cleanEvidence(latest.data).filter((point) => !ids.has(point.id)),
          issueLinks: cleanEntries(latest.data.issueLinks).filter((link) => !ids.has(link.evidenceId)),
        })),
      )
      toast(`已移出证据目录（${[...ids].join('、')}）`)
    } catch (error) {
      fail(error)
    } finally {
      setBusy(false)
    }
  }

  /* ── 标为重复（status=duplicate + duplicateOf；重复件不产生 E） ── */
  const markDuplicate = async () => {
    if (!dupTarget || busy) return
    setBusy(true)
    try {
      applyDetail(
        await patch((latest) => ({
          materials: cleanMaterials(latest.data).map((item) =>
            item.id === material.id ? { ...item, status: 'duplicate' as const, duplicateOf: dupTarget } : item,
          ),
        })),
      )
      toast(`${material.id} 已标为重复`)
      setDupTarget('')
      setView('detail')
    } catch (error) {
      fail(error)
    } finally {
      setBusy(false)
    }
  }

  /* ── 原件预览 25MB 降级（与文书区同口径） ── */
  const size = material.file?.size ?? null
  const tooLarge = material.file?.exists === true && size !== null && size > RAW_LIMIT
  const degraded = tooLarge || previewBlocked
  const openPreview = async () => {
    if (degraded) return
    if (material.file?.exists && size === null) {
      // 无 size 事实：HEAD 预探不可预览（413/错误）→ 降级提示下载
      const ok = await api.probeFileRaw(detail.id, material.path)
      if (!ok) {
        setPreviewBlocked(true)
        return
      }
    }
    window.open(api.fileRawUrl(detail.id, material.path), '_blank', 'noopener,noreferrer')
  }

  const duplicateOptions = cleanMaterials(detail.data).filter((item) => item.id !== material.id)

  const footer = (
    <div className="flex flex-wrap items-center justify-end gap-2">
      {!archived && material.status !== 'duplicate' && (
        <button type="button" className={btn} onClick={() => setView('markDuplicate')}>
          标为重复
        </button>
      )}
      {degraded && material.file?.exists && (
        <span className="mr-auto text-[length:var(--fs-xs)] text-[var(--legal-warn-text)]">
          文件较大，请下载查看
        </span>
      )}
      {material.file?.exists && !degraded && (
        <button type="button" className={btn} onClick={() => void openPreview()}>
          <span className="flex items-center gap-1.5">
            <Eye size={14} aria-hidden="true" /> 预览原件
          </span>
        </button>
      )}
      {material.file?.exists && (
        <a className={btn} href={api.fileDownloadUrl(detail.id, material.path)} download>
          下载
        </a>
      )}
      <button type="button" className={btn} onClick={onClose}>
        关闭
      </button>
    </div>
  )

  return (
    <CaseModal title={`${material.id} · ${displayPath(material.path)}`} onClose={onClose} maxWidth={560}>
      <div className="flex flex-col gap-3">
        {view === 'addEvidence' ? (
          <>
            <p className={muted}>
              选入证据目录：新证据编号 <span className="mono">{nextEId}</span>（核验状态：待核）
            </p>
            <label className="flex flex-col gap-1">
              <span className="text-[length:var(--fs-sm)] text-[var(--legal-text-2)]">类型</span>
              <select
                value={kind}
                onChange={(event) => setKind(event.target.value as EvidenceKind)}
                aria-label="证据类型"
                className={input}
              >
                {EVIDENCE_KIND_OPTIONS.map((option) => (
                  <option key={option.value} value={option.value}>
                    {option.label}
                  </option>
                ))}
              </select>
            </label>
            <label className="flex flex-col gap-1">
              <span className="text-[length:var(--fs-sm)] text-[var(--legal-text-2)]">要点标题</span>
              <input
                value={title}
                onChange={(event) => setTitle(event.target.value)}
                placeholder="例如：交付期限约定"
                className={input}
                autoFocus
              />
            </label>
            <label className="flex flex-col gap-1">
              <span className="text-[length:var(--fs-sm)] text-[var(--legal-text-2)]">来源页码（可空）</span>
              <input
                value={sourcePage}
                onChange={(event) => setPage(event.target.value)}
                placeholder="例如：3"
                inputMode="numeric"
                className={input}
              />
            </label>
            <label className="flex flex-col gap-1">
              <span className="text-[length:var(--fs-sm)] text-[var(--legal-text-2)]">内容</span>
              <textarea
                value={content}
                onChange={(event) => setContent(event.target.value)}
                rows={3}
                className={`${input} resize-y`}
              />
            </label>
            <label className="flex flex-col gap-1">
              <span className="text-[length:var(--fs-sm)] text-[var(--legal-text-2)]">证明目的</span>
              <input
                value={provePurpose}
                onChange={(event) => setProvePurpose(event.target.value)}
                placeholder="例如：证明对方逾期"
                className={input}
              />
            </label>
            <label className="flex flex-col gap-1">
              <span className="text-[length:var(--fs-sm)] text-[var(--legal-text-2)]">关联事实</span>
              <input
                value={fact}
                onChange={(event) => setFact(event.target.value)}
                placeholder="例如：逾期交付"
                className={input}
              />
            </label>
            <div className="flex justify-end gap-2">
              <button type="button" className={btn} onClick={() => setView('detail')} disabled={busy}>
                取消
              </button>
              <button
                type="button"
                className={btnPrimary}
                onClick={() => void createEvidence()}
                disabled={busy || !title.trim()}
              >
                {busy ? '保存中…' : '创建'}
              </button>
            </div>
          </>
        ) : view === 'markDuplicate' ? (
          <>
            <p className={muted}>选择指向的原始资料；重复件不产生证据编号，可随时改回。</p>
            <select
              value={dupTarget}
              onChange={(event) => setDupTarget(event.target.value)}
              aria-label="选择原始资料"
              className={input}
            >
              <option value="">选择资料…</option>
              {duplicateOptions.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.id} · {displayPath(item.path)}
                </option>
              ))}
            </select>
            <div className="flex justify-end gap-2">
              <button type="button" className={btn} onClick={() => setView('detail')} disabled={busy}>
                取消
              </button>
              <button
                type="button"
                className={btnPrimary}
                onClick={() => void markDuplicate()}
                disabled={busy || !dupTarget}
              >
                {busy ? '保存中…' : '标注重复'}
              </button>
            </div>
          </>
        ) : (
          <>
            <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1.5 text-[length:var(--fs-sm)]">
              {rows.map(([label, value]) => (
                <div key={label} className="contents">
                  <dt className="text-[var(--legal-text-3)]">{label}</dt>
                  <dd className="text-[var(--legal-text)]">{value}</dd>
                </div>
              ))}
            </dl>
            <div>
              <p className={`${muted} mb-1`}>关联证据要点</p>
              {linked.length ? (
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="text-[length:var(--fs-xs)] text-[var(--legal-accent,#0057ff)]">已入证据</span>
                  {linked.map((point) => (
                    <span
                      key={point.id}
                      className="rounded-[var(--radius-control)] bg-[var(--legal-violet-soft)] px-2 py-0.5 text-[length:var(--fs-xs)] text-[var(--legal-violet)]"
                    >
                      {point.id} {point.title || point.content.slice(0, 16)}
                    </span>
                  ))}
                  {!archived && (
                    <button type="button" className={btn} onClick={() => void removeFromEvidence()} disabled={busy}>
                      移出
                    </button>
                  )}
                </div>
              ) : (
                <div className="flex flex-wrap items-center gap-2">
                  <p className={muted}>未入证据目录</p>
                  {!archived && (
                    <button
                      type="button"
                      className={btn}
                      disabled={material.status === 'duplicate'}
                      title={material.status === 'duplicate' ? '重复件不产生证据编号' : undefined}
                      onClick={() => setView('addEvidence')}
                    >
                      选入证据目录
                    </button>
                  )}
                </div>
              )}
              {/* 同一份材料可产生多个 E（多页多要点）：已入证据时仍可继续选入 */}
              {linked.length > 0 && !archived && (
                <button
                  type="button"
                  className={`${btn} mt-2`}
                  disabled={material.status === 'duplicate'}
                  title={material.status === 'duplicate' ? '重复件不产生证据编号' : undefined}
                  onClick={() => setView('addEvidence')}
                >
                  选入证据目录
                </button>
              )}
            </div>
            {footer}
          </>
        )}
      </div>
    </CaseModal>
  )
}

/* ── 重新指向（文件缺失的手工修复，§4.2） ─────────────── */

function RepointModal({
  material,
  onClose,
  onSaved,
}: {
  material: Material
  onClose: () => void
  onSaved: () => void
}) {
  const { caseId, patch, applyDetail } = useCaseUi()
  const [cwd, setCwd] = useState('')
  const [entries, setEntries] = useState<FileEntry[] | null>(null)
  const [listError, setListError] = useState('')
  const [query, setQuery] = useState('')
  const [results, setResults] = useState<SearchMatch[] | null>(null)
  const [target, setTarget] = useState(material.path)
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    let alive = true
    api
      .fetchFileList({ workspaceId: caseId, path: cwd })
      .then((res) => {
        if (!alive) return
        setEntries(res.entries)
        setListError('')
      })
      .catch((error) => {
        if (!alive) return
        setEntries([])
        setListError(error instanceof Error ? error.message : String(error))
      })
    return () => {
      alive = false
    }
  }, [caseId, cwd])

  const search = async () => {
    if (!query.trim()) return
    try {
      const res = await api.searchFiles({ workspaceId: caseId, query: query.trim(), path: 'materials' })
      setResults(res.matches)
    } catch {
      setResults([])
    }
  }

  const save = async () => {
    if (!target.trim()) return
    setBusy(true)
    try {
      applyDetail(
        await patch((latest) => ({
          materials: cleanMaterials(latest.data).map((item) =>
            item.id === material.id ? { ...item, path: target.trim() } : item,
          ),
        })),
      )
      onSaved()
    } catch (error) {
      // 失败留在弹层内重试
      setListError(error instanceof Error ? error.message : String(error))
    } finally {
      setBusy(false)
    }
  }

  return (
    <CaseModal title="重新指向" sub={`${material.id} → 选择文件的新路径`} onClose={onClose} maxWidth={560}>
      <div className="flex flex-col gap-3">
        <div className="flex items-center gap-2">
          <button
            type="button"
            className={btn}
            disabled={!cwd}
            onClick={() => setCwd(cwd.split('/').slice(0, -1).join('/'))}
          >
            上级目录
          </button>
          <span className={`${muted} mono truncate`}>/{cwd || '（工作区根）'}</span>
        </div>

        <div className="max-h-44 overflow-y-auto rounded-[var(--radius-control)] bg-[var(--legal-surface-2)]">
          {entries === null ? (
            <p className={`${muted} px-3 py-2`}>加载中…</p>
          ) : entries.length === 0 ? (
            <p className={`${muted} px-3 py-2`}>{listError || '空目录'}</p>
          ) : (
            <ul>
              {entries.map((entry) => (
                <li key={entry.path}>
                  <button
                    type="button"
                    className="flex w-full items-center gap-2 px-3 py-1.5 text-left text-[length:var(--fs-sm)] hover:bg-[var(--legal-btn-hover)]"
                    onClick={() => {
                      if (entry.kind === 'dir') setCwd(entry.path)
                      else setTarget(entry.path)
                    }}
                  >
                    <span className="text-[var(--legal-text-3)]">{entry.kind === 'dir' ? '📁' : '📄'}</span>
                    <span className="truncate text-[var(--legal-text)]">{entry.name}</span>
                    {entry.kind === 'file' && target === entry.path && (
                      <span className="ml-auto text-[length:var(--fs-xs)] text-[var(--legal-accent,#0057ff)]">
                        已选
                      </span>
                    )}
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>

        <div className="flex gap-2">
          <input
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="按文件名搜索 materials/"
            aria-label="按文件名搜索"
            className={`${input} grow`}
          />
          <button type="button" className={btn} onClick={() => void search()}>
            <span className="flex items-center gap-1.5">
              <FolderSearch size={14} aria-hidden="true" /> 搜索
            </span>
          </button>
        </div>
        {results && (
          <ul className="max-h-28 overflow-y-auto rounded-[var(--radius-control)] bg-[var(--legal-surface-2)]">
            {results.length === 0 && <li className={`${muted} px-3 py-2`}>无匹配文件</li>}
            {results.map((item) => (
              <li key={item.path}>
                <button
                  type="button"
                  className="w-full px-3 py-1.5 text-left text-[length:var(--fs-sm)] hover:bg-[var(--legal-btn-hover)]"
                  onClick={() => setTarget(item.path)}
                >
                  <span className="mono">{item.path}</span>
                </button>
              </li>
            ))}
          </ul>
        )}

        <label className="flex flex-col gap-1">
          <span className={`${muted} mb-1`}>目标路径（工作区根相对）</span>
          <input value={target} onChange={(event) => setTarget(event.target.value)} className={`${input} mono`} />
        </label>

        <div className="flex justify-end gap-2">
          <button type="button" className={btn} onClick={onClose}>
            取消
          </button>
          <button type="button" className={btnPrimary} onClick={() => void save()} disabled={busy}>
            {busy ? '保存中…' : '保存'}
          </button>
        </div>
      </div>
    </CaseModal>
  )
}
