import type { WorkbenchPageProps } from '@/domains/registry'
import { LegalWorkbenchApp } from './src/app/LegalWorkbenchApp'
import './src/styles/legal.css'
import './src/styles/contractReview.css'
import './src/styles/knowledge.css'
import './src/styles/tools.css'
import './src/styles/case.css'

/**
 * legal 域工作台入口。
 *
 * 文件名与导出名固定为 `WorkbenchPage`（规范 §5.1）：编译器按约定推导路径，
 * 写成 `LegalWorkbenchPage` 会让每个域的入口名各不相同，跨域对照要翻一层。
 */
export function WorkbenchPage({ page, pageNonce }: WorkbenchPageProps) {
  return <LegalWorkbenchApp page={page} pageNonce={pageNonce} />
}

export default WorkbenchPage
