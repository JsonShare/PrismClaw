/**
 * 公众号写作看板 —— 文章卡片网格 + 搜索 + 卡片菜单。
 *
 * 数据来自 `listArticles()`（一篇文章 = 一个核心工作区）；新建 / 导入 / 重命名 / 删除
 * 全部走 `writingModals`，成功后重新拉取列表。
 */

import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import type { KeyboardEvent as ReactKeyboardEvent } from 'react'
import { ApiError } from '../../api/client'
import { listArticles } from '../../lib/articleStore'
import type { ArticleListItem } from '../../lib/articleStore'
import { compareUpdatedAtDesc, formatUpdatedAt } from '../../lib/articleMeta'
import { tplOf } from '../../templates/templates'
import {
  DeleteArticleModal,
  ImportModal,
  NewArticleModal,
  RenameArticleModal,
} from './writingModals'
import type { WritingModalState } from './writingModals'
import {
  EmptyState,
  LoaderCircle,
  MoreHorizontal,
  PaperThumb,
  Pencil,
  Plus,
  RefreshCw,
  Search,
  Trash2,
  Upload,
} from './ui'

interface WritingBoardPageProps {
  onOpen: (id: string) => void
}

function searchMatcher(query: string) {
  const q = query.trim()
  if (!q) return () => true
  return (article: ArticleListItem) => (article.title + article.excerpt).includes(q)
}

export function WritingBoardPage({ onOpen }: WritingBoardPageProps) {
  const [articles, setArticles] = useState<ArticleListItem[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [query, setQuery] = useState('')
  const [menuId, setMenuId] = useState<string | null>(null)
  const [modal, setModal] = useState<WritingModalState | null>(null)
  const inputRef = useRef<HTMLInputElement>(null)
  const selectionRef = useRef<{ start: number; end: number } | null>(null)

  const refresh = useCallback(async () => {
    try {
      const list = await listArticles()
      setArticles(list)
      setError(null)
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '加载文章失败，请重试')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void refresh()
  }, [refresh])

  // 搜索框受控：重渲染后恢复焦点与选区。
  useLayoutEffect(() => {
    const input = inputRef.current
    const selection = selectionRef.current
    if (!input || !selection) return
    selectionRef.current = null
    input.focus()
    try {
      input.setSelectionRange(selection.start, selection.end)
    } catch {
      // 输入框状态不允许设选区时忽略
    }
  }, [query])

  // 点击卡片外关闭菜单。
  useEffect(() => {
    if (!menuId) return
    const handleClick = (event: globalThis.MouseEvent) => {
      const target = event.target
      if (target instanceof Element && target.closest('.art-card')) return
      setMenuId(null)
    }
    document.addEventListener('click', handleClick)
    return () => document.removeEventListener('click', handleClick)
  }, [menuId])

  // Esc 关闭菜单（弹层自行处理 Esc，这里避免抢事件）。
  useEffect(() => {
    if (!menuId) return
    const handleKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setMenuId(null)
    }
    document.addEventListener('keydown', handleKey)
    return () => document.removeEventListener('keydown', handleKey)
  }, [menuId])

  const visible = useMemo(() => {
    const match = searchMatcher(query)
    // listArticles 已按同一比较器排序；搜索过滤后仍统一用解析时间比较，避免 ISO 字符串字典序在混合格式下错序。
    return articles.slice().sort(compareUpdatedAtDesc).filter(match)
  }, [articles, query])

  const openCard = (id: string) => {
    setMenuId(null)
    onOpen(id)
  }

  const handleCardKey = (event: ReactKeyboardEvent<HTMLDivElement>, id: string) => {
    if (event.target !== event.currentTarget) return
    if (event.key === 'Enter' || event.key === ' ') {
      event.preventDefault()
      openCard(id)
    }
  }

  const handleModalDone = () => {
    setModal(null)
    void refresh()
  }

  const handleCreated = (id: string) => {
    setModal(null)
    onOpen(id)
  }

  if (loading) {
    return (
      <div className="stage">
        <div className="board-head">
          <div>
            <div className="board-eyebrow">个人工作台</div>
            <h1>公众号写作</h1>
            <p className="board-sub">正在加载文章…</p>
          </div>
        </div>
        <div className="board-empty">
          <div className="board-empty__ico">
            <LoaderCircle />
          </div>
          <b>正在加载文章…</b>
        </div>
      </div>
    )
  }

  if (error) {
    return (
      <div className="stage">
        <div className="board-head">
          <div>
            <div className="board-eyebrow">个人工作台</div>
            <h1>公众号写作</h1>
            <p className="board-sub">{error}</p>
          </div>
          <div className="board-tools">
            <button type="button" className="btn" onClick={() => void refresh()}>
              <RefreshCw />
              重试
            </button>
          </div>
        </div>
      </div>
    )
  }

  return (
    <div className="stage">
      <div className="board-head">
        <div>
          <div className="board-eyebrow">个人工作台</div>
          <h1>公众号写作</h1>
          <p className="board-sub">
            共 {articles.length} 篇文章 · 每篇文章独立存放在一个工作区
          </p>
        </div>
        <div className="board-tools">
          <div className="search-wrap">
            <Search />
            <input
              ref={inputRef}
              className="input"
              placeholder="搜索标题 / 正文"
              value={query}
              onChange={(event) => {
                selectionRef.current = {
                  start: event.target.selectionStart ?? 0,
                  end: event.target.selectionEnd ?? 0,
                }
                setQuery(event.target.value)
              }}
            />
          </div>
          <button type="button" className="btn" onClick={() => setModal({ kind: 'import' })}>
            <Upload />
            导入 Markdown
          </button>
          <button type="button" className="btn btn-primary" onClick={() => setModal({ kind: 'new' })}>
            <Plus />
            新建文章
          </button>
        </div>
      </div>

      {visible.length > 0 || !query.trim() ? (
        <div className="art-grid">
          <button
            type="button"
            className="art-card art-card--new"
            onClick={() => setModal({ kind: 'new' })}
          >
            <span className="plus-ring">
              <Plus />
            </span>
            <span>新建文章</span>
            <span className="new-hint">或导入 Markdown</span>
          </button>
          {visible.map((article, idx) => {
            const tpl = tplOf(article.templateId)
            const T = tpl.tokens
            const menuOpen = menuId === article.id
            return (
              <div
                key={article.id}
                className={menuOpen ? 'art-card menu-open' : 'art-card'}
                role="button"
                tabIndex={0}
                style={{ animationDelay: `${Math.min(idx * 30, 120)}ms` }}
                onClick={(event) => {
                  if (event.target instanceof Element && event.target.closest('.art-menu')) return
                  openCard(article.id)
                }}
                onKeyDown={(event) => handleCardKey(event, article.id)}
              >
                <span className="art-card__paper">
                  <PaperThumb tpl={tpl} title={article.title} />
                </span>
                <div className="art-card__body">
                  <div className="art-card__top">
                    <span className="art-card__title">{article.title}</span>
                    <button
                      type="button"
                      className="art-card__more"
                      aria-label="更多操作"
                      onClick={(event) => {
                        event.stopPropagation()
                        setMenuId(menuOpen ? null : article.id)
                      }}
                    >
                      <MoreHorizontal />
                    </button>
                  </div>
                  <div className="art-card__excerpt">{article.excerpt}</div>
                  <div className="art-card__foot">
                    <span>{article.wordCount} 字</span>
                    <span className="dot" />
                    <span>更新于 {formatUpdatedAt(article.updatedAt)}</span>
                    <span className="art-card__theme">
                      <span
                        className="art-card__swatch"
                        style={{ background: T.bg, boxShadow: `inset 0 0 0 1px ${T.line}` }}
                      />
                      {tpl.name}
                    </span>
                  </div>
                </div>
                {menuOpen && (
                  <div className="art-menu" role="menu">
                    {/* future / corrupt / 高版本条目只读：不提供重命名（数据层也会拒绝写回），删除仍允许。 */}
                    {!article.readOnly && (
                      <button
                        type="button"
                        role="menuitem"
                        onClick={(event) => {
                          event.stopPropagation()
                          setModal({ kind: 'rename', articleId: article.id, title: article.title })
                          setMenuId(null)
                        }}
                      >
                        <Pencil />
                        重命名
                      </button>
                    )}
                    <button
                      type="button"
                      role="menuitem"
                      className="danger"
                      onClick={(event) => {
                        event.stopPropagation()
                        setModal({ kind: 'delete', articleId: article.id, title: article.title })
                        setMenuId(null)
                      }}
                    >
                      <Trash2 />
                      删除文章
                    </button>
                  </div>
                )}
              </div>
            )
          })}
        </div>
      ) : (
        <EmptyState title="没有匹配的文章" hint="换个关键词试试，或新建一篇。" />
      )}

      {modal?.kind === 'new' && (
        <NewArticleModal onClose={() => setModal(null)} onCreated={handleCreated} />
      )}
      {modal?.kind === 'import' && (
        <ImportModal onClose={() => setModal(null)} onImported={handleModalDone} />
      )}
      {modal?.kind === 'rename' && (
        <RenameArticleModal
          articleId={modal.articleId}
          title={modal.title}
          onClose={() => setModal(null)}
          onRenamed={handleModalDone}
        />
      )}
      {modal?.kind === 'delete' && (
        <DeleteArticleModal
          articleId={modal.articleId}
          title={modal.title}
          onClose={() => setModal(null)}
          onDeleted={handleModalDone}
        />
      )}
    </div>
  )
}
