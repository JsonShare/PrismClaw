import type { Message } from '../../types'

export const STREAMING_MESSAGE_ID = '__streaming__'

/**
 * 展示身份与持久化身份分离：同一次回答从 live 叠加层切换到权威消息时，
 * React/virtualizer 仍看到同一个 key；服务端 message.id 继续承担同步与业务操作。
 */
export function messagePresentationKey(items: Message[], index: number): string {
  const item = items[index]
  if (!item) return String(index)
  if (item.role !== 'assistant' && item.id !== STREAMING_MESSAGE_ID) return item.id

  let assistantOrdinal = 0
  for (let cursor = index - 1; cursor >= 0; cursor -= 1) {
    const previous = items[cursor]
    if (previous.role === 'user') {
      return `assistant-turn:${previous.clientMessageId ?? previous.id}:${assistantOrdinal}`
    }
    if (previous.role === 'assistant' && previous.id !== STREAMING_MESSAGE_ID) {
      assistantOrdinal += 1
    }
  }
  return `assistant-turn:root:${assistantOrdinal}`
}
