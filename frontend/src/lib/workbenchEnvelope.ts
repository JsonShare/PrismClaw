/**
 * 工作台元数据信封 —— 核心契约的 TS 镜像（与后端 `schema/content/workbench.py` 逐字对应）。
 *
 * 域只定义 `data` 载荷类型（`WorkbenchEnvelope<MyData>`），信封字段由核心统一维护；
 * 域经 `@/lib/workbenchEnvelope` 白名单引入，不重复声明镜像类型。
 */

/** 当前信封 schema 版本（与后端 `ENVELOPE_SCHEMA_VERSION` 对应）。 */
export const ENVELOPE_SCHEMA_VERSION = 1

/** 信封 `name` 最大码点数（与后端 `ENVELOPE_NAME_MAX` 对应）。 */
export const ENVELOPE_NAME_MAX = 200

export interface WorkbenchEnvelope<TData = Record<string, unknown>> {
  schemaVersion: number
  id: string
  domain: string
  name: string
  status: 'active' | 'archived'
  owner: string
  createdAt: string
  updatedAt: string
  archivedAt: string | null
  data: TData
}

/** `GET /api/workspaces/{id}/workbench-meta` 的读取状态四态。 */
export type EnvelopeLoadStatus = 'ok' | 'missing' | 'corrupt' | 'future'
