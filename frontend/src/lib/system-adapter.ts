/**
 * 纯 Web 适配层。
 *
 * 云端 B/S 架构下前端与后端同源，不再需要 Electron IPC 桥接。
 * 所有本地文件操作（open_default / reveal / pickDirectory）已在
 * L2-L3 移除 —— 云端用户无法触达服务器本地文件系统。
 */

/** 拼接同源 API URL。path 以 / 开头时直接返回（同源），绝对 URL 原样返回。 */
export const apiUrl = (path: string): string => {
  if (!path) return path
  if (path.startsWith('http://') || path.startsWith('https://')) return path
  return path
}

/**
 * 为受保护资源 URL 附加 `_token` 查询参数。
 *
 * `<img>` / `<video>` 等标签无法携带 Authorization 头，只能靠查询参数鉴权
 * （后端 get_current_user 两种方式都接受）。这是前端**唯一**的 token 拼装方式，
 * 避免各组件各写一遍分隔符判断。
 */
export const authedUrl = (path: string, token: string | null | undefined): string => {
  const url = apiUrl(path)
  if (!url || !token) return url
  const sep = url.includes('?') ? '&' : '?'
  return `${url}${sep}_token=${encodeURIComponent(token)}`
}

/** 在新标签页打开外链。 */
export const openExternal = (url: string): void => {
  window.open(url, '_blank', 'noopener,noreferrer')
}

/**
 * 当前登录 token —— 业务域唯一允许使用的取 token 方式。
 *
 * 存储键 `prismclaw.auth` 是核心内部实现（AuthContext 与 tasks store 也写它）。
 * 域直接读 localStorage 会在核心改键名时静默失效（表现为接口 401 而不是报错），
 * 所以域一律走这里；核心内部改存储结构时只需改这一个函数。
 */
export const getAuthToken = (): string | null => {
  return readStoredAuth().token
}

interface StoredAuthIdentity {
  token: string | null
  userId: string | null
}

function readStoredAuth(): StoredAuthIdentity {
  if (typeof window === 'undefined') return { token: null, userId: null }
  try {
    const raw = window.localStorage.getItem('prismclaw.auth')
    if (!raw) return { token: null, userId: null }
    const parsed = JSON.parse(raw) as { token?: unknown; userId?: unknown }
    const token = typeof parsed.token === 'string' ? parsed.token : null
    return { token, userId: typeof parsed.userId === 'string' ? parsed.userId : null }
  } catch {
    return { token: null, userId: null }
  }
}

function jwtSubject(token: string | null): string | null {
  if (!token) return null
  try {
    const part = token.split('.')[1]
    if (!part) return null
    const base64 = part.replace(/-/g, '+').replace(/_/g, '/')
    const padded = base64.padEnd(Math.ceil(base64.length / 4) * 4, '=')
    const payload = JSON.parse(window.atob(padded)) as { sub?: unknown }
    return typeof payload.sub === 'string' && payload.sub.trim() ? payload.sub.trim() : null
  } catch {
    return null
  }
}

/** 本地用户数据分键用的稳定身份；只用于隔离缓存，不用于接口鉴权。 */
export const getAuthUserId = (): string | null => {
  const { token, userId } = readStoredAuth()
  return userId?.trim() || jwtSubject(token)
}
