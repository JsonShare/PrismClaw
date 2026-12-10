export interface OrderedMessage {
  id: string
  seq?: number
  turnOrder?: number
}

/**
 * 显示排序只使用 turnOrder 定位跨轮位置；seq 仅用于同轮稳定顺序。
 * 缺少 turnOrder 的本地临时项保持原相对顺序，并排在已定位轮次之后。
 */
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

/**
 * sync 返回所属 assistant 的最新投影后，删除该轮临时 delivery error：
 * 既有同 decision_id 精确去重，也覆盖后续 REPAIR/COMPLETE 下发 null 的清除。
 */
export function removeSettledDeliveryErrors<T extends DeliveryErrorBearing>(
  current: T[],
  settled: T[],
): T[] {
  const decisionIds = new Set(
    settled.flatMap((message) => {
      const ids: string[] = []
      const decisionId = message.metadata?.deliveryError?.decisionId
      if (decisionId) ids.push(decisionId)
      if (message.projectionTombstone && message.id?.startsWith('delivery_failure:')) {
        ids.push(message.id.slice('delivery_failure:'.length))
      }
      if (message.role === 'system' && message.id?.startsWith('delivery_failure:')) {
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
