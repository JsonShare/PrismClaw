import { createRoot, type Root } from 'react-dom/client'
import { act } from 'react'
import PrismDocEditor from '../../src/components/file/docEditor/PrismDocEditor'

type JSONNode = Record<string, any>

let root: Root | null = null
let editor: any = null
let latestJSON: JSONNode | null = null
let changeCount = 0
let externalContent: JSONNode | null = null

export function getState() {
  return { json: editor?.getJSON() ?? latestJSON, changeCount, hasEditor: Boolean(editor) }
}

export function selectedText() {
  const selection = window.getSelection()
  const anchor = selection?.anchorNode
  const element = anchor?.nodeType === Node.ELEMENT_NODE ? anchor as Element : anchor?.parentElement
  return element?.textContent ?? null
}

export function runCommand(command: 'undo' | 'redo') {
  return editor?.commands[command]() ?? false
}

export async function replaceExternalContent(text: string) {
  externalContent = {
    type: 'doc',
    content: [{ type: 'paragraph', content: [{ type: 'text', text }] }],
  }
  await act(async () => {
    render()
  })
}

function render() {
  if (!root) return
  root.render(<PrismDocEditor
    content={externalContent}
    editable
    onChange={next => { latestJSON = next; changeCount += 1 }}
    onSelectNodes={() => {}}
    onEditorReady={value => { editor = value }}
  />)
}

export function mountInteractionProbe() {
  document.documentElement.dataset.theme = 'light'
  document.body.innerHTML = '<div id="interaction-host" class="prismdoc-editor-host"></div>'
  const host = document.getElementById('interaction-host')!
  root = createRoot(host)
  externalContent = {
    type: 'doc',
    content: [
      { type: 'paragraph', content: [{ type: 'text', text: '第一段' }] },
      {
        type: 'orderedList',
        content: [
          { type: 'listItem', content: [{ type: 'paragraph', content: [{ type: 'text', text: '列表甲' }] }] },
          { type: 'listItem', content: [{ type: 'paragraph', content: [{ type: 'text', text: '列表乙' }] }] },
        ],
      },
      {
        type: 'table',
        content: [{
          type: 'tableRow',
          content: [
            { type: 'tableCell', attrs: { colspan: 2, colwidth: [240, 180] }, content: [{ type: 'paragraph', content: [{ type: 'text', text: '甲' }] }] },
            { type: 'tableCell', attrs: { rowspan: 2 }, content: [{ type: 'paragraph', content: [{ type: 'text', text: '乙' }] }] },
          ],
        }, {
          type: 'tableRow',
          content: [
            { type: 'tableCell', content: [{ type: 'paragraph', content: [{ type: 'text', text: '丙' }] }] },
          ],
        }],
      },
    ],
  }
  latestJSON = null
  changeCount = 0
  render()
}

export function unmountInteractionProbe() {
  root?.unmount()
  root = null
  editor = null
}
