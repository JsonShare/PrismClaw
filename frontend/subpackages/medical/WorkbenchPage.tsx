/**
 * 医疗域 · 工作台入口
 *
 * 契约：本文件路径与导出名是**全域统一的约定**，由编译器按标准推导
 * （`<分包>/WorkbenchPage.tsx` → 导出 `WorkbenchPage`），无需在 domains.yaml 声明。
 * 必须保持在分包根目录，不可移入 src/；缺失时编译期直接报错。
 *
 * 文件与导出名统一为 `WorkbenchPage`（不带域名前缀）：分包目录本身已表达域，
 * 重复域前缀只会让不同域的入口叫法各不相同。
 *
 * 样式层在此统一导入一次，按宿主 theme/ 的三分结构组织：
 *   medical.css + v3-records.css + patient-detail.css  主题无关的结构与令牌转发
 *   light.css / dark.css          各自由 [data-theme] 作用域隔离的专属值
 * 明暗切换由宿主 stores/ui.ts 写 document.documentElement 的 data-theme 驱动，
 * 域无需自己监听 prefers-color-scheme —— 宿主「跟随系统」时已把它翻成 data-theme。
 */

import { MedicalWorkbenchApp } from './src/app/MedicalWorkbenchApp'
import type { WorkbenchPageProps } from '@/domains/registry'
import './src/styles/medical.css'
import './src/styles/v3-records.css'
import './src/styles/patient-detail.css'
import './src/styles/light.css'
import './src/styles/dark.css'

/**
 * props 统一用核心的 `WorkbenchPageProps`，域内不另起 `XxxWorkbenchPageProps`
 * —— 宿主只按这一份契约下发 page / pageNonce，复制一份只会两边漂移。
 */
export function WorkbenchPage({ page, pageNonce }: WorkbenchPageProps) {
  return <MedicalWorkbenchApp page={page} pageNonce={pageNonce} />
}

export default WorkbenchPage
