/**
 * PrismDoc 文档契约类型 —— 后端 `schema/document/types.py` 的 wire 镜像。
 *
 * 命名约定：wire 契约统一 camelCase，与后端 `_WireModel`（serialize_by_alias）
 * 一致；`model_dump()` 直接即 WS / REST 载荷，前端不做字段名转换。
 *
 * 唯一例外：`DocumentRef` 是 SessionTree 投影的读取形态：后端
 * `CustomEntry.data` 写入用 snake_case（见 `DocumentRefData`），`routes.py`
 * 投影成 camelCase 后由 `useSessionLoader` 直接挂进 metadata，零字段转换。
 */

/** Tiptap JSONContent 的透传形态：服务端不镜像编辑器 schema，只透传结构。 */
export interface JSONNode {
  type: string
  attrs?: Record<string, unknown>
  content?: JSONNode[]
  marks?: JSONMark[]
  text?: string
  [key: string]: unknown
}

export interface JSONMark {
  type: string
  attrs?: Record<string, unknown>
  [key: string]: unknown
}

export type DocState = 'active' | 'archived' | 'deleted'
export type DocEventActor = 'ai' | 'user' | 'revert' | 'system'
export type DocEventKind = 'create' | 'patch' | 'revert' | 'snapshot'
export type ReviewBatchStatus = 'pending' | 'confirmed' | 'rejected' | 'reverted'
export const PRISMDOC_EXTENSION = '.pdoc'

/** 3.1 PrismDoc（身份 + HEAD 指针）。content 是事件日志派生视图，由 DocumentStore.read_content() 提供。 */
export interface PrismDoc {
  id: string
  sessionId: string
  ownerUserId: string
  workspaceId: string
  title: string
  fileName: string
  kind: 'prismdoc'
  headRevision: number
  headContentHash: string
  schemaVersion: number
  state: DocState
  createdAt: string
  updatedAt: string
  messageId: string
}

/** 3.3 NodePatch 九种 op（判别联合，discriminator = op）。 */
export interface CreateDocPatch {
  op: 'create_doc'
  content: JSONNode
}
export interface ReplacePatch {
  op: 'replace'
  nodeId: string
  node: JSONNode
}
export interface InsertAfterPatch {
  op: 'insert_after'
  nodeId: string
  nodes: JSONNode[]
}
export interface InsertBeforePatch {
  op: 'insert_before'
  nodeId: string
  nodes: JSONNode[]
}
export interface DeletePatch {
  op: 'delete'
  nodeId: string
}
export interface SetTextPatch {
  op: 'set_text'
  nodeId: string
  text: string
  marks?: JSONMark[]
}
export interface SetMarksPatch {
  op: 'set_marks'
  nodeId: string
  /** 后端 Python 关键字避让：wire 字段仍为 `from`。 */
  from: number
  to: number
  marks?: JSONMark[]
}
export interface SetAttrsPatch {
  op: 'set_attrs'
  nodeId: string
  attrs: Record<string, unknown>
}
export interface MovePatch {
  op: 'move'
  nodeId: string
  afterNodeId: string | null
}

export type NodePatch =
  | CreateDocPatch
  | ReplacePatch
  | InsertAfterPatch
  | InsertBeforePatch
  | DeletePatch
  | SetTextPatch
  | SetMarksPatch
  | SetAttrsPatch
  | MovePatch

/** 3.2 DocEvent（不可变提交）。seq === headRevision，严格单调。 */
export interface DocEvent {
  seq: number
  docId: string
  sessionId: string
  messageId: string
  actor: DocEventActor
  baseRevision: number
  patches: NodePatch[]
  batchId?: string | null
  parentHash: string
  resultHash: string
  ts: string
  kind: DocEventKind
}

/** 3.4 ReviewBatch（一轮 = 一个批次）。 */
export interface ReviewBatch {
  id: string
  docId: string
  messageId: string
  baseRevision: number
  eventSeqs: number[]
  status: ReviewBatchStatus
  openedAt: string
  closedAt?: string | null
}

/** 3.7 DocQuote（段落引用只读快照，卡片只带 quoteId 不带正文）。 */
export interface DocQuote {
  quoteId: string
  docId: string
  sessionId: string
  nodeIds: string[]
  baseRevision: number
  contentHash: string
  createdAt: string
}

/** 6.1 统一信封：所有 document.* 事件必带，缺字段视为无效。 */
export interface DocumentEnvelope {
  docId: string
  sessionId: string
  messageId: string
  revision: number
  baseRevision: number
  batchId?: string | null
  contentHash: string
  ts: string
}

/** 4 · commit() 返回值。 */
export interface CommitResult {
  revision: number
  contentHash: string
}

/** SessionTree 回放得到的文档引用（4 个标量，不进 content）。 */
export interface DocumentRef {
  docId: string
  revision: number
  messageId: string
  batchId?: string
}
