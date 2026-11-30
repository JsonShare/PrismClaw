/**
 * 医疗域模块公共出口
 *
 * 唯一被外部消费的符号是 WorkbenchPage —— 入口路径与导出名按全域统一约定推导，
 * 由 scripts/compile/domains-registry.mjs 生成为
 * `import('@domains/medical/WorkbenchPage').then(m => ({ default: m.WorkbenchPage }))`。
 * 改名或移动该文件都会让懒加载失败，务必保持路径不变。
 *
 * 其余导出（视图模型 / 后端契约 / API 客户端）供域内页面与后续扩展使用。
 */

export { WorkbenchPage } from './WorkbenchPage'

/* 视图模型（页面渲染层使用） */
export type * from './src/types/view'

/* API 客户端（已接线） */
export * from './src/api/client'
