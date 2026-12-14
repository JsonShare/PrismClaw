/** PrismDoc 富文本编辑器（P2-02/03/04）：复用项目既有 @tiptap/* v3。
 *
 * I2：块节点身份放在 attrs.nodeId，作为只读全局属性（text / doc 除外）；
 *     keepOnSplit=false 保证回车分裂的新段落不继承父节点身份。
 * 末态上报：onUpdate 只把完整 getJSON() 交给上层，不做 diff、不维护本地
 *     base。diff 基准由右栏状态机持有（服务端已确认 content）；防抖窗口内
 *     逐字输入只保留末态，到期重算一次 diff，避免逐次 patch 累积（§6.3）。
 * 工具栏：Tiptap 实例经 onEditorReady 交给右栏，编辑器自身不渲染工具栏。
 * P2-04：审阅高亮复用 InsertionMark / DeletionMark，不建第二份存储。
 * 表格：服务端 markdown_to_nodes 会产出 table/tableRow/tableHeader/tableCell，
 *     项目未安装 @tiptap/extension-table，这里用 @tiptap/core 自造最小节点
 *     规格（不引入新依赖），保持 JSONContent 结构可往返。
 */
import { useEffect, useRef } from 'react'
import { EditorContent, useEditor } from '@tiptap/react'
import { Extension, Node, mergeAttributes, splitExtensions } from '@tiptap/core'
import type { Editor } from '@tiptap/core'
import { Plugin } from '@tiptap/pm/state'
import { AtSign } from 'lucide-react'
import StarterKit from '@tiptap/starter-kit'
import Highlight from '@tiptap/extension-highlight'
import TextAlign from '@tiptap/extension-text-align'
import { TaskItem, TaskList } from '@tiptap/extension-list'
import { InsertionMark } from '../officeReview/tiptap/InsertionMark'
import { DeletionMark } from '../officeReview/tiptap/DeletionMark'
import type { JSONNode } from '../../../types/document'

import { NODE_ID_ATTR } from './diff'
import { ChineseOrderedListExtension } from './chineseOrderedList'
import './prismdoc-tokens.generated.css'
import './prismdoc-page.css'

/** 加载态兜底的合法空文档。 */
const EMPTY_DOC: JSONNode = { type: 'doc', content: [{ type: 'paragraph' }] }

const NODE_ID_INIT_META = 'prismdoc-node-id-init'
const INLINE_NODE_TYPES = new Set(['text', 'hardBreak'])

/** I2：块节点身份在编辑器落定时补齐，commit 补丁自带稳定 nodeId。
 *
 * 服务端 apply() 对已有 nodeId 一律保留，ensure_node_ids 退化为兜底；
 * 因此提交成功后不再需要 GET 回拉新块 ID，也就没有覆盖防抖末态的异步窗口。
 */
const NodeIdExtension = Extension.create({
  name: 'nodeId',
  addGlobalAttributes() {
    const { nodeExtensions } = splitExtensions(this.extensions)
    return [
      {
        types: nodeExtensions
          .filter((ext) => !INLINE_NODE_TYPES.has(ext.name) && ext.name !== 'doc')
          .map((ext) => ext.name),
        attributes: {
          [NODE_ID_ATTR]: {
            default: null,
            keepOnSplit: false,
            parseHTML: (element: HTMLElement) => element.getAttribute('data-node-id'),
            renderHTML: (attributes: Record<string, unknown>) =>
              attributes[NODE_ID_ATTR]
                ? { 'data-node-id': String(attributes[NODE_ID_ATTR]) }
                : {},
          },
        },
      },
    ]
  },
  addProseMirrorPlugins() {
    return [
      new Plugin({
        appendTransaction: (transactions, _prev, next) => {
          if (!transactions.some((tr) => tr.docChanged)) return null
          const used = new Set<string>()
          let maxSerial = 0
          next.doc.descendants((node) => {
            if (INLINE_NODE_TYPES.has(node.type.name)) return
            const id = node.attrs[NODE_ID_ATTR]
            if (typeof id === 'string' && id) {
              used.add(id)
              const m = /^n_(\d+)$/.exec(id)
              if (m) maxSerial = Math.max(maxSerial, Number(m[1]))
            }
          })
          let serial = maxSerial + 1
          const tr = next.tr
          let changed = false
          next.doc.descendants((node, pos) => {
            if (INLINE_NODE_TYPES.has(node.type.name)) return
            if (node.attrs[NODE_ID_ATTR]) return
            let candidate = ''
            do { candidate = `n_${String(serial++).padStart(3, '0')}` } while (used.has(candidate))
            used.add(candidate)
            tr.setNodeMarkup(pos, undefined, { ...node.attrs, [NODE_ID_ATTR]: candidate })
            changed = true
          })
          if (!changed) return null
          return tr.setMeta(NODE_ID_INIT_META, true)
        },
      }),
    ]
  },
})

/** 与服务端 markdown_to_nodes 及导出模型对应的最小节点规格。 */
function tableNode(name: string, tag: string, content: string, group?: string, cell = false) {
  return Node.create({
    name,
    ...(group ? { group } : {}),
    content,
    ...(cell ? {
      addAttributes() {
        return {
          colspan: {
            default: 1,
            parseHTML: element => Number(element.getAttribute('colspan') || 1),
            renderHTML: attrs => (attrs.colspan > 1 ? { colspan: attrs.colspan } : {}),
          },
          rowspan: {
            default: 1,
            parseHTML: element => Number(element.getAttribute('rowspan') || 1),
            renderHTML: attrs => (attrs.rowspan > 1 ? { rowspan: attrs.rowspan } : {}),
          },
          colwidth: {
            default: null,
            parseHTML: element => {
              const value = element.getAttribute('data-colwidth')
              if (!value) return null
              const widths = value.split(',').map(Number).filter(width => Number.isFinite(width) && width > 0)
              return widths.length ? widths : null
            },
            renderHTML: attrs => (Array.isArray(attrs.colwidth)
              ? { 'data-colwidth': attrs.colwidth.join(',') }
              : {}),
          },
        }
      },
    } : {}),
    parseHTML: () => [{ tag }],
    renderHTML: ({ HTMLAttributes }) => [tag, mergeAttributes(HTMLAttributes), 0],
  })
}

const TABLE_NODES = [
  tableNode('table', 'table', 'tableRow+', 'block'),
  tableNode('tableRow', 'tr', '(tableHeader | tableCell)+'),
  tableNode('tableHeader', 'th', 'paragraph+', undefined, true),
  tableNode('tableCell', 'td', 'paragraph+', undefined, true),
]

type SelectionEditor = {
  state: {
    doc: { forEach: (fn: (n: any, offset: number) => void) => void }
    selection: { from: number; to: number; empty?: boolean }
  }
  view: { coordsAtPos: (pos: number) => { top: number; left: number; right: number } }
}

/** 当前选区覆盖的顶层块节点（§16.1：段落标记只认顶层块）。 */
function selectedTopLevelNodeIds(editor: SelectionEditor): string[] {
  const { from, to, empty } = editor.state.selection
  // 普通点击只产生折叠光标（from === to / empty），不是选区。旧实现会让
  // 光标所在块同时满足 end > from && start < to，于是每次点文档都弹引用按钮。
  if (empty === true || from === to) return []
  const ids: string[] = []
  editor.state.doc.forEach((node: any, offset: number) => {
    const start = offset
    const end = offset + (node.nodeSize ?? 0)
    const id = node.attrs?.[NODE_ID_ATTR]
    if (id && end > from && start < to) ids.push(String(id))
  })
  return ids
}

/** 浮动「引用到会话」按钮定位到选区上方；无顶层块选中时隐藏。 */
function placeQuoteButton(
  editor: SelectionEditor,
  host: HTMLDivElement | null,
  btn: HTMLButtonElement | null,
  visible: boolean,
) {
  if (!btn || !host) return
  if (!visible) {
    btn.style.display = 'none'
    return
  }
  const coords = editor.view.coordsAtPos(editor.state.selection.to)
  const rect = host.getBoundingClientRect()
  btn.style.display = ''
  btn.style.top = `${Math.max(4, coords.top - rect.top - 34)}px`
  btn.style.left = `${Math.max(4, Math.min(coords.left - rect.left, rect.width - 132))}px`
}

export interface PrismDocEditorProps {
  content: JSONNode | null
  editable?: boolean
  /** 文档末态（完整 JSONContent）；由上层按防抖窗口末态重算一次 diff。 */
  onChange: (content: JSONNode) => void
  onSelectNodes: (nodeIds: string[]) => void
  /** 把 Tiptap 实例交给右栏工具栏；卸载时回传 null。 */
  onEditorReady?: (editor: Editor | null) => void
  /** 已标记的顶层块 nodeId，用于高亮（§16.1）。 */
  selectedNodeIds?: string[]
  /** 浮动「引用到会话」按钮；不传则不渲染。 */
  onQuote?: () => void
  quotePending?: boolean
  /** 排版偏好挂到滚动宿主；只切 class，不进入文档事件。 */
  hostClassName?: string
}

export default function PrismDocEditor({
  content, editable = true, onChange, onSelectNodes,
  onEditorReady, selectedNodeIds, onQuote, quotePending, hostClassName,
}: PrismDocEditorProps) {
  const hostRef = useRef<HTMLDivElement>(null)
  const quoteBtnRef = useRef<HTMLButtonElement>(null)
  const syncingRef = useRef(false)
  const onChangeRef = useRef(onChange)
  const onSelectRef = useRef(onSelectNodes)
  onChangeRef.current = onChange
  onSelectRef.current = onSelectNodes

  const editor = useEditor({
    extensions: [
      StarterKit,
      ...TABLE_NODES,
      NodeIdExtension,
      ChineseOrderedListExtension,
      InsertionMark,
      DeletionMark,
      // 只注册 StarterKit 没有的扩展；列表基础节点已在 StarterKit 内，
      // 重复注册会触发 duplicate extension 告警。
      Highlight.configure({ multicolor: true }),
      TextAlign.configure({ types: ['paragraph', 'heading'] }),
      TaskList,
      TaskItem,
    ],
    content: content ?? EMPTY_DOC,
    editable,
    editorProps: { attributes: { class: 'prismdoc-editor' } },
    onUpdate: ({ editor: ed, transaction }) => {
      if (syncingRef.current || transaction.getMeta(NODE_ID_INIT_META)) return
      onChangeRef.current(ed.getJSON() as JSONNode)
    },
    onSelectionUpdate: ({ editor: ed }) => {
      const ids = selectedTopLevelNodeIds(ed as any)
      onSelectRef.current(ids)
      placeQuoteButton(ed as any, hostRef.current, quoteBtnRef.current, ids.length > 0)
    },
  })

  useEffect(() => {
    onEditorReady?.(editor ?? null)
  }, [editor, onEditorReady])

  // 外部 content 变化（加载 / WS 提交 / revert / 新增块 ID 对齐）→ 静默同步
  useEffect(() => {
    if (!editor || !content) return
    syncingRef.current = true
    editor.commands.setContent(content, { emitUpdate: false })
    syncingRef.current = false
  }, [editor, content])

  // 已标记块的紫色底：与正文分离的「引用」语义，不是浏览器选区色。
  useEffect(() => {
    const host = hostRef.current
    if (!host) return
    const marked = new Set(selectedNodeIds ?? [])
    host.querySelectorAll<HTMLElement>('[data-node-id]').forEach((el) => {
      el.toggleAttribute('data-quote-selected', marked.has(el.dataset.nodeId ?? ''))
    })
  }, [selectedNodeIds, content])

  // 浮动按钮在 onQuote 出现后才渲染；onSelectionUpdate 里的同步定位可能
  // 早于这次渲染，导致按钮存在但仍带 hidden / display:none。渲染后补定位。
  useEffect(() => {
    if (!editor) return
    placeQuoteButton(
      editor as any,
      hostRef.current,
      quoteBtnRef.current,
      (selectedNodeIds?.length ?? 0) > 0 && Boolean(onQuote),
    )
  }, [editor, selectedNodeIds, onQuote, content])

  return (
    <div ref={hostRef} className="relative h-full min-h-0">
      <EditorContent editor={editor} className={`prismdoc-editor-host h-full ${hostClassName ?? ''}`} />
      {onQuote && (
        <button
          ref={quoteBtnRef}
          type="button"
          className="btn btn-sm absolute z-10 hidden items-center gap-1 border border-[var(--c-border)] bg-[var(--c-surface)] text-[var(--c-accent)] shadow-sm"
          style={{ display: 'none' }}
          disabled={quotePending}
          onClick={onQuote}
        >
          <AtSign size={13} />
          引用到会话
        </button>
      )}
    </div>
  )
}
