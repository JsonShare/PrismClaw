import { useCallback, useEffect, useRef, useState } from 'react'
import { DocxEditor, type DocxEditorRef } from '@eigenpal/docx-editor-react'
import '@eigenpal/docx-editor-react/styles.css'
import {
  ChevronLeft,
  ChevronRight,
  FileWarning,
  Loader2,
  MessageSquare,
  MoveHorizontal,
  ZoomIn,
  ZoomOut,
} from 'lucide-react'
import { useResolvedTheme } from '../../../hooks/useResolvedTheme'

interface DocxPreviewProps {
  file: File | Blob
  fileName: string
  className?: string
  /** 初始是否展开右侧批注栏，默认展开 */
  defaultCommentsOpen?: boolean
}

const ZOOM_MIN = 0.5
const ZOOM_MAX = 2.5
const ZOOM_STEP = 0.1
/** 页面左右各留的呼吸边距（px），与 `.paged-editor__pages` 的内边距对齐 */
const PAGE_GUTTER = 24
/** A4 页面在 100% 下的宽度（px）。用于估算窄面板下还放不放得下批注栏 */
const PAGE_WIDTH_AT_100 = 816
/**
 * 能同时容纳「页面 + 批注栏」的最小面板宽度。
 *
 * 页面缩到下限 50% 时占 408，批注栏固定 340，加两侧留白 ≈ 796。窄于此就只能
 * 二选一：留着批注栏会把正文挤出去，留着正文会把批注栏裁掉。此时不提供库内
 * 批注栏，修订仍以正文里的下划线 / 删除线呈现。
 */
const SIDEBAR_MIN_PANEL = PAGE_WIDTH_AT_100 * ZOOM_MIN + 340 + PAGE_GUTTER * 2

/**
 * `.docx` 预览：交给 `@eigenpal/docx-editor` 渲染。
 *
 * 与 file-viewer 的 docx 渲染（docx-preview fork）相比，有两个本质差别：
 * - 按 Word 的页面模型分页排版，页眉页脚与分页位置是真实的；
 * - 修订（w:ins / w:del）与批注是编辑器原生能力，`suggesting` 模式即 Word
 *   的「所有标记」视图，还自带右侧批注/修订卡片。
 *
 * 只读预览用 `readOnly` + `mode="suggesting"`：readOnly 会隐藏工具栏和标尺
 * （预览不需要），suggesting 才能把修订渲染成标记而不是接受后的正文。
 */
export function DocxPreview({
  file,
  fileName,
  className,
  defaultCommentsOpen = true,
}: DocxPreviewProps) {
  const theme = useResolvedTheme()
  const editorRef = useRef<DocxEditorRef | null>(null)
  const wrapperRef = useRef<HTMLDivElement | null>(null)

  const [error, setError] = useState<string | null>(null)
  const [ready, setReady] = useState(false)
  const [page, setPage] = useState(1)
  const [totalPages, setTotalPages] = useState(0)
  const [zoom, setZoom] = useState(1)
  const [commentsOpen, setCommentsOpen] = useState(defaultCommentsOpen)
  /** 是否处于「适应宽度」：用户一旦手动缩放就退出，之后不再自动干预 */
  const [autoFit, setAutoFit] = useState(true)
  const [panelWidth, setPanelWidth] = useState(0)

  // 编辑器以 documentBuffer 作为挂载输入，换文件需要重建实例；
  // Blob 没有稳定 id，用「文件名 + 字节数 + MIME」做键，覆盖实际切换场景。
  const instanceKey = `${fileName}:${file.size}:${file.type}`

  useEffect(() => {
    setError(null)
    setReady(false)
    setPage(1)
    setTotalPages(0)
    setZoom(1)
  }, [instanceKey])

  // 翻页与缩放的当前值只能从 ref 读（组件没有 onPageChange / onZoomChange）。
  // 两个 getter 只是读组件内部 state，开销可以忽略，因此用 200ms 轮询：
  // 分页在挂载后约 300ms 才稳定（首帧 getTotalPages() 会返回 1），轮询快一点
  // 能把「1 / 1 页」的假象压到一两帧内，滚动翻页时页码也更跟手。
  useEffect(() => {
    if (!ready) return
    const sync = () => {
      const ref = editorRef.current
      if (!ref) return
      const nextPage = ref.getCurrentPage()
      const nextTotal = ref.getTotalPages()
      if (Number.isFinite(nextPage) && nextPage > 0) setPage(nextPage)
      if (Number.isFinite(nextTotal) && nextTotal > 0) setTotalPages(nextTotal)
      const nextZoom = ref.getZoom()
      if (Number.isFinite(nextZoom) && nextZoom > 0) setZoom(nextZoom)
    }
    sync()
    const timer = window.setInterval(sync, 200)
    return () => window.clearInterval(timer)
  }, [ready])

  const goPage = useCallback((delta: number) => {
    const ref = editorRef.current
    if (!ref) return
    const target = Math.min(Math.max(1, ref.getCurrentPage() + delta), ref.getTotalPages() || 1)
    ref.scrollToPage(target)
    setPage(target)
  }, [])

  /**
   * 算出「让整页宽度刚好放进可视区」所需的缩放比。
   *
   * 组件没有 fit-to-width API，只能自己量：A4 页面在 100% 下约 816px，而预览
   * 面板实际宽度是 460–960（右侧栏还会再吃掉 340px），100% 必然横向溢出——
   * 页面被裁、批注栏被顶到面板外。所以量 `.layout-page` 的当前宽度除以当前
   * 缩放比，反推 100% 的原始宽度，再用可用宽度去除。
   */
  const measureFitZoom = useCallback(() => {
    const wrapper = wrapperRef.current
    const editor = editorRef.current
    if (!wrapper || !editor) return null
    const pageEl = wrapper.querySelector<HTMLElement>('.layout-page')
    if (!pageEl) return null
    const zoomNow = editor.getZoom() || 1
    const pageWidth = pageEl.getBoundingClientRect().width / zoomNow
    if (!Number.isFinite(pageWidth) || pageWidth <= 0) return null
    const sidebar = wrapper.querySelector<HTMLElement>('.docx-unified-sidebar')
    const sidebarWidth = sidebar ? sidebar.getBoundingClientRect().width : 0
    const available = wrapper.clientWidth - sidebarWidth - PAGE_GUTTER * 2
    if (available <= 0) return null
    return available / pageWidth
  }, [])

  /** 适应宽度：只缩小不放大（放大到 100% 以上会让正文看起来像被放大镜怼住） */
  const applyFitWidth = useCallback(() => {
    const target = measureFitZoom()
    if (target == null) return
    const clamped = Math.min(1, Math.max(ZOOM_MIN, Math.round(target * 100) / 100))
    editorRef.current?.setZoom(clamped)
    setZoom(clamped)
  }, [measureFitZoom])

  // 就绪后、批注栏开合后各适配一次。批注栏有宽度过渡动画，量早了会拿到旧宽度，
  // 所以帧后量一次、过渡结束再补量一次。
  useEffect(() => {
    if (!ready || !autoFit) return
    const raf = requestAnimationFrame(() => applyFitWidth())
    const timer = window.setTimeout(() => applyFitWidth(), 260)
    return () => {
      cancelAnimationFrame(raf)
      window.clearTimeout(timer)
    }
  }, [ready, autoFit, commentsOpen, applyFitWidth])

  // 面板拖动改宽时保持适应宽度（拖动只改 CSS 变量，靠 ResizeObserver 感知）
  useEffect(() => {
    const wrapper = wrapperRef.current
    if (!wrapper || !ready || !autoFit) return
    let raf = 0
    const observer = new ResizeObserver(() => {
      cancelAnimationFrame(raf)
      raf = requestAnimationFrame(() => applyFitWidth())
    })
    observer.observe(wrapper)
    return () => {
      cancelAnimationFrame(raf)
      observer.disconnect()
    }
  }, [ready, autoFit, applyFitWidth])

  // 面板宽度决定批注栏能不能并排放下（右栏本身可拖动改宽）
  useEffect(() => {
    const wrapper = wrapperRef.current
    if (!wrapper) return
    const update = () => setPanelWidth(wrapper.clientWidth)
    update()
    const observer = new ResizeObserver(update)
    observer.observe(wrapper)
    return () => observer.disconnect()
  }, [])

  const sidebarFits = panelWidth >= SIDEBAR_MIN_PANEL
  // 面板窄到放不下时强制关栏。不能只靠 state：库关闭后仍会把自己的状态回报上来，
  // 会把 state 弹回 true，所以这里直接派生交给编辑器的值，state 只记用户意愿。
  const sidebarOpen = sidebarFits && commentsOpen

  /**
   * 缩放后把页面摆回可视区中央，必要时再把批注栏也拉进来。
   *
   * 库把外层容器的 `min-width` 写死成「页面宽度未缩放值 + 侧栏 340 + 边距」，既不随
   * 缩放变，也不会自动居中到面板——面板窄于它时页面就会左右被裁。所以在适配缩放
   * 之后自己算：先把页面中心对齐到可视区中心；若批注栏右缘还在面板外、且滚过去
   * 不会把页面左缘顶出去，再补一段横向滚动把卡片露出来。正文始终优先。
   */
  const alignScroll = useCallback(() => {
    const wrapper = wrapperRef.current
    const scroller = wrapper?.querySelector<HTMLElement>('.docx-editor__scroll-container')
    const pageEl = wrapper?.querySelector<HTMLElement>('.layout-page')
    if (!scroller || !pageEl) return

    const center = () => {
      const view = scroller.getBoundingClientRect()
      const page = pageEl.getBoundingClientRect()
      scroller.scrollLeft += page.left - view.left - (scroller.clientWidth - page.width) / 2
    }

    center()
    const sidebar = wrapper?.querySelector<HTMLElement>('.docx-unified-sidebar')
    if (!sidebar) return
    const view = scroller.getBoundingClientRect()
    const overflow = sidebar.getBoundingClientRect().right - view.right
    if (overflow <= 1) return
    if (pageEl.getBoundingClientRect().left - overflow < view.left - 1) return
    scroller.scrollLeft += overflow
  }, [])

  // 只有「适应宽度」模式才自动摆位：用户手动缩放时不去抢他的滚动位置
  useEffect(() => {
    if (!ready || !autoFit) return
    const timer = window.setTimeout(() => alignScroll(), 320)
    return () => window.clearTimeout(timer)
  }, [ready, autoFit, commentsOpen, sidebarOpen, zoom, alignScroll])

  const applyZoom = useCallback((next: number) => {
    const clamped = Math.min(ZOOM_MAX, Math.max(ZOOM_MIN, Math.round(next * 100) / 100))
    setAutoFit(false)
    editorRef.current?.setZoom(clamped)
    setZoom(clamped)
  }, [])

  const fitToWidth = useCallback(() => {
    setAutoFit(true)
    applyFitWidth()
  }, [applyFitWidth])

  return (
    <div
      ref={wrapperRef}
      className={`docx-preview flex h-full w-full min-h-0 flex-col bg-[var(--c-surface)] ${className ?? ''}`}
    >
      <div className="relative min-h-0 flex-1">
        {error ? (
          <div className="grid h-full place-items-center px-6">
            <div className="flex w-full max-w-[320px] flex-col items-center text-center">
              <div className="flex h-14 w-14 items-center justify-center rounded-[14px] border border-[var(--c-border)] bg-[var(--c-surface-2)]">
                <FileWarning size={24} className="text-[var(--c-warning)]" />
              </div>
              <div className="mt-5 text-[length:var(--fs-md)] font-semibold text-[var(--c-text)]">
                无法打开这个 Word 文档
              </div>
              <p className="mt-1.5 text-[length:var(--fs-sm)] leading-6 text-[var(--c-text-secondary)]">
                {error}
              </p>
            </div>
          </div>
        ) : (
          <>
            <DocxEditor
              key={instanceKey}
              ref={editorRef}
              documentBuffer={file}
              documentName={fileName}
              documentNameEditable={false}
              readOnly
              mode="suggesting"
              showToolbar={false}
              showFileOpen={false}
              showHelpMenu={false}
              showZoomControl={false}
              showOutline={false}
              showOutlineButton={false}
              colorMode={theme}
              commentsSidebarOpen={sidebarOpen}
              onCommentsSidebarOpenChange={(open) => {
                if (sidebarFits) setCommentsOpen(open)
              }}
              onEditorViewReady={() => setReady(true)}
              onError={(e) => setError(e.message)}
              className="h-full"
            />
            {!ready && (
              <div className="absolute inset-0 grid place-items-center bg-[var(--c-surface)]">
                <div className="flex flex-col items-center gap-3">
                  <Loader2 size={20} className="animate-spin text-[var(--c-text-secondary)]" />
                  <span className="text-[length:var(--fs-sm)] text-[var(--c-text-secondary)]">
                    正在排版 Word 文档…
                  </span>
                </div>
              </div>
            )}
          </>
        )}
      </div>

      {!error && (
        <div className="flex shrink-0 items-center gap-2 border-t border-[var(--c-border)]/30 bg-[var(--c-surface-2)]/60 px-3 py-1.5">
          <span className="select-none text-[length:var(--fs-sm)] tabular-nums text-[var(--c-text-secondary)]/70">
            {totalPages > 0 ? `${page} / ${totalPages} 页` : '— / — 页'}
          </span>

          <div className="ml-auto flex items-center gap-0.5">
            <button
              type="button"
              onClick={() => goPage(-1)}
              disabled={page <= 1}
              className="btn btn-icon btn-ghost disabled:opacity-30"
              title="上一页"
            >
              <ChevronLeft size={15} />
            </button>
            <button
              type="button"
              onClick={() => goPage(1)}
              disabled={totalPages === 0 || page >= totalPages}
              className="btn btn-icon btn-ghost disabled:opacity-30"
              title="下一页"
            >
              <ChevronRight size={15} />
            </button>

            <span className="mx-1 h-3 w-px bg-[var(--c-border)]/50" />

            <button
              type="button"
              onClick={fitToWidth}
              className={`btn btn-icon btn-ghost ${autoFit ? 'text-[var(--c-accent)]' : ''}`}
              aria-pressed={autoFit}
              title="适应宽度"
            >
              <MoveHorizontal size={15} />
            </button>

            <button
              type="button"
              onClick={() => applyZoom(zoom - ZOOM_STEP)}
              disabled={zoom <= ZOOM_MIN + 1e-6}
              className="btn btn-icon btn-ghost disabled:opacity-30"
              title="缩小"
            >
              <ZoomOut size={15} />
            </button>
            <button
              type="button"
              onClick={() => applyZoom(1)}
              className="btn btn-ghost h-6 min-w-[46px] px-1 text-[length:var(--fs-sm)] tabular-nums"
              title="恢复 100%"
            >
              {Math.round(zoom * 100)}%
            </button>
            <button
              type="button"
              onClick={() => applyZoom(zoom + ZOOM_STEP)}
              disabled={zoom >= ZOOM_MAX - 1e-6}
              className="btn btn-icon btn-ghost disabled:opacity-30"
              title="放大"
            >
              <ZoomIn size={15} />
            </button>

            {sidebarFits && (
              <>
                <span className="mx-1 h-3 w-px bg-[var(--c-border)]/50" />
                <button
                  type="button"
                  onClick={() => setCommentsOpen((v) => !v)}
                  className={`btn btn-icon btn-ghost ${sidebarOpen ? 'text-[var(--c-accent)]' : ''}`}
                  aria-pressed={sidebarOpen}
                  title={sidebarOpen ? '隐藏批注与修订' : '显示批注与修订'}
                >
                  <MessageSquare size={15} />
                </button>
              </>
            )}
          </div>
        </div>
      )}
    </div>
  )
}
