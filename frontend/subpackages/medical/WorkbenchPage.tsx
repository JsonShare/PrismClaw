import type { WorkbenchPageProps } from '@/domains/registry'
import { MedicalWorkbenchApp } from './src/app/MedicalWorkbenchApp'
import './src/styles/medical.css'

/**
 * medical 域工作台入口。
 *
 * 文件名与导出名固定为 `WorkbenchPage`（规范 §5.1）：编译器按约定推导路径，
 * 写成 `MedicalWorkbenchPage` 会让每个域的入口名各不相同，跨域对照要翻一层。
 *
 * `page` 与 `pageNonce` 都必须透传：本域有两页（医学翻译 / 智能病历），侧栏
 * 点击靠 `page` 下行传意图；重复点击当前项时核心只自增 `pageNonce`，靠它
 * 触发「重置该页」。少传任何一个，对应能力都会被静默截断。
 */
export function WorkbenchPage({ page, pageNonce }: WorkbenchPageProps) {
  return <MedicalWorkbenchApp page={page} pageNonce={pageNonce} />
}

export default WorkbenchPage
