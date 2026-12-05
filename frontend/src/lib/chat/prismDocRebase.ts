/** P2-08：断线重连 / 多标签页的事件链校验与本地 patch 重放（§6.3）。
 *
 * 边界（不臆想）：这是**锚点可达性判定**，不是完整的服务端事件重放。
 * 冲突 / 重放场景以 GET /documents/{id} 返回的派生 HEAD 为准（I5）；普通
 * commit 由回包 envelope 直接推进基准。增量事件只用来判断本地未提交的
 * NodePatch[] 能否以新 baseRevision 重放，以及事件链是否连续（漏帧检测）。
 */
import type { DocEvent, NodePatch } from '../../types/document'

export interface EventContinuity {
  ok: boolean
  /** since+1 .. headRevision 中缺失的 seq。 */
  missing: number[]
  headRevision: number
  lastSeq: number
}

/** 按 seq 幂等校验：重复 seq 不算缺失，缺口才算（C9 不重复、不丢失）。 */
export function checkEventContinuity(
  events: readonly DocEvent[],
  since: number,
  headRevision: number,
): EventContinuity {
  const seen = new Set<number>()
  let lastSeq = since
  for (const e of events) {
    if (typeof e.seq !== 'number') continue
    seen.add(e.seq)
    if (e.seq > lastSeq) lastSeq = e.seq
  }
  const missing: number[] = []
  for (let seq = since + 1; seq <= headRevision; seq += 1) {
    if (!seen.has(seq)) missing.push(seq)
  }
  return { ok: missing.length === 0, missing, headRevision, lastSeq }
}

export interface RebaseResult {
  replayable: NodePatch[]
  dropped: NodePatch[]
  newBaseRevision: number
  missing: number[]
}

/** 对 missedEvents 逐个校验 nodeId 可达后决定本地 patch 能否重新 apply。
 *
 * delete 过的锚点不可达 → 该 patch 丢弃（明确报告，不静默吞掉）；
 * replace 保留同一 nodeId（后端 apply 把身份写回新节点）→ 锚点仍可达；
 * create_doc 整篇覆盖一律不可重放，防止变相绕过按节点提交（I2 / P3-03）。
 */
export function rebasePatches(
  local: readonly NodePatch[],
  missed: readonly DocEvent[],
  headRevision: number,
  since: number,
): RebaseResult {
  const ordered = [...missed].sort((a, b) => a.seq - b.seq)
  const removedIds = new Set<string>()
  for (const ev of ordered) {
    for (const p of ev.patches ?? []) {
      if (p.op === 'delete') removedIds.add(p.nodeId)
    }
  }
  const continuity = checkEventContinuity(ordered, since, headRevision)
  const replayable: NodePatch[] = []
  const dropped: NodePatch[] = []
  for (const p of local) {
    if (p.op === 'create_doc') {
      dropped.push(p)
      continue
    }
    if ('nodeId' in p && removedIds.has(p.nodeId)) {
      dropped.push(p)
      continue
    }
    replayable.push(p)
  }
  return {
    replayable,
    dropped,
    newBaseRevision: headRevision,
    missing: continuity.missing,
  }
}
