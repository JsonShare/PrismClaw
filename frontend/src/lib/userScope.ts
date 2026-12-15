/** 本地用户内容的存储命名空间；账号 ID 只做键名，不参与服务端鉴权。 */
export function userScopedStorageKey(baseKey: string, userId: string): string {
  return `${baseKey}:user:${encodeURIComponent(userId)}`
}

export function readUserScopedStorage(
  baseKey: string,
  userId: string | null,
): string | null {
  if (!userId || typeof window === 'undefined') return null
  try {
    return window.localStorage.getItem(userScopedStorageKey(baseKey, userId))
  } catch {
    return null
  }
}

export function writeUserScopedStorage(
  baseKey: string,
  userId: string | null,
  value: string | null,
): void {
  if (!userId || typeof window === 'undefined') return
  try {
    const key = userScopedStorageKey(baseKey, userId)
    if (value === null) window.localStorage.removeItem(key)
    else window.localStorage.setItem(key, value)
  } catch {
    /* 隐私模式 / 配额不足：保持内存态可用 */
  }
}
