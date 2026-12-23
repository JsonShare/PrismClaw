import type { WorkbenchPageProps } from '@/domains/registry'
import { PersonalWorkbenchApp } from './src/app/PersonalWorkbenchApp'
import './src/styles/personal.css'

/**
 * personal 域工作台入口。
 *
 * 文件名与导出名固定为 `WorkbenchPage`（规范 §5.1）：编译器按约定推导路径，
 * 写成 `PersonalWorkbenchPage` 会让每个域的入口名各不相同，跨域对照要翻一层。
 */
export function WorkbenchPage({ page, pageNonce }: WorkbenchPageProps) {
  return <PersonalWorkbenchApp page={page} pageNonce={pageNonce} />
}

export default WorkbenchPage
