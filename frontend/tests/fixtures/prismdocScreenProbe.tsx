import { createRoot } from 'react-dom/client'
import PrismDocEditor from '../../src/components/file/docEditor/PrismDocEditor'

type Change = { type: 'doc'; content: unknown[] } | null

let latestEditor: any = null
let latestJSON: Change = null

export function getProbeState() {
  return { json: latestJSON, hasEditor: Boolean(latestEditor) }
}

export function undoProbe() {
  return latestEditor?.commands.undo() ?? false
}

export function getTableJSON() {
  let table: unknown = null
  latestEditor?.state.doc.descendants((node: any) => {
    if (node.type.name === 'table' && table === null) table = node.toJSON()
  })
  return table
}

export function mountPrismDocScreenProbe() {
  document.getElementById('root')?.remove()
  document.documentElement.dataset.theme = 'light'
  document.body.innerHTML = '<div id="prismdoc-screen-probe" class="prismdoc-editor-host"></div>'
  const host = document.getElementById('prismdoc-screen-probe')!
  const content = {
    type: 'doc',
    content: [
      { type: 'heading', attrs: { level: 1 }, content: [{ type: 'text', text: '一级标题' }] },
      { type: 'heading', attrs: { level: 2 }, content: [{ type: 'text', text: '二级标题' }] },
      { type: 'heading', attrs: { level: 3 }, content: [{ type: 'text', text: '三级标题' }] },
      { type: 'heading', attrs: { level: 4 }, content: [{ type: 'text', text: '四级标题' }] },
      { type: 'heading', attrs: { level: 5 }, content: [{ type: 'text', text: '五级标题' }] },
      { type: 'heading', attrs: { level: 6 }, content: [{ type: 'text', text: '六级标题' }] },
      { type: 'paragraph', content: [
        { type: 'text', text: '正文与 ' },
        { type: 'text', marks: [{ type: 'code' }], text: 'inlineCode' },
        { type: 'text', text: ' 以及 ' },
        { type: 'text', marks: [{ type: 'link', attrs: { href: 'https://example.com' } }], text: '链接文字' },
      ] },
      {
        type: 'orderedList', attrs: { start: 4 },
        content: [{
          type: 'listItem',
          content: [
            { type: 'paragraph', content: [{ type: 'text', text: '第四项首段。' }] },
            { type: 'paragraph', content: [{ type: 'text', text: '第四项续段，必须另起块并与正文左缘对齐。' }] },
            {
              type: 'orderedList', attrs: { start: 7 },
              content: [{
                type: 'listItem',
                content: [
                  { type: 'paragraph', content: [{ type: 'text', text: '第七项首段。' }] },
                  { type: 'paragraph', content: [{ type: 'text', text: '嵌套项续段。' }] },
                  {
                    type: 'orderedList', attrs: { start: 99 },
                    content: [{ type: 'listItem', content: [{ type: 'paragraph', content: [{ type: 'text', text: '第三层长序号。' }] }] }],
                  },
                ],
              }],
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
      },
      {
        type: 'table',
        content: [{
          type: 'tableRow',
          content: [
            { type: 'tableHeader', attrs: { colspan: 2, colwidth: [300, 180] }, content: [{ type: 'paragraph', content: [{ type: 'text', text: '合并项目' }] }] },
            { type: 'tableHeader', content: [{ type: 'paragraph', content: [{ type: 'text', text: '第三列' }] }] },
          ],
        }, {
          type: 'tableRow',
          content: [
            { type: 'tableCell', attrs: { rowspan: 2 }, content: [{ type: 'paragraph', content: [{ type: 'text', text: '纵向合并' }] }] },
            { type: 'tableCell', content: [{ type: 'paragraph', content: [{ type: 'text', text: '交替底纹单元格' }] }] },
            { type: 'tableCell', content: [{ type: 'paragraph', content: [{ type: 'text', text: '10.5pt' }] }] },
          ],
        }, {
          type: 'tableRow',
          content: [
            { type: 'tableCell', content: [{ type: 'paragraph', content: [{ type: 'text', text: '普通行底单元格' }] }] },
            { type: 'tableCell', content: [{ type: 'paragraph', content: [{ type: 'text', text: '10.5pt' }] }] },
          ],
        }],
      },
      { type: 'codeBlock', content: [{ type: 'text', text: 'const answer = 42' }] },
      { type: 'blockquote', content: [{ type: 'paragraph', content: [{ type: 'text', text: '引用文字与背景。' }] }] },
    ],
  }
  createRoot(host).render(<PrismDocEditor
    content={content as any}
    editable
    onChange={(next) => { latestJSON = next as Change }}
    onSelectNodes={() => {}}
    onEditorReady={(editor) => { latestEditor = editor }}
  />)
}
