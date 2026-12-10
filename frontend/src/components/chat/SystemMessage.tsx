import { AlertCircle } from 'lucide-react'
import type { ContentBlock, Message } from '../../types'

interface Props {
  message: Message
}

function contentToText(content: string | ContentBlock[]): string {
  if (typeof content === 'string') return content
  return content
    .filter((b): b is { type: 'text'; text: string } => b.type === 'text')
    .map((b) => b.text)
    .join('\n')
}

export default function SystemMessage({ message }: Props) {
  const text = contentToText(message.content)
  if (message.id.startsWith('delivery_failure:')) {
    return (
      <div
        className="my-3 flex w-full justify-start"
        data-delivery-decision-id={message.id.slice('delivery_failure:'.length)}
      >
        <div className="flex max-w-[80%] items-start gap-2 rounded-[var(--radius-md)] border border-[var(--c-error)]/35 bg-[var(--c-error)]/5 px-3 py-2.5 text-[length:var(--fs-sm)] leading-relaxed text-[var(--c-danger)]">
          <AlertCircle size={15} className="mt-0.5 shrink-0" />
          <span className="break-words">{text}</span>
        </div>
      </div>
    )
  }
  return (
    <div className="flex w-full mb-4 justify-center">
      <span className="text-[length:var(--fs-sm)] italic text-[var(--c-text-secondary)] px-3 py-1 rounded-[var(--radius-md)] bg-[var(--c-surface)]/40 max-w-[80%] text-center">
        {text}
      </span>
    </div>
  )
}
