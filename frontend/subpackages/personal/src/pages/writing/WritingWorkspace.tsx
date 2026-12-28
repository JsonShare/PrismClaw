/**
 * 写作工作区 —— 顶栏 + 编辑栏 + 预览栏 + 两个抽屉。
 *
 * 权威：工作台元数据信封（`workbench-data.json`）由 `renameArticle` / `updateMeta` 经核心受控通道写；
 * `article.md` 正文由 `createArticleSaver` 写，AI 交接后核心 agent loop 也会直接改工作区根 `article.md`，
 * 返回写作页时本组件重新 `loadArticle` 把修改带回。本组件只持有视图状态并把编辑内容交给 saver。
 */

import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import type { KeyboardEvent as ReactKeyboardEvent } from 'react'
import { ENVELOPE_NAME_MAX } from '@/lib/workbenchEnvelope'
import { ApiError, fileRawUrl } from '../../api/client'
import {
  DEFAULT_DENSITY,
  DEFAULT_TEMPLATE_ID,
  createArticleSaver,
  loadArticle,
  renameArticle,
  updateMeta,
} from '../../lib/articleStore'
import { readingMinutes, wordCount } from '../../lib/articleMeta'
import { copyRich } from '../../lib/copyRich'
import { renderArticle } from '../../render/renderArticle'
import type { TemplateCategoryFilter } from '../../templates/categories'
import { tplOf } from '../../templates/templates'
import type {
  ArticleMeta,
  Density,
  SaveState,
  ViewMode,
  WritingTemplate,
} from '../../types/writing'
import { AiDrawer } from './AiDrawer'
import { EditorToolbar, insertAtCursor } from './EditorToolbar'
import { PreviewPane } from './PreviewPane'
import { TemplateDrawer } from './TemplateDrawer'
import {
  ArrowLeft,
  Check,
  Columns2,
  Copy,
  Eye,
  LoaderCircle,
  Pencil,
  SegIcons,
  Sparkles,
  TriangleAlert,
  showToast,
} from './ui'
import type { SegIconOption } from './ui'

interface WritingWorkspaceProps {
  articleId: string
  onExit: () => void
}

const VIEW_OPTIONS: ReadonlyArray<SegIconOption<ViewMode>> = [
  { value: 'split', icon: <Columns2 />, label: '分栏' },
  { value: 'edit', icon: <Pencil />, label: '仅编辑' },
  { value: 'preview', icon: <Eye />, label: '仅预览' },
]

export function WritingWorkspace({ articleId, onExit }: WritingWorkspaceProps) {
  const [meta, setMeta] = useState<ArticleMeta | null>(null)
  const [title, setTitle] = useState('')
  const [markdown, setMarkdown] = useState('')
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [truncated, setTruncated] = useState(false)
  const [viewMode, setViewMode] = useState<ViewMode>('split')
  const [saveState, setSaveState] = useState<SaveState>('saved')
  const [tplOpen, setTplOpen] = useState(false)
  const [tplCategory, setTplCategory] = useState<TemplateCategoryFilter>('全部')
  const [aiOpen, setAiOpen] = useState(false)
  // future 信封 / 域数据版本过高：只读展示正文与预览，禁用一切写操作（设计 §4.3 / §4.6）。
  const [readOnly, setReadOnly] = useState(false)
  const [readOnlyReason, setReadOnlyReason] = useState('')

  const textareaRef = useRef<HTMLTextAreaElement>(null)
  const pendingSelRef = useRef<number | null>(null)
  const saver = useMemo(() => createArticleSaver(articleId), [articleId])

  // 加载文章（meta + 正文）。
  useEffect(() => {
    let cancelled = false
    setLoading(true)
    setError(null)
    void (async () => {
      try {
        const loaded = await loadArticle(articleId)
        if (cancelled) return
        setMeta(loaded.meta)
        setTitle(loaded.meta.title)
        setMarkdown(loaded.markdown)
        setTruncated(loaded.truncated)
        setReadOnly(loaded.readOnly)
        setReadOnlyReason(loaded.readOnlyReason)
      } catch (err) {
        if (cancelled) return
        setError(err instanceof ApiError ? err.message : '加载文章失败，请重试')
      } finally {
        if (!cancelled) setLoading(false)
      }
    })()
    return () => {
      cancelled = true
    }
  }, [articleId])

  // 保存状态订阅 + 卸载落盘并释放 saver。
  useEffect(() => {
    const unsubscribe = saver.subscribe(setSaveState)
    setSaveState(saver.getState())
    return () => {
      unsubscribe()
      // 卸载即保存：返回看板、切域、重置 key 导致的卸载都 best-effort 落盘防抖窗口内的编辑；
      // flush 不依赖组件存活，失败仅停在 saver 内部 error（此时 UI 已卸载，不弹提示）。
      void saver.flush()
      saver.dispose()
    }
  }, [saver])

  // 未保存时拦截关闭/刷新。
  useEffect(() => {
    if (saveState === 'saved') return
    const handleBeforeUnload = (event: BeforeUnloadEvent) => {
      event.preventDefault()
      event.returnValue = ''
    }
    window.addEventListener('beforeunload', handleBeforeUnload)
    return () => {
      window.removeEventListener('beforeunload', handleBeforeUnload)
    }
  }, [saveState])

  // 插入片段后恢复光标位置（受控 textarea 重渲染才会落位）。
  useLayoutEffect(() => {
    const pos = pendingSelRef.current
    if (pos === null) return
    const el = textareaRef.current
    if (!el) return
    pendingSelRef.current = null
    el.focus()
    try {
      el.setSelectionRange(pos, pos)
    } catch {
      // 忽略选区设置失败
    }
  }, [markdown])

  // Esc 关闭抽屉（AI 优先于模板）。
  useEffect(() => {
    if (!aiOpen && !tplOpen) return
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.isComposing) return
      if (event.key !== 'Escape') return
      if (aiOpen) setAiOpen(false)
      else if (tplOpen) setTplOpen(false)
    }
    document.addEventListener('keydown', handleKeyDown)
    return () => {
      document.removeEventListener('keydown', handleKeyDown)
    }
  }, [aiOpen, tplOpen])

  const flushWithToast = useCallback(async (): Promise<boolean> => {
    const ok = await saver.flush()
    if (!ok) showToast('保存失败，请重试')
    return ok
  }, [saver])

  const handleBack = useCallback(async () => {
    if (await flushWithToast()) onExit()
  }, [flushWithToast, onExit])

  const handleTitleBlur = useCallback(async () => {
    if (readOnly) return
    const nextTitle = title.trim()
    if (!nextTitle) {
      setTitle(meta?.title ?? title)
      return
    }
    if (nextTitle === meta?.title) {
      setTitle(nextTitle)
      return
    }
    try {
      const next = await renameArticle(articleId, nextTitle)
      setMeta(next)
      setTitle(next.title)
    } catch {
      setTitle(meta?.title ?? title)
      showToast('标题保存失败，请重试')
    }
  }, [articleId, meta, title, readOnly])

  const handleTitleKeyDown = (event: ReactKeyboardEvent<HTMLInputElement>) => {
    if (event.key === 'Enter' && !event.nativeEvent.isComposing) {
      event.preventDefault()
      event.currentTarget.blur()
    }
  }

  const handleChange = useCallback(
    (next: string) => {
      if (readOnly) return
      setMarkdown(next)
      saver.markDirty(next)
    },
    [saver, readOnly],
  )

  const handleInsert = useCallback(
    (before: string, after: string, placeholder: string) => {
      if (readOnly) return
      const el = textareaRef.current
      if (!el) return
      const { next, pos } = insertAtCursor(el, before, after, placeholder)
      setMarkdown(next)
      saver.markDirty(next)
      pendingSelRef.current = pos
    },
    [saver, readOnly],
  )

  const handleTextareaKeyDown = (event: ReactKeyboardEvent<HTMLTextAreaElement>) => {
    // 只读态拦截所有会改正文的按键（Tab 插入 / ⌘S 保存）。
    if (readOnly) return
    if (event.key === 'Tab') {
      event.preventDefault()
      const { next, pos } = insertAtCursor(event.currentTarget, '  ', '', '')
      setMarkdown(next)
      saver.markDirty(next)
      pendingSelRef.current = pos
      return
    }
    if (event.key === 's' && (event.metaKey || event.ctrlKey)) {
      event.preventDefault()
      void flushWithToast()
    }
  }

  const handleCopy = useCallback(async () => {
    const tpl = tplOf(meta?.templateId ?? DEFAULT_TEMPLATE_ID)
    const density = meta?.density ?? DEFAULT_DENSITY
    const html = renderArticle(markdown, tpl, density, (src) =>
      src.startsWith('images/') ? fileRawUrl(articleId, src) : src,
    )
    const ok = await copyRich(html, markdown)
    showToast(
      ok
        ? '已复制富文本，可直接粘贴到公众号编辑器；图片需在公众号后台重新上传'
        : '复制失败，请重试',
    )
  }, [articleId, markdown, meta])

  const handleDensityChange = useCallback(
    async (density: Density) => {
      if (readOnly) return
      const prev = meta
      if (!prev || prev.density === density) return
      setMeta({ ...prev, density })
      try {
        const next = await updateMeta(articleId, { density })
        setMeta(next)
      } catch {
        setMeta(prev)
        showToast('保存失败，请重试')
      }
    },
    [articleId, meta, readOnly],
  )

  const handlePickTemplate = useCallback(
    (tpl: WritingTemplate) => {
      if (readOnly) return
      setTplOpen(false)
      const prev = meta
      if (prev) setMeta({ ...prev, templateId: tpl.id })
      void (async () => {
        try {
          const next = await updateMeta(articleId, { templateId: tpl.id })
          setMeta(next)
          showToast(`已应用模板：${tpl.name}`)
        } catch {
          if (prev) setMeta(prev)
          showToast('保存失败，请重试')
        }
      })()
    },
    [articleId, meta, readOnly],
  )

  const handleOpenTemplates = useCallback(() => {
    if (readOnly) return
    setAiOpen(false)
    setTplOpen(true)
  }, [readOnly])

  const handleOpenAi = useCallback(() => {
    if (readOnly) return
    setTplOpen(false)
    setAiOpen(true)
  }, [readOnly])

  const getSelection = useCallback(() => {
    const el = textareaRef.current
    if (!el) return ''
    return el.value.slice(el.selectionStart ?? 0, el.selectionEnd ?? 0)
  }, [])

  if (loading) {
    return (
      <div className="ws">
        <div className="board-empty">
          <span className="board-empty__ico">
            <LoaderCircle />
          </span>
          <b>正在加载文章…</b>
        </div>
      </div>
    )
  }

  if (error) {
    return (
      <div className="ws">
        <div className="board-empty">
          <span className="board-empty__ico">
            <TriangleAlert />
          </span>
          <b>{error}</b>
          <button type="button" className="btn" onClick={onExit}>
            返回看板
          </button>
        </div>
      </div>
    )
  }

  const activeTemplateId = meta?.templateId ?? DEFAULT_TEMPLATE_ID
  const density = meta?.density ?? DEFAULT_DENSITY
  const tpl = tplOf(activeTemplateId)

  return (
    <div className="ws">
      <div className="ws-bar">
        <button
          type="button"
          className="btn btn-sm btn-ghost ws-back"
          onClick={() => void handleBack()}
        >
          <ArrowLeft />
          看板
        </button>
        <input
          className="ws-title"
          data-title
          aria-label="文章标题"
          value={title}
          maxLength={ENVELOPE_NAME_MAX}
          readOnly={readOnly}
          onChange={(event) => setTitle(event.target.value)}
          onBlur={() => void handleTitleBlur()}
          onKeyDown={handleTitleKeyDown}
        />
        {readOnly ? (
          <span className="ws-save readonly">
            <Eye />
            只读
          </span>
        ) : (
          <SaveIndicator
            state={saveState}
            onRetry={() => {
              void flushWithToast()
            }}
          />
        )}
        <div className="ws-acts">
          <SegIcons options={VIEW_OPTIONS} value={viewMode} onChange={setViewMode} />
          {!readOnly && (
            <button type="button" className="btn btn-sm" onClick={handleOpenAi}>
              <Sparkles />
              AI 助手
            </button>
          )}
          <button type="button" className="btn btn-sm btn-primary" onClick={() => void handleCopy()}>
            <Copy />
            复制到公众号
          </button>
        </div>
      </div>

      {readOnly && (
        <div className="ws-readonly" role="status">
          <TriangleAlert />
          <span>{readOnlyReason || '当前文章为只读状态'}</span>
        </div>
      )}

      <div className={`ws-body view-${viewMode}`}>
        <div className="ed-pane">
          {!readOnly && <EditorToolbar articleId={articleId} onInsert={handleInsert} />}
          <textarea
            className="ed-area"
            data-md
            ref={textareaRef}
            spellCheck={false}
            readOnly={readOnly}
            aria-readonly={readOnly}
            placeholder="从这里开始写……"
            value={markdown}
            onChange={(event) => handleChange(event.target.value)}
            onKeyDown={handleTextareaKeyDown}
          />
          <div className="ed-foot">
            <span>Markdown</span>
            <span className="grow" />
            {!readOnly && (
              <>
                <span className="hint">
                  <span className="kbd">⌘S</span> 保存
                </span>
                <span>·</span>
              </>
            )}
            <span>
              <b>{wordCount(markdown)}</b> 字
            </span>
            <span>·</span>
            <span>
              约 <b>{readingMinutes(markdown)}</b> 分钟读完
            </span>
            {truncated && (
              <>
                <span>·</span>
                <span>正文过长，已截断显示</span>
              </>
            )}
          </div>
        </div>
        <PreviewPane
          articleId={articleId}
          markdown={markdown}
          tpl={tpl}
          density={density}
          readOnly={readOnly}
          onDensityChange={(next) => void handleDensityChange(next)}
          onOpenTemplates={handleOpenTemplates}
        />
      </div>

      <TemplateDrawer
        open={tplOpen}
        category={tplCategory}
        activeTemplateId={activeTemplateId}
        onCategoryChange={setTplCategory}
        onPick={handlePickTemplate}
        onClose={() => setTplOpen(false)}
      />
      {!readOnly && (
        <AiDrawer
          open={aiOpen}
          articleId={articleId}
          title={title}
          markdown={markdown}
          templateId={activeTemplateId}
          templateName={tpl.name}
          density={density}
          getSelection={getSelection}
          flush={flushWithToast}
          onClose={() => setAiOpen(false)}
        />
      )}
    </div>
  )
}

interface SaveIndicatorProps {
  state: SaveState
  onRetry: () => void
}

function SaveIndicator({ state, onRetry }: SaveIndicatorProps) {
  if (state === 'saved') {
    return (
      <span className="ws-save ok">
        <Check />
        已保存
      </span>
    )
  }
  if (state === 'error') {
    return (
      <span className="ws-save err">
        <TriangleAlert />
        保存失败，请重试
        <button type="button" onClick={onRetry}>
          重试
        </button>
      </span>
    )
  }
  if (state === 'saving') return <span className="ws-save">保存中…</span>
  return <span className="ws-save">未保存</span>
}
