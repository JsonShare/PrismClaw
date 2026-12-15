import { forwardRef, useEffect, useImperativeHandle, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { Check, FileText, Image as ImageIcon, LoaderCircle } from 'lucide-react'
import type { Message } from '../../types/chat'
import { conversationRefs, type ContextRef } from '../../lib/chat/contextRefs'
import { displayTitle, middleEllipsis, relativeDir } from '../../lib/chat/displayName'
import { useWorkspaceFileSearch } from '../../hooks/chat/useWorkspaceFileSearch'

// ---------------------------------------------------------------------------
// ContextPicker - `@` 触发的引用文件面板
//
// 两组：工作区文件（空查询为最近产出物）、对话中的文件。
// 查询串来自输入框，面板不渲染搜索框；选中即插入正文文件卡片。
// ---------------------------------------------------------------------------

export interface ContextPickerHandle {
  handleKeyDown: (e: React.KeyboardEvent) => boolean
}

export interface ContextPickerProps {
  open: boolean
  /** 查询串来自输入框；空字符串表示默认列表。 */
  query: string
  workspaceId: string
  token: string | null
  messages: Message[]
  selectedPaths: string[]
  /** 文件卡片与文稿段落合计的已引用数量。 */
  selectedCount: number
  maxSelected: number
  /** 返回是否真正完成选择；达到上限时为 false，面板与触发串保持原状。 */
  onPick: (ref: ContextRef) => boolean
  /** portal 到 body 并使用宿主计算的 fixed 坐标，避免被输入卡层叠上下文遮挡。 */
  floating?: boolean
  floatingStyle?: React.CSSProperties
}

function matchesQuery(ref: ContextRef, query: string): boolean {
  if (!query) return true
  const q = query.toLowerCase()
  const title = displayTitle(ref).toLowerCase()
  const dir = relativeDir(ref.path).toLowerCase()
  return title.includes(q) || dir.includes(q)
}

const ContextPicker = forwardRef<ContextPickerHandle, ContextPickerProps>(function ContextPicker(
  {
    open,
    query,
    workspaceId,
    token,
    messages,
    selectedPaths,
    selectedCount,
    maxSelected,
    onPick,
    floating = false,
    floatingStyle,
  },
  ref,
) {
  const [activeIndex, setActiveIndex] = useState(0)
  const itemRefs = useRef<Array<HTMLButtonElement | null>>([])

  const effectiveQuery = query
  const { files: workspaceFiles, loading, failed } = useWorkspaceFileSearch({
    token,
    workspaceId,
    query: effectiveQuery,
    enabled: open,
  })

  const conversationFiles = useMemo(
    () => (open ? conversationRefs(messages).filter((r) => matchesQuery(r, effectiveQuery)) : []),
    [open, messages, effectiveQuery],
  )

  // 同一文件可能既在产出物里又在对话附件里：按 path 去重，工作区组优先
  const conversationOnly = useMemo(() => {
    const workspacePaths = new Set(workspaceFiles.map((r) => r.path))
    return conversationFiles.filter((r) => !workspacePaths.has(r.path))
  }, [workspaceFiles, conversationFiles])

  const items = useMemo(
    () => [...workspaceFiles, ...conversationOnly],
    [workspaceFiles, conversationOnly],
  )
  const safeIndex = items.length === 0 ? 0 : Math.min(activeIndex, items.length - 1)

  useEffect(() => {
    setActiveIndex(0)
  }, [effectiveQuery])

  useEffect(() => {
    itemRefs.current[safeIndex]?.scrollIntoView({ block: 'nearest' })
  }, [safeIndex])

  useImperativeHandle(
    ref,
    () => ({
      handleKeyDown: (e) => {
        switch (e.key) {
          case 'ArrowDown':
            if (items.length > 0) setActiveIndex((i) => (Math.min(i, items.length - 1) + 1) % items.length)
            return true
          case 'ArrowUp':
            if (items.length > 0) setActiveIndex((i) => (Math.min(i, items.length - 1) - 1 + items.length) % items.length)
            return true
          case 'Enter':
            if (items.length === 0) return false
            onPick(items[safeIndex])
            return true
          default:
            return false
        }
      },
    }),
    [items, safeIndex, onPick],
  )

  if (!open) return null

  const renderItem = (item: ContextRef, index: number) => {
    const isSelected = selectedPaths.includes(item.path)
    const blocked = selectedCount >= maxSelected && !isSelected
    const title = displayTitle(item)
    const dir = relativeDir(item.path)
    return (
      <button
        key={item.path}
        ref={(el) => { itemRefs.current[index] = el }}
        type="button"
        onMouseDown={(e) => e.preventDefault()}
        onMouseEnter={() => setActiveIndex(index)}
        aria-disabled={blocked}
        onClick={() => onPick(item)}
        title={dir ? `${dir}/${title}` : title}
        className={"group w-full flex items-start gap-2.5 px-2.5 py-1.5 rounded-[var(--radius-md)] text-left transition-colors focus:outline-none "
          + (blocked ? "opacity-40 cursor-not-allowed " : "cursor-pointer ")
          + (index === safeIndex
            ? "bg-[var(--c-surface-3)] text-[var(--c-text)]"
            : "text-[var(--c-text)] hover:bg-[var(--c-hover-bg)]")}
      >
        <span className="shrink-0 w-5 h-5 rounded-[var(--radius-control)] bg-[var(--c-surface-2)] grid place-items-center mt-0.5">
          {item.type === 'image'
            ? <ImageIcon size={14} strokeWidth={2} className="text-[var(--c-text-secondary)]" />
            : <FileText size={14} strokeWidth={2} className="text-[var(--c-text-secondary)]" />}
        </span>
        <div className="min-w-0 flex-1">
          <div className="text-[length:var(--fs-sm)] font-medium truncate">{title}</div>
          {dir && dir !== title && (
            <div className="text-[length:var(--fs-xs)] text-[var(--c-text-secondary)] truncate mt-0.5">
              {middleEllipsis(dir, 48)}
            </div>
          )}
        </div>
        {isSelected && <Check size={14} strokeWidth={2.5} className="shrink-0 mt-1 text-[var(--c-accent)]" />}
      </button>
    )
  }

  const panel = (
    <div
      data-floating-panel={floating ? '' : undefined}
      className={`overlay-panel flex w-80 flex-col overflow-hidden rounded-[var(--radius-card)] ${
        floating ? 'fixed z-[60]' : 'absolute bottom-full left-0 z-50 mb-2'
      }`}
      style={{
        maxWidth: 'min(calc(100vw - 24px), 20rem)',
        maxHeight: 'min(20rem, 60vh)',
        ...(floating ? floatingStyle : undefined),
      }}
    >
      <div className="min-h-0 overflow-y-auto p-1">
        {loading && (
          <div className="flex items-center justify-center py-6 text-[length:var(--fs-sm)] text-[var(--c-text-secondary)]">
            <LoaderCircle size={14} className="animate-spin mr-2" />
            搜索中…
          </div>
        )}
        {!loading && items.length === 0 && (
          <div className="py-6 text-center text-[length:var(--fs-sm)] text-[var(--c-text-secondary)]">
            {failed ? '工作区文件加载失败' : effectiveQuery ? '没有匹配的文件' : '暂无可引用的文件'}
          </div>
        )}
        {!loading && workspaceFiles.length > 0 && (
          <>
            <div className="px-2.5 pt-1.5 pb-1 text-[length:var(--fs-xs)] text-[var(--c-text-secondary)]">
              {effectiveQuery ? '工作区文件' : '最近产出物'}
            </div>
            {workspaceFiles.map((item, i) => renderItem(item, i))}
          </>
        )}
        {!loading && conversationOnly.length > 0 && (
          <>
            <div className="px-2.5 pt-2 pb-1 text-[length:var(--fs-xs)] text-[var(--c-text-secondary)]">
              对话中的文件
            </div>
            {conversationOnly.map((item, i) => renderItem(item, workspaceFiles.length + i))}
          </>
        )}
      </div>

      {selectedCount > 0 && (
        <div className="shrink-0 border-t border-[var(--c-border)]/50 px-3 py-1.5 text-[length:var(--fs-xs)] text-[var(--c-text-secondary)]">
          已引用 {selectedCount}/{maxSelected}
          {selectedCount >= maxSelected && <span className="ml-1 text-[var(--c-warning)]">已达上限</span>}
        </div>
      )}
    </div>
  )

  return floating ? createPortal(panel, document.body) : panel
})

export default ContextPicker
