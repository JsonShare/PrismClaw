/**
 * AI 写作助手抽屉 —— 400px 宽。
 *
 * 交接时把当前设计模板与 `article.md` 一并预填给核心会话，由核心 agent loop 直接修改
 * 工作区根目录的 `project/article.md`；返回写作页时域重新 `loadArticle` 把修改带回。
 * 交接只走 `@/domains/handoff`，不直接碰核心 store / 路由。
 */

import { useEffect, useRef, useState } from 'react'
import { requestConversationOpen } from '@/domains/conversation-nav'
import { submitHandoff } from '@/domains/handoff'
import type { HandoffCompletion } from '@/domains/handoff'
import { wordCount } from '../../lib/articleMeta'
import type { Density } from '../../types/writing'
import { FileText, Send, Sparkles, X, showToast } from './ui'

const AI_CHIPS: ReadonlyArray<{ action: string; label: string }> = [
  { action: 'polish', label: '润色' },
  { action: 'expand', label: '扩写' },
  { action: 'title', label: '起标题' },
  { action: 'summary', label: '写摘要' },
  { action: 'opening', label: '改写开头' },
]

interface AiMessage {
  id: number
  role: 'user' | 'bot'
  text: string
  sessionId?: string
  workspaceId?: string
}

const DENSITY_LABEL: Record<Density, string> = {
  compact: '紧凑',
  standard: '标准',
  relaxed: '宽松',
}

interface PromptContext {
  title: string
  templateId: string
  templateName: string
  density: Density
}

/** 任务预填的公共上下文：文章文件位置 + 标题 + 设计模板 + 排版密度。 */
function buildContextLines(ctx: PromptContext): string[] {
  return [
    '文章文件：project/article.md（工作区根目录的 article.md，请直接修改该文件；随消息附带的 article.md 是会话 inbox 副本，仅作参考，不要改它）',
    `标题：${ctx.title || '未命名文章'}`,
    `设计模板：${ctx.templateName}（${ctx.templateId}）`,
    `排版密度：${DENSITY_LABEL[ctx.density]}`,
  ]
}

/** 快捷动作：动作 + 上下文 + 选中片段（无选区取正文前 2000 字）。 */
function buildChipPrompt(
  label: string,
  ctx: PromptContext,
  markdown: string,
  selection: string,
): string {
  const excerpt = selection.trim() || markdown.slice(0, 2000)
  return [
    `请帮我${label}这篇公众号文章，并直接修改 project/article.md。`,
    ...buildContextLines(ctx),
    '',
    excerpt,
  ].join('\n')
}

/** 自由指令：用户原话 + 上下文。 */
function buildFreePrompt(text: string, ctx: PromptContext): string {
  return [text, '', ...buildContextLines(ctx)].join('\n')
}

function completionMessage(completion: Exclude<HandoffCompletion, { status: 'committed' }>): string {
  if (completion.status === 'failed') {
    return `AI 助手不可用（${completion.reason}）`
  }
  return completion.reason === 'context-changed'
    ? '任务已取消，请在写作页内发起'
    : '任务已取消'
}

interface AiDrawerProps {
  open: boolean
  articleId: string
  title: string
  markdown: string
  templateId: string
  templateName: string
  density: Density
  getSelection: () => string
  /** 交接前把未落盘的编辑刷到工作区 `article.md`，失败返回 false。 */
  flush: () => Promise<boolean>
  onClose: () => void
}

export function AiDrawer({
  open,
  articleId,
  title,
  markdown,
  templateId,
  templateName,
  density,
  getSelection,
  flush,
  onClose,
}: AiDrawerProps) {
  const [messages, setMessages] = useState<AiMessage[]>([])
  const [draft, setDraft] = useState('')
  const [busy, setBusy] = useState(false)
  const bodyRef = useRef<HTMLDivElement>(null)
  const mountedRef = useRef(true)
  const nextIdRef = useRef(1)

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
    }
  }, [])

  useEffect(() => {
    const body = bodyRef.current
    if (body) body.scrollTop = body.scrollHeight
  }, [messages, busy, open])

  const pushMessage = (message: Omit<AiMessage, 'id'>) => {
    if (!mountedRef.current) return
    const id = nextIdRef.current++
    setMessages((prev) => [...prev, { ...message, id }])
  }

  const submit = async (text: string, userText: string) => {
    if (busy) return
    pushMessage({ role: 'user', text: userText })
    setBusy(true)
    // 先把未落盘的编辑刷到工作区 article.md，避免核心 agent 读到旧文件。
    const flushed = await flush()
    if (!mountedRef.current) return
    if (!flushed) {
      setBusy(false)
      pushMessage({ role: 'bot', text: '保存失败，未交给 AI 助手，请重试' })
      return
    }
    const result = submitHandoff({
      domainKey: 'personal',
      workspaceId: articleId,
      text,
      files: [new File([markdown], 'article.md', { type: 'text/markdown' })],
      autoSend: true,
      back: true,
      onComplete: (completion) => {
        if (!mountedRef.current) return
        setBusy(false)
        if (completion.status !== 'committed') {
          const failure = completionMessage(completion)
          showToast(failure)
          pushMessage({ role: 'bot', text: failure })
          return
        }
        showToast('已交给 AI 助手')
        pushMessage({
          role: 'bot',
          text: '已交给 AI 助手，AI 会直接修改文章文件，返回写作页后自动带回',
          sessionId: completion.sessionId,
          workspaceId: completion.workspaceId,
        })
        // 等回调栈退出后再触发路由跳转，避免在 handoff 事务内同步改路由。
        const sessionId = completion.sessionId
        const workspaceId = completion.workspaceId
        queueMicrotask(() => {
          if (!mountedRef.current) return
          const opened = requestConversationOpen({ sessionId, workspaceId })
          if (!opened) showToast('无法打开会话，请稍后重试')
        })
      },
    })
    if (!result.accepted) {
      setBusy(false)
      showToast(`交接未受理（${result.reason ?? '未知原因'}）`)
    }
  }

  const ctx: PromptContext = { title, templateId, templateName, density }

  const handleChip = (label: string) => {
    if (busy) return
    void submit(buildChipPrompt(label, ctx, markdown, getSelection()), label)
  }

  const handleSend = () => {
    const text = draft.trim()
    if (!text || busy) return
    setDraft('')
    void submit(buildFreePrompt(text, ctx), text)
  }

  return (
    <>
      <div
        className={open ? 'drawer-mask open' : 'drawer-mask'}
        data-drawer-mask
        onClick={(event) => {
          if (event.target === event.currentTarget) onClose()
        }}
      />
      <aside
        className={open ? 'drawer open' : 'drawer'}
        aria-label="AI 助手"
        aria-hidden={!open}
      >
        <div className="drawer-head">
          <span className="ico">
            <Sparkles />
          </span>
          <b>AI 写作助手</b>
          <span className="grow" />
          <button type="button" className="icon-btn" aria-label="关闭" onClick={onClose}>
            <X />
          </button>
        </div>
        <div className="drawer-body" ref={bodyRef}>
          <div className="ctx-card">
            <FileText />
            <span>
              已带入当前文章 <b>{title}</b>（{wordCount(markdown)} 字）· 模板 <b>{templateName}</b>
            </span>
          </div>
          <div className="chips">
            {AI_CHIPS.map((chip) => (
              <button
                type="button"
                key={chip.action}
                className="chip"
                disabled={busy}
                onClick={() => handleChip(chip.label)}
              >
                {chip.label}
              </button>
            ))}
          </div>
          {messages.length === 0 && !busy && (
            <div className="ai-bot">
              选一个快捷动作，或直接告诉我想怎么改。AI 会直接修改文章文件，返回写作页后自动带回。
            </div>
          )}
          {messages.map((message) =>
            message.role === 'user' ? (
              <div className="ai-user" key={message.id}>
                {message.text}
              </div>
            ) : (
              <div className="ai-bot" key={message.id}>
                {message.text}
                {message.sessionId && (
                  <div className="acts">
                    <button
                      type="button"
                      className="btn"
                      onClick={() =>
                        handleOpenSession(message.sessionId as string, message.workspaceId)
                      }
                    >
                      打开会话
                    </button>
                  </div>
                )}
              </div>
            ),
          )}
          {busy && (
            <div className="ai-bot ai-typing">
              <span />
              <span />
              <span />
            </div>
          )}
        </div>
        <div className="drawer-foot">
          <textarea
            value={draft}
            placeholder="例如：把第二段改得更口语一些……"
            onChange={(event) => setDraft(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === 'Enter' && (event.metaKey || event.ctrlKey)) {
                event.preventDefault()
                handleSend()
              }
            }}
          />
          <div className="foot">
            <span className="muted">结果写入文章文件，返回后带回</span>
            <button type="button" className="btn btn-sm btn-primary" disabled={busy} onClick={handleSend}>
              <Send />
              发送
            </button>
          </div>
        </div>
      </aside>
    </>
  )
}

function handleOpenSession(sessionId: string, workspaceId: string | undefined): void {
  const opened = requestConversationOpen({ sessionId, workspaceId })
  if (!opened) showToast('无法打开会话，请稍后重试')
}
