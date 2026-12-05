import type { PanelFile } from './workspaceFiles'

export interface UploadDirNode {
  name: string
  path: string
  dirs: UploadDirNode[]
  files: PanelFile[]
}

/** 语义会话 ID → 磁盘目录名，与后端 session_dir_name 保持同一规则。 */
export function sessionDirName(sessionId: string): string {
  return sessionId.replace(/#/g, '-').replace(/:/g, '-')
}

function sortTree(node: UploadDirNode) {
  node.dirs.sort((a, b) => a.name.localeCompare(b.name, 'zh'))
  node.files.sort((a, b) => b.mtimeMs - a.mtimeMs)
  node.dirs.forEach(sortTree)
}

/** 多 session inbox 合并成一棵树，路径前缀必须与后端返回的磁盘目录名一致。 */
export function buildUploadTree(roots: string[], files: PanelFile[], dirs: string[]): UploadDirNode {
  const root: UploadDirNode = { name: '', path: '__uploads__', dirs: [], files: [] }
  const map = new Map<string, UploadDirNode>([['', root]])

  const ensureDir = (rel: string): UploadDirNode => {
    const existing = map.get(rel)
    if (existing) return existing
    const idx = rel.lastIndexOf('/')
    const parentRel = idx >= 0 ? rel.slice(0, idx) : ''
    const parent = ensureDir(parentRel)
    const node: UploadDirNode = { name: rel.slice(idx + 1), path: `__uploads__/${rel}`, dirs: [], files: [] }
    parent.dirs.push(node)
    map.set(rel, node)
    return node
  }

  const relOf = (path: string): string | null => {
    for (const rootPath of roots) {
      if (path.startsWith(`${rootPath}/`)) return path.slice(rootPath.length + 1)
    }
    return null
  }

  for (const dirPath of dirs) {
    const rel = relOf(dirPath)
    if (rel) ensureDir(rel)
  }
  for (const file of files) {
    const rel = relOf(file.path)
    if (!rel) continue
    const idx = rel.lastIndexOf('/')
    const parent = ensureDir(idx >= 0 ? rel.slice(0, idx) : '')
    parent.files.push(file)
  }
  sortTree(root)
  return root
}
