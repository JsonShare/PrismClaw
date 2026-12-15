import React from 'react'
import { createRoot } from 'react-dom/client'
import PrismDocEditor from '../../src/components/file/docEditor/PrismDocEditor'

export function mountTiptapProbe() {
  document.getElementById('root')?.remove()
  const host = document.createElement('div')
  host.className = 'prismdoc-editor-host'
  host.id = 'tiptap-audit-host'
  document.body.append(host)
  const content = {
    type: 'doc',
    content: [{
      type: 'orderedList',
      attrs: { start: 4 },
      content: [{
        type: 'listItem',
        content: [
          { type: 'paragraph', content: [{ type: 'text', text: '第四项首段，应显示中文编号。' }] },
          { type: 'paragraph', content: [{ type: 'text', text: '这是列表项续段，需要检查是否另起一行以及缩进是否一致。' }] },
          {
            type: 'orderedList', attrs: { start: 7 },
            content: [{ type: 'listItem', content: [{ type: 'paragraph', content: [{ type: 'text', text: '嵌套有序项，需检查标记是否可见。' }] }] }],
          },
          {
            type: 'bulletList',
            content: [
              { type: 'listItem', content: [{ type: 'paragraph', content: [{ type: 'text', text: '嵌套无序项 A' }] }] },
              { type: 'listItem', content: [{ type: 'paragraph', content: [{ type: 'text', text: '嵌套无序项 B' }] }] },
            ],
          },
        ],
      }, {
        type: 'listItem', content: [{ type: 'paragraph', content: [{ type: 'text', text: '第五项。' }] }],
      }],
    }],
  }
  createRoot(host).render(<PrismDocEditor content={content as any} editable={false} onChange={() => {}} onSelectNodes={() => {}} />)
}
