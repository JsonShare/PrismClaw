/**
 * 法律域模块公共出口
 *
 * 唯一被外部消费的符号是 WorkbenchPage —— 入口路径与导出名按全域统一约定推导，
 * 由 scripts/compile/domains-registry.mjs 生成为
 * `import('@domains/legal/WorkbenchPage').then(m => ({ default: m.WorkbenchPage }))`。
 */

export { WorkbenchPage } from './WorkbenchPage'
