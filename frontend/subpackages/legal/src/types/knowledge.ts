/** 法律知识库 —— 与后端 `/api/legal/kb/*` 的契约类型。

字段命名对齐后端 `JobView`（`services/knowledge_service.py::SearchJob.view`），
不做前端自造字段：后端改了这里编译就会报错，而不是运行时静默 undefined。
 */

export type KbScope = 'laws' | 'cases' | 'legis'

/** 后端下发的分类定义 */
export interface KbScopeDef {
  key: KbScope
  label: string
  /** 该分类覆盖的语料顶层目录名，如 `['宪法', '法律', ...]` */
  top_dirs?: string[]
}

export type KbJobStatus = 'queued' | 'running' | 'succeeded' | 'failed'

/** 一条命中。粒度是「命中行」，MCP 返回什么就是什么。 */
export interface KbHit {
  path: string
  line: number
  text: string
  /** 分组名：法律 / 行政法规 / 地方 · 浙江省 / 案例 … */
  group: string
  /** 文件所属法名 */
  title: string
  /** 条号（第585条）或案例编号（第227号），整篇体为空串 */
  provision: string
}

export interface KbJobView {
  job_id: string
  query: string
  status: KbJobStatus
  stage: string
  elapsed_s: number
  error: string | null
  scope: KbScope
  scope_label: string
  hits: KbHit[]
  /** 命中行总数（各目录之和） */
  corpus_total_lines: number | null
  /** false 表示上面的数字只是下限，UI 必须显示「至少」 */
  corpus_total_exact: boolean
  /** 命中条文/文件数 */
  corpus_provision_count: number | null
  /** 命中超过单目录单次上限（100 行）而被截断的目录 */
  truncated_dirs: string[]
  /** 检索失败的目录 */
  failed_dirs: string[]
  /** 每目录命中总数（含未取回部分），键为语料顶层目录名 */
  dir_totals: Record<string, number>
}

export interface KbStartResponse {
  job_id: string
  status: KbJobStatus
  poll_interval_ms: number
}

/**
 * 探活结果（`GET /api/legal/kb/health`）。
 *
 * 只有「能不能用」一个结论：页面据此显示提示条，不展示地址、端口或底层异常。
 */
export interface KbHealth {
  available: boolean
}

/**
 * 语料规模（`GET /api/legal/kb/stats`）。
 *
 * 数据来自全文索引的目录计数，是**真实收录量**，不是估算。
 * `available: false` 时前端只显示目录名、不显示数量——不编造数字。
 */
export interface KbStats {
  available: boolean
  /** 条文文件总数 */
  total_files?: number
  /** 顶层目录 → 条文文件数，如 `{ 法律: 25609, 地方: 1041340 }` */
  dir_counts?: Record<string, number>
  /** 索引对应的语料 HEAD */
  head?: string
}

/**
 * 原文读取结果（`GET /api/legal/kb/document`）。
 *
 * 后端已把 MCP 的异构字段规范化成标量（`cite` 在 MCP 侧是对象，
 * 原样渲染会触发 React child 崩溃），这里只接收可直接显示的值。
 */
export interface KbDocument {
  path: string
  /** 标题，后端 `doc_title_of_path` 推导（处理了 `全文.md` 兜底） */
  title: string
  /** 条号，如 `第585条`、指导性案例 `第227号`；非条文体为空串 */
  provision: string
  text: string
  text_part: { chars?: number; offset?: number; next_offset?: number } | null
  /** 规范中文引用，可直接抄进文书 */
  citation: {
    /** 如 `《中华人民共和国劳动合同法》第二十二条` */
    text: string
    /** 引用基准日 */
    as_of: string
    /** MCP 原始 pincite（英文机器串，仅核对用，默认不展示） */
    raw: string
  }
  /** 官方链接（MCP cite.official_url / law_url） */
  official_url: string
  /** 该版本的生效日（MCP last_change.in_force），不是作废日 */
  version_date: string
  /** 该版本的来源法/机关（MCP last_change.law） */
  version_law: string
  /** 查询的数据时点（MCP date），默认今天 */
  as_of: string
  /**
   * MCP `in_force`：该文件在**查询时点**是否存在生效版本。
   *
   * 注意不是「这部法律现在是否仍有效」——已被取代的《合同法》也返回 true。
   * 因此 UI 不能据此显示「现行有效 / 已失效」。
   */
  in_force: boolean | null
  /** in_force 为 false 时 MCP 给出的原因原文（尚未生效 / 已被移除 等） */
  why: string
  caveats: string[]
  changes_count: number | null
}
