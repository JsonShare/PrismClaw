export interface ConversationOpenRequest {
  sessionId: string
  workspaceId?: string
}

type Listener = () => void

let pending: ConversationOpenRequest | null = null
const listeners = new Set<Listener>()

function emit(): void {
  for (const listener of [...listeners]) {
    try {
      listener()
    } catch {
      // 单个消费者异常不能阻断其它消费者。
    }
  }
}

export function subscribeConversationOpen(listener: Listener): () => void {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

export function requestConversationOpen(request: ConversationOpenRequest): boolean {
  const sessionId = request.sessionId.trim()
  if (!sessionId) return false
  if (listeners.size === 0) return false
  pending = {
    sessionId,
    workspaceId: request.workspaceId?.trim() || undefined,
  }
  emit()
  return true
}

export function consumeConversationOpen(): ConversationOpenRequest | null {
  const request = pending
  pending = null
  return request
}
