import { Image, Text, View } from '@tarojs/components'
import Taro from '@tarojs/taro'
import { useMemo, type ReactNode } from 'react'
import { parseMarkdownDocument, unclosedMarkdownFenceOffset } from '../../lib/markdown-ast/index.js'

import CodeBlock from '../RichContent/CodeBlock'
import DataTable from '../RichContent/DataTable'
import HtmlRender from '../RichContent/HtmlRender'
import { BlockMath, InlineMath } from '../RichContent/MathText'
import MermaidBlock from '../RichContent/MermaidBlock'
import PreviewBlock from '../RichContent/PreviewBlock'
import { RICH_LANGUAGES } from '../../lib/richText'

interface MarkdownTextProps {
  text: string
  streaming?: boolean
}

interface MarkdownNode {
  type: string
  value?: string
  url?: string
  alt?: string
  identifier?: string
  lang?: string | null
  depth?: number
  ordered?: boolean | null
  start?: number | null
  checked?: boolean | null
  align?: Array<'left' | 'right' | 'center' | null>
  children?: MarkdownNode[]
  position?: {
    start: { offset?: number }
    end: { offset?: number }
  }
}

interface RenderContext {
  source: string
  definitions: Map<string, MarkdownNode>
  unclosedTailOffset: number | null
}

function originalSource(node: MarkdownNode, context: RenderContext): string {
  const start = node.position?.start.offset
  const end = node.position?.end.offset
  return Number.isInteger(start) && Number.isInteger(end)
    ? context.source.slice(start, end)
    : node.value || ''
}

function openLink(href: string) {
  if (process.env.TARO_ENV === 'h5') {
    window.open(href, '_blank', 'noopener,noreferrer')
    return
  }
  void Taro.setClipboardData({ data: href })
  void Taro.showToast({ title: '链接已复制', icon: 'none' })
}

function mathFenceBody(value: string): string {
  const trimmed = value.trim()
  return trimmed.length >= 4 && trimmed.startsWith('$$') && trimmed.endsWith('$$')
    ? trimmed.slice(2, -2)
    : value
}

function RichBlock({ code, lang }: { code: string; lang: string }) {
  const language = lang.trim().toLowerCase()
  if (!RICH_LANGUAGES.has(language)) return <CodeBlock code={code} lang={lang} />
  if (language === 'html-render') return <HtmlRender code={code} />
  if (language === 'mermaid') return <MermaidBlock code={code} />
  if (language === 'latex' || language === 'math') return <BlockMath tex={mathFenceBody(code)} />
  if (language === 'datatable' || language === 'spreadsheet') return <DataTable code={code} />
  if (language === 'image-preview') return <PreviewBlock kind='image' code={code} />
  if (language === 'pdf-preview') return <PreviewBlock kind='pdf' code={code} />
  if (language === 'html-preview') return <PreviewBlock kind='html' code={code} />
  if (language === 'markdown-preview') return <PreviewBlock kind='markdown' code={code} />
  return <CodeBlock code={code} lang={lang} />
}

function containsImage(node: MarkdownNode): boolean {
  return node.type === 'image'
    || node.type === 'imageReference'
    || (node.children || []).some(containsImage)
}

function renderInlineContainer(
  node: MarkdownNode,
  context: RenderContext,
  key: string,
  className?: string,
  href?: string,
) {
  const children = renderInlineNodes(node.children, context, key)
  const safeHref = href !== undefined && /^(https?:|mailto:)/i.test(href) ? href : null
  const props = { className, onClick: safeHref !== null ? () => openLink(safeHref) : undefined }
  return containsImage(node)
    ? <View key={key} {...props}>{children}</View>
    : <Text key={key} {...props}>{children}</Text>
}

function renderInlineNodes(nodes: MarkdownNode[] | undefined, context: RenderContext, keyPrefix: string): ReactNode[] {
  return (nodes || []).map((node, index) => {
    const key = `${keyPrefix}-${index}`
    if (node.type === 'text' || node.type === 'html') return <Text key={key}>{node.value || ''}</Text>
    if (node.type === 'strong') return renderInlineContainer(node, context, key, 'md-strong')
    if (node.type === 'emphasis') return renderInlineContainer(node, context, key, 'md-em')
    if (node.type === 'delete') return renderInlineContainer(node, context, key, 'md-delete')
    if (node.type === 'inlineCode') return <Text key={key} className='md-code'>{node.value || ''}</Text>
    if (node.type === 'inlineMath') return <InlineMath key={key} tex={node.value || ''} />
    if (node.type === 'break') return <Text key={key}>{'\n'}</Text>
    if (node.type === 'link' && node.url !== undefined) {
      return renderInlineContainer(node, context, key, 'md-link', node.url)
    }
    if (node.type === 'linkReference') {
      const definition = context.definitions.get(node.identifier || '')
      if (!definition) return <Text key={key}>{originalSource(node, context)}</Text>
      return renderInlineContainer(node, context, key, 'md-link', definition.url ?? '')
    }
    if (node.type === 'image' && node.url !== undefined) {
      return <Image key={key} className='md-image' src={node.url} mode='widthFix' aria-label={node.alt || ''} />
    }
    if (node.type === 'imageReference') {
      const definition = context.definitions.get(node.identifier || '')
      if (!definition) return <Text key={key}>{originalSource(node, context)}</Text>
      return <Image key={key} className='md-image' src={definition.url ?? ''} mode='widthFix' aria-label={node.alt || ''} />
    }
    if (node.children?.length) return renderInlineContainer(node, context, key)
    return <Text key={key}>{originalSource(node, context)}</Text>
  })
}

function renderList(node: MarkdownNode, context: RenderContext, key: string): ReactNode {
  const ordered = Boolean(node.ordered)
  const start = node.start ?? 1
  return <View key={key} className='md-list'>
    {(node.children || []).map((item, itemIndex) => {
      const itemKey = `${key}-${itemIndex}`
      const task = item.checked !== null && item.checked !== undefined
      return <View key={itemKey} className='md-list-item'>
        {task
          ? <Text className='md-task-mark'>{item.checked ? '☑' : '☐'}</Text>
          : ordered
            ? <Text className='md-list-mark'>{`${start + itemIndex}.`}</Text>
            : <View className='md-list-dot' />}
        <View className='md-list-text'>{renderBlocks(item.children, context, itemKey)}</View>
      </View>
    })}
  </View>
}

function renderTable(node: MarkdownNode, context: RenderContext, key: string): ReactNode {
  return <View key={key} className='md-table-wrap'>
    <View className='md-table'>
      {(node.children || []).map((row, rowIndex) => <View className={`md-tr${rowIndex === 0 ? ' is-head' : ''}`} key={`${key}-r-${rowIndex}`}>
        {(row.children || []).map((cell, cellIndex) => {
          const align = node.align?.[cellIndex]
          return <View className='md-td' key={`${key}-r-${rowIndex}-${cellIndex}`} style={align ? { textAlign: align } : undefined}>
            {renderInlineNodes(cell.children, context, `${key}-r-${rowIndex}-${cellIndex}`)}
          </View>
        })}
      </View>)}
    </View>
  </View>
}

function renderBlock(node: MarkdownNode, context: RenderContext, key: string): ReactNode {
  if (node.type === 'definition') return null
  if (node.type === 'paragraph') return <View key={key} className='md-paragraph'>{renderInlineNodes(node.children, context, key)}</View>
  if (node.type === 'heading') {
    const level = Math.max(1, Math.min(6, node.depth || 1))
    return renderInlineContainer(node, context, key, `md-heading md-h${level}`)
  }
  if (node.type === 'code') {
    const lang = node.lang || ''
    const language = lang.trim().toLowerCase()
    const pending = context.unclosedTailOffset !== null
      && node.position?.end.offset === context.unclosedTailOffset
      && RICH_LANGUAGES.has(language)
    if (pending) {
      return <View key={key} className='rich-frame rich-pending'>
        <Text className='rich-pending-text'>正在生成内容，完成后自动呈现…</Text>
      </View>
    }
    return <View key={key} className='md-rich'><RichBlock code={node.value || ''} lang={lang} /></View>
  }
  if (node.type === 'math') return <View key={key} className='md-rich'><BlockMath tex={node.value || ''} /></View>
  if (node.type === 'list') return renderList(node, context, key)
  if (node.type === 'blockquote') return <View key={key} className='md-quote'>{renderBlocks(node.children, context, key)}</View>
  if (node.type === 'table') return renderTable(node, context, key)
  if (node.type === 'thematicBreak') return <View key={key} className='md-hr' />
  if (node.type === 'html') return <Text key={key} className='md-paragraph'>{node.value || ''}</Text>
  if (node.children?.length) return <View key={key}>{renderBlocks(node.children, context, key)}</View>
  return <Text key={key} className='md-paragraph'>{originalSource(node, context)}</Text>
}

function renderBlocks(nodes: MarkdownNode[] | undefined, context: RenderContext, keyPrefix: string): ReactNode[] {
  return (nodes || []).map((node, index) => renderBlock(node, context, `${keyPrefix}-${index}`))
}

function collectDefinitions(root: MarkdownNode): Map<string, MarkdownNode> {
  const definitions = new Map<string, MarkdownNode>()
  const visit = (node: MarkdownNode) => {
    if (node.type === 'definition' && node.identifier && !definitions.has(node.identifier)) {
      definitions.set(node.identifier, node)
    }
    for (const child of node.children || []) visit(child)
  }
  visit(root)
  return definitions
}

export function MarkdownText({ text, streaming = false }: MarkdownTextProps) {
  const tree = useMemo(() => parseMarkdownDocument(text), [text]) as unknown as MarkdownNode
  const definitions = useMemo(() => collectDefinitions(tree), [tree])
  const context: RenderContext = {
    source: text,
    definitions,
    unclosedTailOffset: streaming ? unclosedMarkdownFenceOffset(text) : null,
  }
  return <View className='md'>{renderBlocks(tree.children, context, 'block')}</View>
}
