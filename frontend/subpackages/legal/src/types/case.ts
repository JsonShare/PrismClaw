/**
 * 案件看板类型 —— 后端 `backend/src/subpackages/legal/domain/case.py` 的 TS 镜像。
 *
 * 字段名与后端 pydantic 模型逐字对应（信封 + data + 案件看板请求/响应），
 * 只做传输层形状声明，不承载业务规则（规则以后端为准）。
 */

/* ── 枚举 ─────────────────────────────────────────────── */

export type CaseStatus = 'active' | 'archived'
export type StageStatus = 'active' | 'pending_material'
export type MaterialStatus = 'pending' | 'organized' | 'duplicate'
export type MaterialImportance = 'key' | 'normal' | 'ignore'
export type MaterialStance = 'ours' | 'theirs'
export type EvidenceKind = 'FACT' | 'CLAIM' | 'ANALYSIS' | 'ISSUE' | 'TODO_VERIFY'
export type VerifyStatus = '待核' | '已核'
export type IssueStatus = '待梳理' | '已梳理' | '缺口待补'
export type IssueRelation = 'proves' | 'supports' | 'refutes'
export type RunKind = 'import' | 'ai_organize' | 'handoff' | 'confirm' | 'search' | 'archive'
export type HandoffTask = 'ai_organize' | 'evidence_list' | 'cross_exam' | 'report' | 'assistant'

/**
 * 单条目损坏降级标记（后端 `merge_corrupt_entries`：读响应时把降级 raw 合并回
 * 数组并打 `corrupt: true`）。带标记的条目不是完整模型形状，UI 按"数据损坏"处理。
 */
export type Corruptible<T> = T & { corrupt?: true }

/* ── data 对象（§4.1） ────────────────────────────────── */

export interface Party {
  name: string
  role: string
}

export interface TimelineEntry {
  date: string
  event: string
  /** 引用标注（如 `E001|对方主张 · 待核`）；tone=conflict 时冲突日期并列保留。 */
  ref: string
  tone: 'normal' | 'conflict'
}

export interface Deadline {
  id: string
  due: string
  title: string
  status: string
}

export interface WorkLog {
  date: string
  text: string
}

/** 手动待办（T 编号，v9.3 概述「案件待办」）：与未完成期限合并为一张行动清单。 */
export interface TodoItem {
  id: string
  text: string
  /** `YYYY-MM-DD`；空串 = 无期限。 */
  due: string
  done: boolean
}

/** 文件事实（size/mtime/exists）：详情响应由后端扫 `materials/` 现算附加。 */
export interface FileFact {
  exists: boolean
  size: number | null
  mtime: string | null
}

export interface Material {
  id: string
  /** API 口径的 `materials/...` 相对路径（拼 AI 任务文本时才转 `project/`）。 */
  path: string
  folder: string
  source: string
  receivedAt: string
  note: string
  status: MaterialStatus
  duplicateOf: string | null
  importance: MaterialImportance | null
  category: string | null
  stance: MaterialStance | null
  submitStage: string | null
  /** 仅详情响应携带（读取时扫目录，不落元数据）。 */
  file?: FileFact
}

export interface EvidencePoint {
  id: string
  /** 可为 null —— 未挂材料的要点单列提示补挂。 */
  materialId: string | null
  sourcePage: number | null
  kind: EvidenceKind
  title: string
  content: string
  provePurpose: string
  fact: string
  verifyStatus: VerifyStatus
}

export interface Issue {
  id: string
  title: string
  claimantView: string
  opponentView: string
  status: IssueStatus
}

export interface IssueLink {
  issueId: string
  evidenceId: string
  relation: IssueRelation
}

export interface SearchRecord {
  id: string
  query: string
  scope: string
  dataAsOf: string
  receipt: string
  createdAt: string
}

export interface RunRecord {
  id: string
  kind: RunKind
  payload: Record<string, unknown>
  createdAt: string
}

export interface CaseCounts {
  materials: number
  evidence: number
  issues: number
}

export interface CaseData {
  schemaVersion: number
  cause: string
  caseNo: string
  court: string
  partyRole: string
  client: string
  parties: Corruptible<Party>[]
  stage: string
  stageStatus: StageStatus
  claimAmount: string
  /** v9.3 概述 15 字段补齐的 6 项（全部可空自由串，设计 §5.3）。 */
  executionCaseNo: string
  caseType: string
  filingDate: string
  expectedCloseDate: string
  remark: string
  judge: string
  timeline: Corruptible<TimelineEntry>[]
  deadlines: Corruptible<Deadline>[]
  workLogs: Corruptible<WorkLog>[]
  todos: Corruptible<TodoItem>[]
  materials: Corruptible<Material>[]
  evidencePoints: Corruptible<EvidencePoint>[]
  issues: Corruptible<Issue>[]
  issueLinks: Corruptible<IssueLink>[]
  searches: Corruptible<SearchRecord>[]
  runRecords: Corruptible<RunRecord>[]
  /** extra="allow：读到未知更高 schemaVersion 时保留未知字段（只读展示）。 */
  [key: string]: unknown
}

/** 信封 + data + 派生（`GET/PATCH /api/legal/case/{id}` 等的 `case` 字段）。 */
export interface CaseDetail {
  schemaVersion: number
  id: string
  domain: string
  name: string
  status: CaseStatus
  owner: string
  createdAt: string
  updatedAt: string
  archivedAt: string | null
  data: CaseData
  derived: { counts: CaseCounts }
}

/** 看板列表条目（§6.1 CaseSummary）。 */
export interface CaseSummary {
  id: string
  name: string
  status: CaseStatus
  cause: string
  stage: string
  updatedAt: string
  counts: CaseCounts
}

/* ── legal 案件看板请求/响应（§6.1 + v9.3） ─────────────── */

export interface MaterialInput {
  path: string
  folder?: string
  source?: string
  receivedAt?: string
  note?: string
}

export interface CreateCaseRequest {
  id: string
  name: string
  cause?: string
  /** 案件类别（§5.6 新建时选择；类别→专家动态绑定的依据）。 */
  caseType?: string
  caseNo?: string
  court?: string
  partyRole?: string
  client?: string
  parties?: Party[]
  stage?: string
  claimAmount?: string
  materials?: MaterialInput[]
}

/** PATCH `patch`：按字段整体替换（白名单见后端 `validate_patch`）。 */
export interface CasePatch {
  name?: string
  cause?: string
  caseNo?: string
  court?: string
  partyRole?: string
  client?: string
  stage?: string
  stageStatus?: StageStatus
  claimAmount?: string
  executionCaseNo?: string
  caseType?: string
  filingDate?: string
  expectedCloseDate?: string
  remark?: string
  judge?: string
  parties?: Party[]
  timeline?: TimelineEntry[]
  deadlines?: Deadline[]
  workLogs?: WorkLog[]
  todos?: TodoItem[]
  materials?: Material[]
  evidencePoints?: EvidencePoint[]
  issues?: Issue[]
  issueLinks?: IssueLink[]
  searches?: SearchRecord[]
}

export interface HandoffRequest {
  task: HandoffTask
  title: string
}

export interface HandoffCompleteRequest {
  status: 'committed' | 'failed' | 'cancelled'
  sessionId?: string | null
  reason?: string | null
}

export interface UploadedFile {
  path: string
  originalName: string
}

export interface SkippedFile {
  name: string
  code: string
}

export interface ReconcileRequest {
  uploaded?: UploadedFile[]
  skipped?: SkippedFile[]
}

export interface ReconcileResponse {
  registered: number
  skipped: number
  materials: Material[]
}

export type ArchiveAction = 'archive' | 'restore'

/* ── 核心 REST（设计 §6.2，域只消费不改） ──────────────── */

export interface WorkspaceItem {
  id: string
  name: string
  sandbox_tier?: string
}

export interface DeleteWorkspaceResponse {
  ok: boolean
  deleted_sessions: number
  failed_sessions: number
}

export interface SessionListItem {
  id: string
  created_at: string
  message_count: number
  last_interaction_at: string | null
  parent_session_id: string | null
  title: string | null
  type?: string
}

export interface UploadItem {
  original_name: string
  path: string
  size_bytes: number
  mime_type: string | null
}

export interface UploadSkippedItem {
  name: string
  code: string
}

export interface UploadResponse {
  files: UploadItem[]
  skipped: UploadSkippedItem[]
  session_id: string | null
}

export interface OutboxFileItem {
  workspace_id: string
  workspace_name: string
  /** 工作区根相对路径（`sessions/<目录>/outbox/...`），直接喂 `files/raw`。 */
  rel_path: string
  name: string
  ext: string
  type: string
  size_bytes: number
  mtime_ms: number
  source_session_id: string | null
  source_session_title: string | null
}

export interface OutboxResponse {
  truncated: boolean
  items: OutboxFileItem[]
}

export interface FileEntry {
  name: string
  path: string
  kind: 'dir' | 'file'
  size_bytes?: number | null
  mtime_ms?: number | null
}

export interface ListFilesResponse {
  workspace_id: string
  path: string
  entries: FileEntry[]
  offset: number
  limit: number
  has_more: boolean
}

export interface SearchMatch {
  path: string
  kind: 'dir' | 'file'
}

export interface SearchFilesResponse {
  workspace_id: string
  query: string
  matches: SearchMatch[]
  truncated: boolean
}
