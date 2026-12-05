/** PrismDoc 节点级 diff（P2-03 / C4）：按 attrs.nodeId 对齐顶层块节点。
 *
 * 独立纯函数，不依赖 React / Tiptap，便于直接跑 C4「手改保真」探针。
 * 未被引用的节点不进入 patches，因此用户手改过的表格 / 图片 / 公式逐字节不动。
 */
import type { JSONNode, NodePatch } from '../../../types/document'

export const NODE_ID_ATTR = 'nodeId'

/** 顺序无关的深比较。
 *
 * 实测（/tmp/pd_tiptap_probe2.mjs）：Tiptap getJSON() 与服务端 JSONContent
 * 语义完全相同，但 attrs 键顺序不同——JSON.stringify 会把每个块都判为变更，
 * 导致一次编辑触发整篇 replace，C4「手改保真」彻底失效。
 */
function stable(v: unknown): string {
  if (Array.isArray(v)) return `[${v.map(stable).join(',')}]`
  if (v && typeof v === 'object') {
    const o = v as Record<string, unknown>
    return `{${Object.keys(o).sort().map((k) => `${JSON.stringify(k)}:${stable(o[k])}`).join(',')}}`
  }
  return JSON.stringify(v)
}

function deepEqual(a: unknown, b: unknown): boolean {
  return stable(a) === stable(b)
}

function blocks(doc: JSONNode): JSONNode[] {
  return (doc.content ?? []).filter((n): n is JSONNode => !!n && typeof n === 'object')
}

/** 只剥离 attrs 里的空值键（null / undefined / ''）。
 *
 * 编辑器 schema 会注入默认 attr（例如 TextAlign 给每个段落/标题写
 * textAlign: null），而服务端 JSONContent 不带这些键。若不在 diff 入口
 * 归一化，「未设置」会被误判为变更，一次回车就产出整篇虚假 replace。
 * 只清 attrs，不碰 text / content 等语义字段；比较与产出 patch 共用同一份
 * 归一化结果，避免把 null 写回服务端事件日志。
 */
function pruneEmptyAttrs(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(pruneEmptyAttrs)
  if (value && typeof value === 'object') {
    const out: Record<string, unknown> = {}
    for (const [key, val] of Object.entries(value as Record<string, unknown>)) {
      if (key === 'attrs' && val && typeof val === 'object' && !Array.isArray(val)) {
        out[key] = Object.fromEntries(
          Object.entries(val).filter(([, av]) => av !== null && av !== undefined && av !== ''),
        )
      } else {
        out[key] = pruneEmptyAttrs(val)
      }
    }
    return out
  }
  return value
}

export function nodeId(n: JSONNode): string | null {
  const id = n.attrs?.[NODE_ID_ATTR]
  return typeof id === 'string' && id ? id : null
}

export function diffContent(prev: JSONNode, next: JSONNode): NodePatch[] {
  const oldBlocks = blocks(pruneEmptyAttrs(prev) as JSONNode)
  const newBlocks = blocks(pruneEmptyAttrs(next) as JSONNode)
  const oldById = new Map<string, JSONNode>()
  for (const n of oldBlocks) {
    const id = nodeId(n)
    if (id) oldById.set(id, n)
  }
  const patches: NodePatch[] = []

  // 1. 先删除消失的锚点，避免后续 insert 锚点错位
  for (const n of oldBlocks) {
    const id = nodeId(n)
    if (id && !newBlocks.some((m) => nodeId(m) === id)) {
      patches.push({ op: 'delete', nodeId: id })
    }
  }

  // 2. 逐块比较；连续新增段合并成一次 insert_after / insert_before
  let i = 0
  while (i < newBlocks.length) {
    const n = newBlocks[i]
    const id = nodeId(n)
    if (id && oldById.has(id)) {
      if (!deepEqual(oldById.get(id), n)) patches.push({ op: 'replace', nodeId: id, node: n })
      i += 1
      continue
    }
    const run: JSONNode[] = []
    while (i < newBlocks.length) {
      const cur = newBlocks[i]
      const curId = nodeId(cur)
      if (curId && oldById.has(curId)) break
      run.push(cur)
      i += 1
    }
    const beforeIdx = i
    const anchorAfter = [...newBlocks.slice(0, beforeIdx - run.length)].reverse()
      .find((x) => { const xid = nodeId(x); return xid && oldById.has(xid) })
    const anchorBefore = newBlocks.slice(beforeIdx)
      .find((x) => { const xid = nodeId(x); return xid && oldById.has(xid) })
    const afterId = anchorAfter ? nodeId(anchorAfter) : null
    const beforeId = anchorBefore ? nodeId(anchorBefore) : null
    if (afterId) patches.push({ op: 'insert_after', nodeId: afterId, nodes: run })
    else if (beforeId) patches.push({ op: 'insert_before', nodeId: beforeId, nodes: run })
    else if (oldBlocks.length > 0 && nodeId(oldBlocks[oldBlocks.length - 1])) {
      patches.push({ op: 'insert_after', nodeId: nodeId(oldBlocks[oldBlocks.length - 1])!, nodes: run })
    } else {
      // 空文档无法用节点锚点表达插入；首轮整篇由服务端 create 承担。
      return []
    }
  }
  return patches
}
