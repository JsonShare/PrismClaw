/** P2-04：diff(parent, HEAD) 的审阅渲染视图（§7.2 第 2 步）。
 *
 * 只在内存里存在：不进 commit()、不落 DocEvent、不写 contentHash、不进
 * DocQuote。复用 InsertionMark / DeletionMark（inline text marks），
 * Confirm 只切回 HEAD，Reject 走 revert 后切回新 HEAD（方案 §7.1）。
 *
 * 块级 NodePatch → inline mark 的映射：
 *   replace / set_text → 旧块 deletion + 新块 insertion（两者都保留显示）
 *   insert_before / insert_after / create_doc → 新块 insertion
 *   delete → 原块就地标 deletion（不移除）
 *   set_marks / set_attrs / move → 不改文本，AI 工具也不产出，跳过
 *
 * 顺序与后端 apply() 一致，后续 patch 可锚定前面 insert 的新块。
 */
import type { JSONNode, JSONMark, NodePatch } from '../../../types/document'

const INSERTION = 'insertion'
const DELETION = 'deletion'

export interface ReviewDiffOptions {
  /** 本轮 revision，仅用于生成确定性的 changeId，便于快照对账。 */
  revision?: number
}

function deepCopy<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T
}

/** 给节点内所有 text 节点叠加一个审阅 mark（幂等：同 type 不重复）。 */
function markText(node: JSONNode, markType: string, changeId: string): JSONNode {
  const out: JSONNode = { ...node }
  if (out.type === 'text') {
    const existing = (out.marks ?? []).filter((m) => m.type !== markType)
    const mark: JSONMark = { type: markType, attrs: { changeId, createdAt: null } }
    out.marks = [...existing, mark]
    return out
  }
  if (Array.isArray(out.content)) {
    out.content = out.content.map((child) => markText(child, markType, changeId))
  }
  return out
}

/** 在树内找 nodeId 所在的兄弟列表与下标（返回副本树内的可变引用）。 */
function locate(
  root: JSONNode,
  nodeId: string,
): { list: JSONNode[]; index: number } | null {
  const children = root.content
  if (!Array.isArray(children)) return null
  for (let i = 0; i < children.length; i += 1) {
    const child = children[i]
    if (child?.attrs?.nodeId === nodeId) return { list: children, index: i }
    const deeper = locate(child, nodeId)
    if (deeper) return deeper
  }
  return null
}

/** 派生审阅视图；空 patches 时返回 base 的等价副本（不产生任何 mark）。 */
export function buildReviewContent(
  base: JSONNode,
  patches: readonly NodePatch[],
  options: ReviewDiffOptions = {},
): JSONNode {
  const doc = deepCopy(base)
  const revision = options.revision ?? 0
  const changeId = (i: number, op: string, anchor: string) =>
    `r${revision}:${i}:${op}:${anchor}`

  patches.forEach((patch, i) => {
    switch (patch.op) {
      case 'create_doc': {
        doc.content = [markText(deepCopy(patch.content), INSERTION, changeId(i, patch.op, 'doc'))]
        break
      }
      case 'replace': {
        const at = locate(doc, patch.nodeId)
        if (!at) break
        const old = at.list[at.index]
        const deleted = markText(
          { ...old, attrs: { ...(old.attrs ?? {}), nodeId: `${patch.nodeId}:deleted` } },
          DELETION,
          changeId(i, patch.op, `${patch.nodeId}:old`),
        )
        const inserted = markText(
          { ...deepCopy(patch.node), attrs: { ...(patch.node.attrs ?? {}), nodeId: patch.nodeId } },
          INSERTION,
          changeId(i, patch.op, `${patch.nodeId}:new`),
        )
        at.list.splice(at.index, 1, deleted, inserted)
        break
      }
      case 'insert_after':
      case 'insert_before': {
        const at = locate(doc, patch.nodeId)
        if (!at) break
        const nodes = patch.nodes.map((node, k) =>
          markText(deepCopy(node), INSERTION, changeId(i, patch.op, `${patch.nodeId}:${k}`)),
        )
        at.list.splice(patch.op === 'insert_after' ? at.index + 1 : at.index, 0, ...nodes)
        break
      }
      case 'delete': {
        const at = locate(doc, patch.nodeId)
        if (!at) break
        at.list[at.index] = markText(at.list[at.index], DELETION, changeId(i, patch.op, patch.nodeId))
        break
      }
      case 'set_text': {
        const at = locate(doc, patch.nodeId)
        if (!at) break
        const old = at.list[at.index]
        const deleted = markText(
          { ...old, attrs: { ...(old.attrs ?? {}), nodeId: `${patch.nodeId}:old` } },
          DELETION,
          changeId(i, patch.op, `${patch.nodeId}:old`),
        )
        const inserted = markText(
          {
            type: 'paragraph',
            attrs: { nodeId: `${patch.nodeId}:new` },
            content: [{ type: 'text', text: patch.text }],
          },
          INSERTION,
          changeId(i, patch.op, `${patch.nodeId}:new`),
        )
        at.list.splice(at.index, 1, deleted, inserted)
        break
      }
      default:
        // set_marks / set_attrs / move 不改变可见文本，审阅视图不标色。
        break
    }
  })

  return doc
}
