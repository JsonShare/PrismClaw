import { create } from 'zustand'
import { DEFAULT_WORKSPACE_ID, DEFAULT_WORKSPACE_NAME, type Theme, type Workspace } from '../types'
import type { ComposerPrefill } from '../types/chat'
import { getAuthUserId } from '../lib/system-adapter'
import { readUserScopedStorage, writeUserScopedStorage } from '../lib/userScope'

const THEME_KEY = 'prismclaw-theme'
const WORKSPACES_LIST_KEY = 'prismclaw-workspaces-list'
const CHAT_WIDTH_KEY = 'prismclaw-chat-width'
const CHAT_FONT_KEY = 'prismclaw-chat-font'
const CHAT_FONT_SIZE_KEY = 'prismclaw-chat-font-size'
const ACTIVE_WORKSPACE_KEY = 'prismclaw-active-workspace'
const WORKBENCH_DOMAIN_KEY = 'prismclaw.workbench-domain'

/** 对话内容区宽度（px）：三档，与右侧预览栏的拖拽宽度相互独立。 */
export type ChatWidth = 800 | 1000 | 1200
export const CHAT_WIDTHS: readonly ChatWidth[] = [800, 1000, 1200]
export const CHAT_WIDTH_DEFAULT: ChatWidth = 1000

/** 对话字体：无衬线 / 衬线体 */
export type ChatFont = 'sans' | 'serif'
export const CHAT_FONTS: readonly ChatFont[] = ['sans', 'serif']
export const CHAT_FONT_DEFAULT: ChatFont = 'sans'

/** 对话正文字号（px） */
export type ChatFontSize = 13 | 14 | 15
export const CHAT_FONT_SIZES: readonly ChatFontSize[] = [13, 14, 15]
export const CHAT_FONT_SIZE_DEFAULT: ChatFontSize = 14

/** 内置 section 或动态域 section（domain:xxx 格式） */
export type AppSection = 'chat' | 'experts' | 'files' | 'outbox' | `domain:${string}`

/** 交接后「返回来源工作台」的一次性导航坐标；仅内存态，刷新即失效。 */
export interface HandoffOrigin {
  domainKey: string
  page: string
  convId: string
}

/**
 * 侧栏顶部工作台切换器的选择结果 —— 域 key，null 表示未选择。
 * 侧栏只展示选中域的菜单；未选择时不展示任何业务域菜单。
 */
export type WorkbenchDomain = string | null

/** 选择结果只缓存在本机，服务端不参与存储；读不到/被清掉即回到未选择态 */
function loadInitialDomain(): WorkbenchDomain {
  if (typeof window === 'undefined') return null
  try {
    const raw = window.localStorage.getItem(WORKBENCH_DOMAIN_KEY)
    return raw && raw.trim() ? raw.trim() : null
  } catch {
    return null
  }
}

function persistDomain(domain: WorkbenchDomain): void {
  if (typeof window === 'undefined') return
  try {
    if (domain) window.localStorage.setItem(WORKBENCH_DOMAIN_KEY, domain)
    else window.localStorage.removeItem(WORKBENCH_DOMAIN_KEY)
  } catch {}
}

function resolveSystemTheme(): 'light' | 'dark' {
  if (typeof window === 'undefined') return 'light'
  return window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light'
}

function isValidTheme(value: string | null): value is Theme {
  return value === 'dark' || value === 'light' || value === 'system'
}

function loadInitialTheme(): Theme {
  if (typeof window === 'undefined') return 'light'
  const stored = window.localStorage.getItem(THEME_KEY)
  return isValidTheme(stored) ? stored : 'light'
}

function isValidChatWidth(n: number): n is ChatWidth {
  return CHAT_WIDTHS.includes(n as ChatWidth)
}

function loadInitialChatWidth(): ChatWidth {
  if (typeof window === 'undefined') return CHAT_WIDTH_DEFAULT
  try {
    const n = Number(window.localStorage.getItem(CHAT_WIDTH_KEY))
    return isValidChatWidth(n) ? n : CHAT_WIDTH_DEFAULT
  } catch {
    return CHAT_WIDTH_DEFAULT
  }
}

function persistChatWidth(w: ChatWidth): void {
  if (typeof window === 'undefined') return
  try {
    window.localStorage.setItem(CHAT_WIDTH_KEY, String(w))
  } catch {}
}

function isValidChatFont(value: string | null): value is ChatFont {
  return value === 'sans' || value === 'serif'
}

function loadInitialChatFont(): ChatFont {
  if (typeof window === 'undefined') return CHAT_FONT_DEFAULT
  try {
    const stored = window.localStorage.getItem(CHAT_FONT_KEY)
    return isValidChatFont(stored) ? stored : CHAT_FONT_DEFAULT
  } catch {
    return CHAT_FONT_DEFAULT
  }
}

function persistChatFont(font: ChatFont): void {
  if (typeof window === 'undefined') return
  try {
    window.localStorage.setItem(CHAT_FONT_KEY, font)
  } catch {}
}

function isValidChatFontSize(n: number): n is ChatFontSize {
  return CHAT_FONT_SIZES.includes(n as ChatFontSize)
}

function loadInitialChatFontSize(): ChatFontSize {
  if (typeof window === 'undefined') return CHAT_FONT_SIZE_DEFAULT
  try {
    const n = Number(window.localStorage.getItem(CHAT_FONT_SIZE_KEY))
    return isValidChatFontSize(n) ? n : CHAT_FONT_SIZE_DEFAULT
  } catch {
    return CHAT_FONT_SIZE_DEFAULT
  }
}

function persistChatFontSize(size: ChatFontSize): void {
  if (typeof window === 'undefined') return
  try {
    window.localStorage.setItem(CHAT_FONT_SIZE_KEY, String(size))
  } catch {}
}

/**
 * 分区不持久化：刷新页面统一回到「新任务」默认菜单。
 * ChatPage 在 reload 时清掉地址栏的 domain/page/section/session 参数并强制 chat；
 * 只有新开或粘贴的深链（非 reload）才按 URL 恢复域页面。
 * 注意：`activeDomain`（侧栏工作台切换器的选择）是独立持久化的，刷新后保留，
 * 因此刷新后侧栏仍展示所选工作台的菜单，主区域回到「新任务」——这是有意为之，
 * 不随分区一起清空。
 */
const initialSection: AppSection = 'chat'

function persistWorkspaces(list: Workspace[]): void {
  writeUserScopedStorage(WORKSPACES_LIST_KEY, getAuthUserId(), JSON.stringify(list))
  try { window.localStorage.removeItem(WORKSPACES_LIST_KEY) } catch {}
}

/** 工作区 ID 规范化：与后端 clean_workspace_id 正则
 *  ^[a-zA-Z0-9_\-\u4e00-\u9fa5]+$ 对齐。前端 handleCreateServerWorkspace 用
 *  同规则替换非法字符为 '-'，这里在 load/persist 入口做兜底，防止旧版脏值
 *  或 localStorage 中残留非法字符导致前后端 ID 不一致。 */
function sanitizeWorkspaceId(raw: string): string {
  const trim = raw.trim()
  if (!trim) return 'default'
  const cleaned = trim
    .replace(/[^a-zA-Z0-9\u4e00-\u9fa5_-]+/g, '-')
    .replace(/-+/g, '-')
    .replace(/^-+|-+$/g, '')
  if (!cleaned) return 'default'
  if (cleaned === 'default') return 'default'
  return cleaned
}

/** 选中工作区持久化（2026-10-26）：theme/section/chatWidth/workspaces 之外
 *  最后一个未持久化的 UI 偏好。此前刷新即重置 'default'，造成技能面板/
 *  定时任务/文件上传的工作区语义漂移。无效 id 的回落兜底已有两道：
 *  removeWorkspace 删除时回落 + ChatPage 校验 effect 回 default。 */
function loadInitialActiveWorkspaceId(): string {
  if (typeof window === 'undefined') return 'default'
  try {
    const raw = readUserScopedStorage(ACTIVE_WORKSPACE_KEY, getAuthUserId())
    window.localStorage.removeItem(ACTIVE_WORKSPACE_KEY)
    if (!raw) return 'default'
    return sanitizeWorkspaceId(raw)
  } catch {
    return 'default'
  }
}

function persistActiveWorkspaceId(id: string): void {
  writeUserScopedStorage(ACTIVE_WORKSPACE_KEY, getAuthUserId(), id)
  try { window.localStorage.removeItem(ACTIVE_WORKSPACE_KEY) } catch {}
}

function normalizeWorkspaces(raw: unknown): Workspace[] {
  const defaultWs: Workspace = { id: DEFAULT_WORKSPACE_ID, name: DEFAULT_WORKSPACE_NAME }
  if (!Array.isArray(raw)) return [defaultWs]
  const out: Workspace[] = []
  for (const item of raw) {
    if (!item || typeof item !== 'object') continue
    const id = typeof (item as any).id === 'string' ? (item as any).id.trim() : ''
    const name = typeof (item as any).name === 'string' ? (item as any).name.trim() : ''
    if (!id) continue
    // 默认工作区是内置项：显示名固定，忽略持久化/调用方传入的 id 兜底值（例如 name='default'）
    out.push(id === DEFAULT_WORKSPACE_ID ? defaultWs : { id, name: name || id })
  }
  const byId = new Map<string, Workspace>()
  for (const w of out) byId.set(w.id, w)
  if (!byId.has(DEFAULT_WORKSPACE_ID)) byId.set(DEFAULT_WORKSPACE_ID, defaultWs)
  return Array.from(byId.values())
}

function loadInitialWorkspaces(): Workspace[] {
  if (typeof window === 'undefined') return [{ id: DEFAULT_WORKSPACE_ID, name: DEFAULT_WORKSPACE_NAME }]
  try {
    const raw = readUserScopedStorage(WORKSPACES_LIST_KEY, getAuthUserId())
    window.localStorage.removeItem(WORKSPACES_LIST_KEY)
    if (!raw) return [{ id: DEFAULT_WORKSPACE_ID, name: DEFAULT_WORKSPACE_NAME }]
    return normalizeWorkspaces(JSON.parse(raw) as unknown)
  } catch {}
  return [{ id: DEFAULT_WORKSPACE_ID, name: DEFAULT_WORKSPACE_NAME }]
}

function persistTheme(theme: Theme): void {
  if (typeof window === 'undefined') return
  try {
    window.localStorage.setItem(THEME_KEY, theme)
  } catch {
    // Safari private mode rejects setItem; the DOM attribute is already
    // applied so theme works for the current session, just won't persist.
  }
}

function applyThemeToDOM(theme: Theme): void {
  if (typeof document === 'undefined') return
  const effective = theme === 'system' ? resolveSystemTheme() : theme
  document.documentElement.setAttribute('data-theme', effective)
  persistTheme(theme)
}

/** 当前实际生效的主题（已把 system 解析成 light/dark）。
 *  供需要在 JS 端跟随主题的表现逻辑（如代码高亮主题）使用，避免各自重复解析 system。 */
export function getEffectiveTheme(): 'dark' | 'light' {
  const stored = useUiStore.getState().theme
  return stored === 'system' ? resolveSystemTheme() : stored
}

interface UiState {
  theme: Theme
  chatWidth: ChatWidth
  chatFont: ChatFont
  chatFontSize: ChatFontSize
  sidebarCollapsed: boolean
  activeSection: AppSection
  activeWorkspaceId: string
  workspaces: Workspace[]
  /** 侧栏顶部选中的工作台（域 key）；null = 未选择，胶囊显示「工作台」 */
  activeDomain: WorkbenchDomain
  /** 由其它页面（自动化页、业务域交接）写入，用于跳转会话页后预填输入框；消费方一次性取用。 */
  pendingComposerPrefill: ComposerPrefill | null
  /** 域交接（back:true）落地后的一次性返回坐标；切分区/换会话/登出即失效。 */
  handoffOrigin: HandoffOrigin | null
}

interface UiActions {
  setTheme: (theme: Theme) => void
  setChatWidth: (w: ChatWidth) => void
  setChatFont: (font: ChatFont) => void
  setChatFontSize: (size: ChatFontSize) => void
  toggleTheme: () => void
  setSidebarCollapsed: (collapsed: boolean) => void
  toggleSidebar: () => void
  setActiveSection: (section: AppSection) => void
  setActiveWorkspaceId: (workspaceId: string) => void
  setActiveDomain: (domain: WorkbenchDomain) => void
  setWorkspaces: (list: Workspace[]) => void
  resetForUserChange: () => void
  /** 确保工作区 id 已登记；已存在则原样保留（不覆盖服务端名称），仅新增时以 id 占位。 */
  ensureWorkspace: (workspaceId: string) => void
  removeWorkspace: (id: string) => void
  setPendingComposerPrefill: (value: ComposerPrefill | null) => void
  setHandoffOrigin: (origin: HandoffOrigin | null) => void
}

type UiStore = UiState & UiActions

const initialTheme = loadInitialTheme()
applyThemeToDOM(initialTheme)
const initialWorkspaces = loadInitialWorkspaces()
const initialChatWidth = loadInitialChatWidth()
const initialChatFont = loadInitialChatFont()
const initialChatFontSize = loadInitialChatFontSize()

export const useUiStore = create<UiStore>((set, get) => ({
  theme: initialTheme,
  chatWidth: initialChatWidth,
  chatFont: initialChatFont,
  chatFontSize: initialChatFontSize,
  sidebarCollapsed: false,
  activeSection: initialSection,
  activeWorkspaceId: loadInitialActiveWorkspaceId(),
  workspaces: initialWorkspaces,
  activeDomain: loadInitialDomain(),
  pendingComposerPrefill: null,
  handoffOrigin: null,

  setTheme: (theme: Theme) => {
    applyThemeToDOM(theme)
    set({ theme })
  },

  setChatWidth: (w: ChatWidth) => {
    persistChatWidth(w)
    set({ chatWidth: w })
  },

  setChatFont: (font: ChatFont) => {
    persistChatFont(font)
    set({ chatFont: font })
  },

  setChatFontSize: (size: ChatFontSize) => {
    persistChatFontSize(size)
    set({ chatFontSize: size })
  },

  toggleTheme: () => {
    const cycle: Record<Theme, Theme> = { dark: 'light', light: 'system', system: 'dark' }
    const next = cycle[get().theme]
    applyThemeToDOM(next)
    set({ theme: next })
  },

  setSidebarCollapsed: (collapsed: boolean) => set({ sidebarCollapsed: collapsed }),

  toggleSidebar: () => set((s: UiStore) => ({ sidebarCollapsed: !s.sidebarCollapsed })),

  // 分区切换是返回坐标的统一失效出口：任何离开 chat 的导航都会让旧返回按钮失效。
  setActiveSection: (section: AppSection) => set({ activeSection: section, handoffOrigin: null }),

  resetForUserChange: () => {
    const fallback = [{ id: DEFAULT_WORKSPACE_ID, name: DEFAULT_WORKSPACE_NAME }]
    persistWorkspaces(fallback)
    persistActiveWorkspaceId(DEFAULT_WORKSPACE_ID)
    persistDomain(null)
    set({
      activeSection: 'chat',
      activeWorkspaceId: DEFAULT_WORKSPACE_ID,
      workspaces: fallback,
      activeDomain: null,
      pendingComposerPrefill: null,
      handoffOrigin: null,
    })
  },

  setActiveWorkspaceId: (workspaceId: string) => {
    const next = (workspaceId || '').trim() || 'default'
    persistActiveWorkspaceId(next)
    set({ activeWorkspaceId: next })
  },
  setActiveDomain: (domain: WorkbenchDomain) => {
    const next = (domain || '').trim() || null
    persistDomain(next)
    set({ activeDomain: next })
  },
  setWorkspaces: (list: Workspace[]) => {
    const normalized = normalizeWorkspaces(list)
    persistWorkspaces(normalized)
    set({ workspaces: normalized })
  },
  ensureWorkspace: (workspaceId: string) => {
    const id = (workspaceId || '').trim()
    if (!id) return
    set((state: UiStore) => {
      const next = [...(state.workspaces || [])]
      // 已登记则原样保留：服务端名称优先于调用方用 id 做的占位
      if (next.some((w) => w.id === id)) return state
      next.push({ id, name: id })
      const normalized = normalizeWorkspaces(next)
      persistWorkspaces(normalized)
      return { workspaces: normalized }
    })
  },
  removeWorkspace: (id: string) => {
    const wid = (id || '').trim()
    if (!wid || wid === 'default') return
    set((state: UiStore) => {
      const next = (state.workspaces || []).filter((w) => w.id !== wid)
      const normalized = normalizeWorkspaces(next)
      persistWorkspaces(normalized)
      const active = state.activeWorkspaceId === wid ? 'default' : state.activeWorkspaceId
      persistActiveWorkspaceId(active)
      return { workspaces: normalized, activeWorkspaceId: active }
    })
  },
  setPendingComposerPrefill: (value: ComposerPrefill | null) => set({ pendingComposerPrefill: value }),
  setHandoffOrigin: (origin: HandoffOrigin | null) => set({ handoffOrigin: origin }),
}))

// 当用户选择"跟随系统"时，监听系统主题变化并自动切换 data-theme
if (typeof window !== 'undefined') {
  const media = window.matchMedia('(prefers-color-scheme: dark)')
  media.addEventListener('change', () => {
    if (useUiStore.getState().theme === 'system') {
      applyThemeToDOM('system')
    }
  })
}
