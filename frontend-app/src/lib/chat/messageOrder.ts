export interface OrderedMessage {
  id: string
  seq?: number
  turnOrder?: number
}

export function sortMessagesForDisplay<T extends OrderedMessage>(messages: T[]): T[] {
  return messages
    .map((message, index) => ({ message, index }))
    .sort((a, b) => {
      const ta = a.message.turnOrder
      const tb = b.message.turnOrder
      if (ta !== undefined || tb !== undefined) {
        if (ta === undefined) return 1
        if (tb === undefined) return -1
        if (ta !== tb) return ta - tb
      }
      const sa = a.message.seq ?? Number.POSITIVE_INFINITY
      const sb = b.message.seq ?? Number.POSITIVE_INFINITY
      return sa === sb ? a.index - b.index : sa - sb
    })
    .map(({ message }) => message)
}

export interface DeliveryErrorBearing {
  id?: string
  role: string
  turnOrder?: number
  projectionTombstone?: boolean
  metadata?: {
    deliveryError?: { decisionId?: string } | null
  }
}

export function removeSettledDeliveryErrors<T extends DeliveryErrorBearing>(
  current: T[],
  settled: T[],
): T[] {
  const decisionIds = new Set(
    settled.flatMap((message) => {
      const ids: string[] = []
      const decisionId = message.metadata?.deliveryError?.decisionId
      if (decisionId) ids.push(decisionId)
      if (message.id?.startsWith('delivery_failure:')) {
        ids.push(message.id.slice('delivery_failure:'.length))
      }
      return ids
    }),
  )
  const settledTurns = new Set(
    settled
      .filter((message) => message.turnOrder !== undefined && message.role !== 'error')
      .map((message) => message.turnOrder as number),
  )
  if (decisionIds.size === 0 && settledTurns.size === 0) return current
  return current.filter((message) => {
    if (message.role !== 'error' || !message.metadata?.deliveryError) return true
    const decisionId = message.metadata.deliveryError.decisionId
    if (decisionId && decisionIds.has(decisionId)) return false
    return !(message.turnOrder !== undefined && settledTurns.has(message.turnOrder))
  })
}
