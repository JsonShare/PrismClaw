/** 有序列表按 JSONContent 的 start / number 显示中文法律文书序号。 */
import { Extension } from '@tiptap/core'
import { Plugin } from '@tiptap/pm/state'
import { Decoration, DecorationSet } from '@tiptap/pm/view'

const CN_DIGITS = ['零', '一', '二', '三', '四', '五', '六', '七', '八', '九']

export function toChineseNumber(value: number): string {
  if (!Number.isInteger(value) || value <= 0 || value > 99) return String(value)
  if (value < 10) return CN_DIGITS[value]
  if (value === 10) return '十'
  if (value < 20) return `十${CN_DIGITS[value % 10]}`
  const tens = Math.floor(value / 10)
  const ones = value % 10
  return `${CN_DIGITS[tens]}十${ones ? CN_DIGITS[ones] : ''}`
}

export const ChineseOrderedListExtension = Extension.create({
  name: 'chineseOrderedList',
  addProseMirrorPlugins() {
    return [
      new Plugin({
        props: {
          decorations(state) {
            const decorations: Decoration[] = []
            state.doc.descendants((node, pos) => {
              if (node.type.name !== 'orderedList') return true
              const start = Number(node.attrs.start ?? 1)
              node.forEach((child, offset, index) => {
                const number = Number(child.attrs.number ?? start + index)
                const childPos = pos + offset + 1
                decorations.push(
                  Decoration.node(childPos, childPos + child.nodeSize, {
                    'data-cn-number': toChineseNumber(number),
                  }),
                )
              })
              return true
            })
            return DecorationSet.create(state.doc, decorations)
          },
        },
      }),
    ]
  },
})
