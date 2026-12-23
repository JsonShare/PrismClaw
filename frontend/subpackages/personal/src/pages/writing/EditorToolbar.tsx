/**
 * 编辑工具栏（文本格式工具 + 插入模板 / 图片上传）。
 *
 * 工具栏只负责把片段交给上层 `onInsert`；受控 textarea 的文本状态与光标恢复
 * 由 `WritingWorkspace` 统一处理，避免直接改 DOM 与 React 状态打架。
 */

import { useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { ApiError, mkdir, uploadProject } from '../../api/client'
import {
  Bold,
  Code,
  ImageIcon,
  Italic,
  LayoutTemplate,
  Link,
  List,
  ListOrdered,
  Minus,
  Quote,
  showToast,
} from './ui'

/** `[before, after, placeholder]`；图片走真实上传，不走占位文本。 */
const TOOL_SPECS: Record<string, [string, string, string]> = {
  h1: ['# ', '', '标题'],
  h2: ['## ', '', '小标题'],
  h3: ['### ', '', '三级标题'],
  bold: ['**', '**', '粗体文字'],
  italic: ['*', '*', '斜体文字'],
  quote: ['> ', '', '引用内容'],
  ul: ['- ', '', '列表项'],
  ol: ['1. ', '', '列表项'],
  code: ['```\n', '\n```', '代码'],
  link: ['[', '](https://)', '链接文字'],
  hr: ['\n---\n', '', ''],
}

const TEMPLATE_SNIPPET =
  '## 小标题\n\n正文段落\n\n> 引用\n\n- 列表项\n\n---\n\n文末分隔'

type ToolSpec =
  | { kind: 'text'; label: string; tool: string; title: string }
  | { kind: 'icon'; icon: ReactNode; tool: string; title: string }
  | { kind: 'sep' }

const TOOLS: ToolSpec[] = [
  { kind: 'text', label: 'H1', tool: 'h1', title: '一级标题' },
  { kind: 'text', label: 'H2', tool: 'h2', title: '二级标题' },
  { kind: 'text', label: 'H3', tool: 'h3', title: '三级标题' },
  { kind: 'sep' },
  { kind: 'icon', icon: <Bold />, tool: 'bold', title: '粗体' },
  { kind: 'icon', icon: <Italic />, tool: 'italic', title: '斜体' },
  { kind: 'icon', icon: <Quote />, tool: 'quote', title: '引用' },
  { kind: 'icon', icon: <List />, tool: 'ul', title: '无序列表' },
  { kind: 'icon', icon: <ListOrdered />, tool: 'ol', title: '有序列表' },
  { kind: 'icon', icon: <Code />, tool: 'code', title: '代码块' },
  { kind: 'sep' },
  { kind: 'icon', icon: <Link />, tool: 'link', title: '链接' },
  { kind: 'icon', icon: <ImageIcon />, tool: 'image', title: '图片' },
  { kind: 'icon', icon: <Minus />, tool: 'hr', title: '分割线' },
  { kind: 'sep' },
  { kind: 'icon', icon: <LayoutTemplate />, tool: 'template', title: '插入模板' },
]

/**
 * 在光标 / 选区处插入片段（纯计算，不直接改 DOM）：
 * 返回替换后的完整文本与新光标位置（选区被替换为 `before + 选中文本/占位 + after`）。
 */
export function insertAtCursor(
  textarea: HTMLTextAreaElement,
  before: string,
  after: string,
  placeholder: string,
): { next: string; pos: number } {
  const value = textarea.value
  const start = textarea.selectionStart ?? value.length
  const end = textarea.selectionEnd ?? start
  const selected = value.slice(start, end) || placeholder || ''
  const next = value.slice(0, start) + before + selected + after + value.slice(end)
  const pos = start + before.length + selected.length
  return { next, pos }
}

interface EditorToolbarProps {
  articleId: string
  onInsert: (before: string, after: string, placeholder: string) => void
}

function uploadFailureReason(error: unknown): string {
  if (error instanceof ApiError) return error.message
  return '图片上传失败，请重试'
}

export function EditorToolbar({ articleId, onInsert }: EditorToolbarProps) {
  const fileInputRef = useRef<HTMLInputElement>(null)
  const [uploading, setUploading] = useState(false)

  const handleTool = (tool: string) => {
    if (tool === 'image') {
      fileInputRef.current?.click()
      return
    }
    if (tool === 'template') {
      onInsert(TEMPLATE_SNIPPET, '', '')
      return
    }
    const spec = TOOL_SPECS[tool]
    if (spec) onInsert(spec[0], spec[1], spec[2])
  }

  const handleImageFile = async (file: File | undefined) => {
    if (!file || uploading) return
    setUploading(true)
    try {
      await mkdir(articleId, 'images')
      const result = await uploadProject(articleId, 'images', [{ file, relativeName: file.name }])
      const uploaded = result.files?.[0]
      if (!uploaded || (result.skipped && result.skipped.length > 0)) {
        const code = result.skipped?.[0]?.code
        showToast(code ? `图片上传失败（${code}）` : '图片上传失败，请重试')
        return
      }
      const path = uploaded.path.startsWith('images/')
        ? uploaded.path
        : `images/${uploaded.path.replace(/^\/+/, '')}`
      const alt = file.name.replace(/\.[^.]+$/, '') || '图片'
      onInsert(`![${alt}](${path})`, '', '')
    } catch (error) {
      showToast(uploadFailureReason(error))
    } finally {
      setUploading(false)
    }
  }

  return (
    <div className="ed-tools">
      {TOOLS.map((item, index) => {
        if (item.kind === 'sep') return <span className="ed-sep" key={`sep-${index}`} />
        if (item.kind === 'text') {
          return (
            <button
              type="button"
              key={item.tool}
              className="ed-tool text"
              data-tool={item.tool}
              title={item.title}
              aria-label={item.title}
              onClick={() => handleTool(item.tool)}
            >
              {item.label}
            </button>
          )
        }
        return (
          <button
            type="button"
            key={item.tool}
            className="ed-tool"
            data-tool={item.tool}
            title={item.title}
            aria-label={item.title}
            disabled={item.tool === 'image' && uploading}
            onClick={() => handleTool(item.tool)}
          >
            {item.icon}
          </button>
        )
      })}
      <input
        ref={fileInputRef}
        type="file"
        accept="image/*"
        hidden
        onChange={(event) => {
          const file = event.target.files?.[0]
          event.target.value = ''
          void handleImageFile(file)
        }}
      />
    </div>
  )
}
