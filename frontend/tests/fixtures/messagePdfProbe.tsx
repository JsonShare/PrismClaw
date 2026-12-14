import { createRoot, type Root } from 'react-dom/client'
import MessageBubble from '../../src/components/chat/MessageBubble'
import type { Message } from '../../src/types'

export type MessagePdfKind = 'code' | 'table' | 'image' | 'normal' | 'long' | 'mixed' | 'export-warning'

let root: Root | null = null

export function mountMessagePdfProbe(kind: MessagePdfKind) {
  document.documentElement.dataset.theme = 'light'
  document.body.innerHTML = '<div id="message-pdf-probe"></div>'
  const host = document.getElementById('message-pdf-probe')!
  root = createRoot(host)
  const code = Array.from({ length: 180 }, (_, i) => `const value_${String(i).padStart(3, '0')} = ${i};`).join('\n')
  const table = [
    '| 行号 | 说明 | 状态 |',
    '| --- | --- | --- |',
    ...Array.from({ length: 90 }, (_, i) => `| ROW_${String(i + 1).padStart(3, '0')} | DETAIL_${String(i + 1).padStart(3, '0')} | STATUS_${String(i + 1).padStart(3, '0')} |`),
  ].join('\n')
  const long = Array.from(
    { length: 120 },
    (_, i) => `LONG_PARAGRAPH_${String(i + 1).padStart(3, '0')}：这是用于验证长文自然跨页的唯一段落，包含完整序号和结尾标记 END_${String(i + 1).padStart(3, '0')}。`,
  ).join('\n\n')
  const mixed = [
    '# MIXED_HEADING_01',
    '',
    'MIXED_PLAIN_BEFORE with **MIXED_BOLD_01** and `MIXED_CODE_01`.',
    '',
    '- MIXED_LIST_01',
    '- MIXED_LIST_02',
    '',
    '> MIXED_QUOTE_01',
    '',
    '```js\nconst MIXED_BLOCK_CODE = 42;\n```',
    '',
    '| MIXED_COL_A | MIXED_COL_B |\n| --- | --- |\n| MIXED_CELL_A | MIXED_CELL_B |',
    '',
    'MIXED_AFTER_01',
  ].join('\n')
  let pixel = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Y9ZrXsAAAAASUVORK5CYII='
  if (kind === 'image') {
    const canvas = document.createElement('canvas')
    canvas.width = 600
    canvas.height = 2400
    const context = canvas.getContext('2d')!
    context.fillStyle = '#ffffff'
    context.fillRect(0, 0, 600, 2400)
    context.fillStyle = '#1f2937'
    context.font = '28px sans-serif'
    for (let y = 40, part = 0; y < 2400; y += 120, part += 1) {
      context.fillText(`IMAGE_PART_${String(part).padStart(2, '0')}`, 32, y)
      context.strokeStyle = '#d1d5db'
      context.beginPath()
      context.moveTo(24, y + 24)
      context.lineTo(576, y + 24)
      context.stroke()
    }
    pixel = canvas.toDataURL('image/png').split(',')[1]
  }
  const text = kind === 'code'
    ? `\`\`\`js\n${code}\n\`\`\``
    : kind === 'table'
      ? table
      : kind === 'long'
        ? long
        : kind === 'mixed'
          ? mixed
          : '这是一段普通回答，用于确认导出基线。'
  const content = kind === 'image'
    ? [
        { type: 'text', text: 'IMAGE_BEFORE_01' },
        { type: 'image', data: pixel, mime_type: 'image/png', name: 'tall.png' },
        { type: 'text', text: 'IMAGE_AFTER_01' },
      ]
    : text
  const message: Message = {
    id: `pdf-probe-${kind}`,
    role: 'assistant',
    content: content as any,
    timestamp: Date.UTC(2026, 11, 12, 12),
    metadata: kind === 'export-warning'
      ? {
          outputFiles: ['sessions/s1/outbox/报告.pdoc'],
          exportWarnings: [{ code: 'auto_export_failed', format: 'pdf' }],
        }
      : { outputFiles: [] },
  }
  root.render(<MessageBubble message={message} showSupplementalSections={false} />)
}

export function unmountMessagePdfProbe() {
  root?.unmount()
  root = null
}
