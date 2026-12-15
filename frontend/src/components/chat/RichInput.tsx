import { forwardRef, useCallback, useEffect, useImperativeHandle, useRef } from 'react'
import {
  chipLabel,
  chipIconHtml,
  encodeChip,
  splitMarkers,
  type ChipKind,
  type ChipRef,
} from '../../lib/chat/inputMarkers'
import type { DocumentQuotePreview } from '../../lib/chat/prismDocApi'

// ---------------------------------------------------------------------------
// RichInput - 可内联原子卡片的输入框
//
// 正文由「文本节点 + 卡片节点 + <br>」组成，卡片是 contenteditable=false 的
// 原子节点，可整体删除、不可从中间编辑。React 不接管编辑器子节点（全部由
// 本组件手工构建 DOM），否则浏览器改写 DOM 后与虚拟树不一致会互相打架。
// 对外只暴露标记串（见 lib/chat/inputMarkers），与历史/发送契约保持一致。
// ---------------------------------------------------------------------------

/** 默认预留 1.5 行正文高度，随字号/行高/上下内边距自适应；超过 MAX_HEIGHT 后滚动 */
const DEFAULT_MIN_LINES = 1.5
const MAX_HEIGHT = 400

function minHeightOf(el: HTMLElement, minLines: number): number {
  const cs = getComputedStyle(el)
  const fontSize = parseFloat(cs.fontSize) || 14
  const lineHeight = parseFloat(cs.lineHeight) || fontSize * 1.5
  const padding = (parseFloat(cs.paddingTop) || 0) + (parseFloat(cs.paddingBottom) || 0)
  return Math.round(padding + lineHeight * minLines)
}

export interface RichInputHandle {
  focus: () => void
  focusEnd: () => void
  blur: () => void
  getValue: () => string
  insertChip: (chip: ChipRef) => string
  removeChip: (kind: ChipKind, value: string) => string
  /** 删除光标前 length 个字符（用于吃掉 `/` `@` 触发串） */
  deleteBeforeCaret: (length: number) => string
}

export interface RichInputProps {
  value: string
  placeholder: string
  disabled?: boolean
  className: string
  onChange: (value: string) => void
  /** submitOnEnter=false 的宿主（如定时任务弹窗）不需要提交回调。 */
  onSubmit?: () => void
  /** 空内容时预留的最小行数，默认 1.5；多行录入场景（定时任务执行内容）传 4 */
  minLines?: number
  /** 默认 true：普通 Enter 提交（聊天框语义）；false 时普通 Enter 换行，供多行文本场景使用 */
  submitOnEnter?: boolean
  /** 光标前文本变化（触发面板据此解析 `/` `@`）；无触发面板的宿主可不传。 */
  onCaretChange?: (textBeforeCaret: string) => void
  /** 键盘事件优先给宿主处理（`/` `@` 面板导航、Esc）；返回 true 表示已消费 */
  onKeyDown?: (e: React.KeyboardEvent<HTMLDivElement>) => boolean
  /** 剪贴板里的文件交给宿主上传；不支持附件的宿主可不传。 */
  onPasteFiles?: (files: File[]) => void
  /** 技能卡片的鼠标 / 键盘删除统一交给宿主写入会话状态 */
  onChipRemove?: (chip: ChipRef) => void
  /**
   * doc chip 悬浮时按 quoteId 读取服务端只读快照。正文不进 chip / marker，
   * 未提供的宿主（如历史消息回放）不绑定浮层，卡片退化为纯标签。
   */
  loadQuotePreview?: (quoteId: string) => Promise<DocumentQuotePreview | null>
}

type QuoteLoader = (quoteId: string) => Promise<DocumentQuotePreview | null>

const QUOTE_PREVIEW_CLASS = 'doc-chip-preview'
let quoteHoverTimer: number | null = null
let quoteHoverToken = 0

/** chip 上的摘要只由服务端快照派生；marker / DOM 仍只保留 quoteId。 */
const quoteLabelCache = new Map<string, string>()

function quoteLabelFromPreview(preview: string): string {
  const text = preview.replace(/\s+/g, ' ').trim()
  const head = text.slice(0, 10)
  return `${head}${text.length > 10 ? '...' : ''} (${text.length}字)`
}

function hideQuotePreview(): void {
  quoteHoverToken += 1
  if (quoteHoverTimer !== null) {
    window.clearTimeout(quoteHoverTimer)
    quoteHoverTimer = null
  }
  document.querySelector(`.${QUOTE_PREVIEW_CLASS}`)?.remove()
}

function placeQuotePreview(box: HTMLDivElement, rect: DOMRect): void {
  const width = Math.min(360, window.innerWidth - 24)
  const openAbove = window.innerHeight - rect.bottom < 200
  box.style.left = `${Math.max(12, Math.min(rect.left, window.innerWidth - width - 12))}px`
  box.style.width = `${width}px`
  if (openAbove) {
    box.style.top = 'auto'
    box.style.bottom = `${window.innerHeight - rect.top + 8}px`
  } else {
    box.style.bottom = 'auto'
    box.style.top = `${rect.bottom + 8}px`
  }
}

function showQuotePreview(chip: HTMLElement, quoteId: string, loader: QuoteLoader): void {
  if (quoteHoverTimer !== null) window.clearTimeout(quoteHoverTimer)
  const token = ++quoteHoverToken
  quoteHoverTimer = window.setTimeout(() => {
    quoteHoverTimer = null
    if (!chip.isConnected) return
    const rect = chip.getBoundingClientRect()
    document.querySelector(`.${QUOTE_PREVIEW_CLASS}`)?.remove()
    const box = document.createElement('div')
    box.className = QUOTE_PREVIEW_CLASS
    box.setAttribute('role', 'tooltip')
    box.dataset.state = 'loading'
    box.innerHTML = '<div class="doc-chip-preview-head"></div><div class="doc-chip-preview-body"></div>'
    document.body.appendChild(box)
    placeQuotePreview(box, rect)
    const head = box.querySelector('.doc-chip-preview-head') as HTMLElement
    const body = box.querySelector('.doc-chip-preview-body') as HTMLElement
    head.textContent = '文稿引用'
    body.textContent = '加载引用内容…'
    void loader(quoteId).then((data) => {
      if (token !== quoteHoverToken || !chip.isConnected) return
      if (!data) {
        box.dataset.state = 'error'
        body.textContent = '引用快照已过期，请重新标记段落'
        return
      }
      box.dataset.state = 'ready'
      head.textContent = data.drift
        ? `文稿引用 · r${data.baseRevision} → r${data.currentRevision}`
        : `文稿引用 · r${data.baseRevision}`
      body.textContent = data.preview || '（空引用）'
      placeQuotePreview(box, rect)
    }).catch(() => {
      if (token !== quoteHoverToken || !chip.isConnected) return
      box.dataset.state = 'error'
      body.textContent = '引用内容加载失败'
    })
  }, 100)
}

function createChipEl(chip: ChipRef, getQuoteLoader: () => QuoteLoader | null): HTMLSpanElement {
  const el = document.createElement('span')
  el.className = 'input-chip'
  el.contentEditable = 'false'
  el.dataset.chip = ''
  el.dataset.kind = chip.kind
  el.dataset.value = chip.value
  // doc chip 的 value 是 quoteId：原生 title 只会暴露无意义的 id，
  // 且与服务端快照浮层重叠。正文一律走 hover 预览，不写进 DOM 属性。
  if (chip.kind !== 'doc') el.setAttribute('title', chip.value)
  // 图标不参与 flex 布局（CSS 里绝对定位居中）：inline-flex 的基线取自第一个
  // flex item，若图标参与布局（无基线）浏览器会用它底边合成基线，卡片文字比
  // 正文高约 1.5px。只留标签作为唯一 flex item，卡片基线即文字基线。
  el.innerHTML = '<span class="input-chip-label"></span>' + chipIconHtml(chip)
  const label = el.querySelector('.input-chip-label')
  if (label) label.textContent = chipLabel(chip)
  // 三类 chip 统一交互：静止显示图标，悬浮时图标原位换成 ×（与已选专家胶囊一致）。
  // 文件 chip 之前没有删除按钮，这里补齐；它和 doc 一样只删 marker，不惊动选择状态。
  {
    const remove = document.createElement('button')
    remove.type = 'button'
    remove.className = 'input-chip-remove'
    remove.dataset.chipRemove = ''
    const verb = chip.kind === 'skill' ? '移除技能' : chip.kind === 'doc' ? '移除引用' : '移除文件'
    remove.setAttribute('aria-label', `${verb} ${chipLabel(chip)}`)
    remove.textContent = '×'
    el.appendChild(remove)
  }
  if (chip.kind === 'doc') {
    const labelEl = el.querySelector('.input-chip-label') as HTMLElement | null
    const cached = quoteLabelCache.get(chip.value)
    if (cached && labelEl) labelEl.textContent = cached
    const loader = getQuoteLoader()
    if (loader) {
      void loader(chip.value).then((data) => {
        if (!data || !labelEl || !el.isConnected) return
        const label = quoteLabelFromPreview(data.preview)
        quoteLabelCache.set(chip.value, label)
        labelEl.textContent = label
      }).catch(() => { /* 加载失败保持「文稿引用」占位，不阻塞输入 */ })
    }
    el.addEventListener('mouseenter', () => {
      const currentLoader = getQuoteLoader()
      if (currentLoader) showQuotePreview(el, chip.value, currentLoader)
    })
    el.addEventListener('mouseleave', hideQuotePreview)
  }
  return el
}

function serializeNode(node: Node): string {
  if (node.nodeType === Node.TEXT_NODE) return node.textContent ?? ''
  if (node.nodeType !== Node.ELEMENT_NODE) return ''
  const el = node as HTMLElement
  if (el.hasAttribute('data-chip')) {
    return encodeChip({
      kind: (el.dataset.kind ?? 'file') as ChipKind,
      value: el.dataset.value ?? '',
    })
  }
  if (el.hasAttribute('data-filler')) return ''
  if (el.tagName === 'BR') return '\n'
  let out = ''
  el.childNodes.forEach((child) => { out += serializeNode(child) })
  return out
}

/**
 * 触发识别口径的光标前文本：卡片按一个空格计。
 *
 * 卡片序列化成标记串会让 `/` `@` 的边界判断失真（`<|skill|x|>@a` 里 `@`
 * 前面没有空白，`@` 面板不会弹出）；浏览器还会在行尾吞掉卡片后的空格，
 * 使这个问题成为常态。把卡片视为空白即可恢复「卡片不参与触发计算」。
 */
function serializeForTrigger(node: Node): string {
  if (node.nodeType === Node.TEXT_NODE) return node.textContent ?? ''
  if (node.nodeType !== Node.ELEMENT_NODE) return ''
  const el = node as HTMLElement
  if (el.hasAttribute('data-chip')) return ' '
  if (el.hasAttribute('data-filler')) return ''
  if (el.tagName === 'BR') return '\n'
  let out = ''
  el.childNodes.forEach((child) => { out += serializeForTrigger(child) })
  return out
}

/** 光标偏移口径的文本长度：文本按字符算，<br> 记 1，卡片不占位 */
function textLength(node: Node): number {
  if (node.nodeType === Node.TEXT_NODE) return (node.textContent ?? '').length
  if (node.nodeType !== Node.ELEMENT_NODE) return 0
  const el = node as HTMLElement
  if (el.hasAttribute('data-chip') || el.hasAttribute('data-filler')) return 0
  if (el.tagName === 'BR') return 1
  let len = 0
  el.childNodes.forEach((child) => { len += textLength(child) })
  return len
}

interface TextRun { node: Text; start: number; end: number }

function textRuns(root: HTMLElement): TextRun[] {
  const runs: TextRun[] = []
  let offset = 0
  const walk = (node: Node) => {
    if (node.nodeType === Node.TEXT_NODE) {
      const text = node as Text
      const len = text.data.length
      runs.push({ node: text, start: offset, end: offset + len })
      offset += len
      return
    }
    if (node.nodeType !== Node.ELEMENT_NODE) return
    const el = node as HTMLElement
    if (el.hasAttribute('data-chip') || el.hasAttribute('data-filler')) return
    if (el.tagName === 'BR') { offset += 1; return }
    el.childNodes.forEach(walk)
  }
  root.childNodes.forEach(walk)
  return runs
}

function pointAtOffset(root: HTMLElement, target: number): { node: Node; offset: number } | null {
  for (const run of textRuns(root)) {
    if (target <= run.start) return { node: run.node, offset: 0 }
    if (target <= run.end) return { node: run.node, offset: target - run.start }
  }
  return null
}

function textLengthBeforePoint(root: HTMLElement, node: Node, offset: number): number {
  const range = document.createRange()
  range.selectNodeContents(root)
  range.setEnd(node, offset)
  const frag = range.cloneContents()
  const holder = document.createElement('div')
  holder.appendChild(frag)
  return textLength(holder)
}

const RichInput = forwardRef<RichInputHandle, RichInputProps>(function RichInput(
  { value, placeholder, disabled = false, className, onChange, onSubmit, submitOnEnter = true, minLines = DEFAULT_MIN_LINES, onCaretChange, onKeyDown, onPasteFiles, onChipRemove, loadQuotePreview },
  ref,
) {
  const editorRef = useRef<HTMLDivElement>(null)
  const lastValueRef = useRef(value)
  /** 最后一次落在编辑区内的选区（失焦后仍可用于插入/删除） */
  const lastRangeRef = useRef<Range | null>(null)
  const composingRef = useRef(false)
  const onChangeRef = useRef(onChange)
  const onSubmitRef = useRef(onSubmit)
  const onCaretChangeRef = useRef(onCaretChange)
  const onKeyDownRef = useRef(onKeyDown)
  const onPasteFilesRef = useRef(onPasteFiles)
  const onChipRemoveRef = useRef(onChipRemove)
  const loadQuotePreviewRef = useRef(loadQuotePreview)
  onChangeRef.current = onChange
  onSubmitRef.current = onSubmit
  onCaretChangeRef.current = onCaretChange
  onKeyDownRef.current = onKeyDown
  onPasteFilesRef.current = onPasteFiles
  onChipRemoveRef.current = onChipRemove
  // loader 每次渲染都可能换身份；chip  DOM 是手工构建的，经 ref 读最新版本，
  // 避免为了换一个回调就重建整个编辑器并丢掉光标。
  loadQuotePreviewRef.current = loadQuotePreview
  const getQuoteLoader = useCallback(() => loadQuotePreviewRef.current ?? null, [])

  // 输入框卸载（切换会话 / landing↔normal）时收掉残留浮层与定时器。
  useEffect(() => () => hideQuotePreview(), [])

  const resize = useCallback(() => {
    const el = editorRef.current
    if (!el) return
    el.style.height = 'auto'
    const scrollH = el.scrollHeight
    el.style.height = `${Math.min(Math.max(scrollH, minHeightOf(el, minLines)), MAX_HEIGHT)}px`
    el.style.overflowY = scrollH > MAX_HEIGHT ? 'auto' : 'hidden'
  }, [minLines])

  /** 光标前文本（触发识别口径：卡片按空格计，见 serializeForTrigger） */
  const caretTextBefore = useCallback((el: HTMLElement, range: Range): string => {
    const pre = range.cloneRange()
    pre.selectNodeContents(el)
    pre.setEnd(range.startContainer, range.startOffset)
    const holder = document.createElement('div')
    holder.appendChild(pre.cloneContents())
    return serializeForTrigger(holder)
  }, [])

  /** 当前编辑区内选区；焦点在面板等其他控件时只使用最后保存的光标。 */
  const currentRange = useCallback((el: HTMLElement): Range | null => {
    if (document.activeElement === el) {
      const sel = window.getSelection()
      if (sel && sel.rangeCount > 0) {
        const range = sel.getRangeAt(0)
        if (el.contains(range.startContainer)) return range
      }
    }
    const saved = lastRangeRef.current
    if (saved && el.contains(saved.startContainer)) return saved
    return null
  }, [])

  /** 选区只在编辑区有焦点时写回，避免抢走面板搜索框的选区 */
  const applyRange = useCallback((el: HTMLElement, range: Range) => {
    if (document.activeElement === el) {
      const sel = window.getSelection()
      sel?.removeAllRanges()
      sel?.addRange(range)
    }
    lastRangeRef.current = range.cloneRange()
  }, [])

  const emitCaret = useCallback(() => {
    const el = editorRef.current
    if (!el) return
    const range = currentRange(el)
    if (!range) return
    lastRangeRef.current = range.cloneRange()
    onCaretChangeRef.current?.(caretTextBefore(el, range))
  }, [caretTextBefore, currentRange])

  const emit = useCallback(() => {
    const el = editorRef.current
    if (!el) return ''
    resize()
    let next = serializeNode(el)
    // 浏览器删空 contenteditable 后常残留一个 <br>（序列化为 "\n"）：
    // 不清掉会让受控值永远非空，placeholder 再也回不来。
    if (!next.trim()) {
      el.textContent = ''
      next = ''
    }
    lastValueRef.current = next
    el.dataset.empty = next ? 'false' : 'true'
    onChangeRef.current(next)
    emitCaret()
    return next
  }, [resize, emitCaret])

  const ensureFiller = useCallback(() => {
    const el = editorRef.current
    if (!el) return
    el.querySelectorAll('[data-filler]').forEach((node) => node.remove())
    // Range.insertNode 在文本末尾插入时会分裂出空文本节点，它会让「末尾是否 br」
    // 判断失效，先清掉（空节点不承载光标内容，删除无副作用）。
    let last = el.lastChild
    while (last && last.nodeType === Node.TEXT_NODE && !(last.textContent ?? '')) {
      const prev = last.previousSibling
      last.remove()
      last = prev
    }
    if (!last) return
    // 末尾是换行时必须补一个占位 br，否则浏览器把最后一个 br 当作行尾占位符，
    // 继续输入的字符会跑到换行之前。
    if (last.nodeName === 'BR') {
      const filler = document.createElement('br')
      filler.setAttribute('data-filler', '')
      el.appendChild(filler)
    }
  }, [])

  const appendText = useCallback((parent: Node, text: string) => {
    const lines = text.split('\n')
    lines.forEach((line, i) => {
      if (i > 0) parent.appendChild(document.createElement('br'))
      if (line) parent.appendChild(document.createTextNode(line))
    })
  }, [])

  /** 用标记串重建整个编辑器（外部 value 变化时的唯一入口） */
  const rebuild = useCallback((text: string) => {
    const el = editorRef.current
    if (!el) return
    const frag = document.createDocumentFragment()
    for (const seg of splitMarkers(text)) {
      if (seg.type === 'text') appendText(frag, seg.text)
      else frag.appendChild(createChipEl(seg.chip, getQuoteLoader))
    }
    el.textContent = ''
    el.appendChild(frag)
    // 受控值以换行结尾时同理：末尾 <br> 需要占位 br，否则后续输入会跑到换行之前
    ensureFiller()
    lastValueRef.current = text
    lastRangeRef.current = null
    el.dataset.empty = text.trim() ? 'false' : 'true'
    resize()
  }, [appendText, ensureFiller, resize, getQuoteLoader])

  const placeCaretAtEnd = useCallback(() => {
    const el = editorRef.current
    if (!el) return
    const range = document.createRange()
    range.selectNodeContents(el)
    range.collapse(false)
    const sel = window.getSelection()
    sel?.removeAllRanges()
    sel?.addRange(range)
  }, [])

  // 外部 value 变化（发送后清空 / 提示词优化 / 语音识别）才重建 DOM；
  // 自身输入触发的 onChange 与 lastValueRef 相等，不重建，光标不跳。
  useEffect(() => {
    if (value === lastValueRef.current) return
    if (composingRef.current) return
    const el = editorRef.current
    const focused = !!el && document.activeElement === el
    rebuild(value)
    if (focused) {
      placeCaretAtEnd()
      emitCaret()
    }
  }, [value, rebuild, placeCaretAtEnd, emitCaret])

  // 首次挂载 / 无历史值时同步一次（避免受控值为初始文本时空白）
  useEffect(() => {
    const el = editorRef.current
    if (!el) return
    if (el.childNodes.length === 0) rebuild(value)
  }, [rebuild, value])

  // 光标移动（方向键、点击、拖选）不触发 input，需单独同步触发面板
  useEffect(() => {
    const handler = () => {
      if (document.activeElement !== editorRef.current) return
      emitCaret()
    }
    document.addEventListener('selectionchange', handler)
    return () => document.removeEventListener('selectionchange', handler)
  }, [emitCaret])

  const insertLineBreak = useCallback(() => {
    const el = editorRef.current
    if (!el) return
    const range = currentRange(el) ?? (() => {
      const r = document.createRange()
      r.selectNodeContents(el)
      r.collapse(false)
      return r
    })()
    range.deleteContents()
    const br = document.createElement('br')
    range.insertNode(br)
    const after = document.createRange()
    after.setStartAfter(br)
    after.collapse(true)
    ensureFiller()
    applyRange(el, after)
    emit()
  }, [applyRange, currentRange, emit, ensureFiller])

  const deleteBeforeCaret = useCallback((length: number) => {
    const el = editorRef.current
    if (!el || length <= 0) return el ? serializeNode(el) : ''
    const range = currentRange(el)
    if (!range) return serializeNode(el)
    if (!range.collapsed) {
      range.deleteContents()
    }
    const caret = textLengthBeforePoint(el, range.startContainer, range.startOffset)
    const target = Math.max(0, caret - length)
    const start = pointAtOffset(el, target)
    if (!start) return serializeNode(el)
    const del = document.createRange()
    del.setStart(start.node, start.offset)
    del.setEnd(range.startContainer, range.startOffset)
    del.deleteContents()
    const after = document.createRange()
    after.setStart(start.node, start.offset)
    after.collapse(true)
    applyRange(el, after)
    return emit()
  }, [applyRange, currentRange, emit])

  const insertChip = useCallback((chip: ChipRef) => {
    const el = editorRef.current
    if (!el) return ''
    // 同一张卡片只保留一个：技能/专家/文件都可叠加，重复插入没有意义。
    const duplicated = Array.from(el.querySelectorAll<HTMLElement>('[data-chip]'))
      .some((node) => node.dataset.kind === chip.kind && node.dataset.value === chip.value)
    if (duplicated) return serializeNode(el)
    let range = currentRange(el)
    if (!range) {
      range = document.createRange()
      range.selectNodeContents(el)
      range.collapse(false)
    }
    range.deleteContents()
    const chipEl = createChipEl(chip, getQuoteLoader)
    range.insertNode(chipEl)
    const space = document.createTextNode(' ')
    chipEl.parentNode?.insertBefore(space, chipEl.nextSibling)
    const after = document.createRange()
    after.setStartAfter(space)
    after.collapse(true)
    applyRange(el, after)
    return emit()
  }, [applyRange, currentRange, emit, getQuoteLoader])

  const removeChip = useCallback((kind: ChipKind, value: string) => {
    const el = editorRef.current
    if (!el) return ''
    const target = Array.from(el.querySelectorAll<HTMLElement>('[data-chip]'))
      .find((node) => node.dataset.kind === kind && node.dataset.value === value)
    if (!target) return serializeNode(el)
    // 卡片插入时带了一个尾随空格，整体移除避免留下双空格。
    // 不动光标：多数调用方（面板取消勾选）焦点不在卡片处，移动光标会打断输入。
    const next = target.nextSibling
    if (next && next.nodeType === Node.TEXT_NODE && (next.textContent ?? '').startsWith(' ')) {
      next.textContent = (next.textContent ?? '').slice(1)
    }
    target.remove()
    return emit()
  }, [emit])

  /** 光标紧邻卡片时整卡删除；返回是否已处理 */
  const removeAdjacentChip = useCallback((direction: 'backward' | 'forward'): boolean => {
    const el = editorRef.current
    const sel = window.getSelection()
    if (!el || !sel || sel.rangeCount === 0 || !sel.isCollapsed) return false
    const range = sel.getRangeAt(0)
    if (!el.contains(range.startContainer)) return false
    const { startContainer, startOffset } = range
    let neighbor: Node | null = null
    if (startContainer.nodeType === Node.ELEMENT_NODE) {
      neighbor = direction === 'backward'
        ? startContainer.childNodes[startOffset - 1] ?? null
        : startContainer.childNodes[startOffset] ?? null
    } else if (direction === 'backward' ? startOffset === 0 : startOffset === (startContainer.textContent ?? '').length) {
      neighbor = direction === 'backward' ? startContainer.previousSibling : startContainer.nextSibling
    }
    if (!neighbor || neighbor.nodeType !== Node.ELEMENT_NODE) return false
    const chipEl = neighbor as HTMLElement
    if (!chipEl.hasAttribute('data-chip')) return false
    if (chipEl.dataset.kind === 'skill' && onChipRemoveRef.current) {
      onChipRemoveRef.current({ kind: 'skill', value: chipEl.dataset.value ?? '' })
      return true
    }
    const parent = chipEl.parentNode
    if (!parent) return false
    const index = Array.prototype.indexOf.call(parent.childNodes, chipEl)
    const next = chipEl.nextSibling
    if (next && next.nodeType === Node.TEXT_NODE && (next.textContent ?? '').startsWith(' ')) {
      next.textContent = (next.textContent ?? '').slice(1)
    }
    chipEl.remove()
    const after = document.createRange()
    after.setStart(parent, Math.min(Math.max(index, 0), parent.childNodes.length))
    after.collapse(true)
    sel.removeAllRanges()
    sel.addRange(after)
    emit()
    return true
  }, [emit])

  const restoreFocus = useCallback(() => {
    const el = editorRef.current
    if (!el) return
    const saved = lastRangeRef.current
    el.focus()
    if (saved && el.contains(saved.startContainer)) {
      const sel = window.getSelection()
      sel?.removeAllRanges()
      sel?.addRange(saved)
      // focus 事件可能已把浏览器的默认起始选区写回 lastRangeRef；
      // 恢复后必须以显式还原的 Range 为准。
      lastRangeRef.current = saved.cloneRange()
      emitCaret()
    } else {
      placeCaretAtEnd()
      emitCaret()
    }
  }, [emitCaret, placeCaretAtEnd])

  useImperativeHandle(ref, () => ({
    focus: restoreFocus,
    focusEnd: () => {
      const el = editorRef.current
      if (!el) return
      el.focus()
      placeCaretAtEnd()
      emitCaret()
    },
    blur: () => editorRef.current?.blur(),
    getValue: () => (editorRef.current ? serializeNode(editorRef.current) : ''),
    insertChip,
    removeChip,
    deleteBeforeCaret,
  }), [deleteBeforeCaret, emitCaret, insertChip, placeCaretAtEnd, removeChip, restoreFocus])

  const handleInput = useCallback(() => {
    if (composingRef.current) {
      // 输入法组字期间浏览器已把拼音写进 DOM，但这里不同步给受控值（避免半成品
      // 文本流到上层）；占位符与高度仍要按当前 DOM 刷新，否则 placeholder 会和
      // 正在输入的组字文本叠在一起。
      const el = editorRef.current
      if (el) {
        el.dataset.empty = serializeNode(el).trim() ? 'false' : 'true'
        resize()
      }
      return
    }
    emit()
  }, [emit, resize])

  const handleKeyDown = useCallback((e: React.KeyboardEvent<HTMLDivElement>) => {
    if (e.nativeEvent.isComposing || composingRef.current) return
    if (onKeyDownRef.current?.(e)) {
      e.preventDefault()
      return
    }
    if (e.key === 'Enter') {
      if (e.repeat) return
      e.preventDefault()
      if (e.shiftKey || submitOnEnter === false) insertLineBreak()
      else onSubmitRef.current?.()
      return
    }
    if (e.key === 'Backspace' && removeAdjacentChip('backward')) {
      e.preventDefault()
      return
    }
    if (e.key === 'Delete' && removeAdjacentChip('forward')) {
      e.preventDefault()
    }
  }, [insertLineBreak, removeAdjacentChip, submitOnEnter])

  const handlePaste = useCallback((e: React.ClipboardEvent<HTMLDivElement>) => {
    const dt = e.clipboardData
    if (!dt) return
    const files: File[] = []
    for (const item of dt.items) {
      if (item.kind === 'file') {
        const file = item.getAsFile()
        if (file) files.push(file)
      }
    }
    // 粘贴内容一律按纯文本写入，杜绝外部 HTML 污染正文结构
    e.preventDefault()
    if (files.length > 0) onPasteFilesRef.current?.(files)
    const text = dt.getData('text/plain').replace(/\r\n?/g, '\n')
    if (!text) return
    const sel = window.getSelection()
    if (!sel || sel.rangeCount === 0) return
    const range = sel.getRangeAt(0)
    range.deleteContents()
    const frag = document.createDocumentFragment()
    appendText(frag, text)
    const lastNode = frag.lastChild
    range.insertNode(frag)
    if (lastNode) {
      const after = document.createRange()
      after.setStartAfter(lastNode)
      after.collapse(true)
      // 与 Shift+Enter 同理：粘贴内容以换行结尾时，末尾的 <br> 会被浏览器当成
      // 行尾占位符，后续输入的字符会跑到换行之前，必须补一个 filler br。
      ensureFiller()
      sel.removeAllRanges()
      sel.addRange(after)
    }
    emit()
  }, [appendText, emit, ensureFiller])

  return (
    <div
      ref={editorRef}
      className={`rich-input ${className}`}
      contentEditable={!disabled}
      suppressContentEditableWarning
      role="textbox"
      aria-multiline="true"
      aria-label={placeholder}
      data-placeholder={placeholder}
      data-empty={value.trim() ? 'false' : 'true'}
      onInput={handleInput}
      onMouseDown={(e) => {
        if ((e.target as HTMLElement).closest('[data-chip-remove]')) e.stopPropagation()
      }}
      onClick={(e) => {
        const remove = (e.target as HTMLElement).closest('[data-chip-remove]')
        const chipEl = remove?.closest('[data-chip]') as HTMLElement | null
        if (!chipEl) return
        e.preventDefault()
        if (chipEl.dataset.kind === 'skill') {
          onChipRemoveRef.current?.({ kind: 'skill', value: chipEl.dataset.value ?? '' })
        } else {
          // doc / file 卡片都是本地 marker，直接删 DOM，不惊动外部选择状态
          removeChip(chipEl.dataset.kind as ChipKind, chipEl.dataset.value ?? '')
        }
        restoreFocus()
      }}
      onKeyDown={handleKeyDown}
      onPaste={handlePaste}
      // 拖入的文本/HTML 不允许浏览器直接插入（会污染正文结构）；
      // 文件拖拽仍由外层 form 的 onDrop 处理（事件继续冒泡）
      onDrop={(e) => e.preventDefault()}
      onCompositionStart={() => { composingRef.current = true }}
      onCompositionEnd={() => {
        composingRef.current = false
        emit()
      }}
      onFocus={() => emitCaret()}
    />
  )
})

export default RichInput
