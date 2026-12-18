import type { PanelFile } from './workspaceFiles'

export interface UploadDirNode {
  name: string
  path: string
  dirs: UploadDirNode[]
  files: PanelFile[]
}

/**
 * 语义会话 ID → 磁盘目录名，与后端 infra/workspace_paths.py::session_dir_name 同一规则：
 * 路径已表达用户/工作区，目录名只保留会话自身标识（s-<后缀>，子代理追加 -sub-<id>）。
 */
export function sessionDirName(sessionId: string): string {
  const sep = sessionId.indexOf('#sub:')
  const head = sep < 0 ? sessionId : sessionId.slice(0, sep)
  const sub = sep < 0 ? null : sessionId.slice(sep + '#sub:'.length)
  const base = head.includes(':s:')
    ? `s-${head.slice(head.lastIndexOf(':s:') + ':s:'.length)}`
    : head
  return (sub === null ? base : `${base}-sub-${sub}`).replace(/[#:]/g, '-')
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
