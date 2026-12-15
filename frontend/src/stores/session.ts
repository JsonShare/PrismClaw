import { create } from 'zustand'
import type { Conversation } from '../types'
import { getAuthUserId } from '../lib/system-adapter'
import { readUserScopedStorage, writeUserScopedStorage } from '../lib/userScope'

export const DRAFT_SESSION_KEY = '__draft__'

export interface ExpertState {
  expert_id: string | null
  source: string | null
  selected_skill_ids: string[]
  /** 后端判定的不可用原因码（EXPERT_UNAVAILABLE / EXPERT_NOT_FOUND 等）；可用时为 null */
  unavailable_reason: string | null
}

export const EMPTY_EXPERT_STATE: ExpertState = {
  expert_id: null,
  source: null,
  selected_skill_ids: [],
  unavailable_reason: null,
}

interface ExpertStateVersion {
  next: number
  committed: number
}

const expertStateVersions = new Map<string, ExpertStateVersion>()
const sessionMutationQueues = new Map<string, Promise<void>>()

/** 同一会话串行写入；前序失败不阻塞后续，本次失败仍由调用方处理。 */
export function queueSessionMutation(
  conversationId: string,
  mutation: () => Promise<void>,
): Promise<void> {
  const previous = sessionMutationQueues.get(conversationId) ?? Promise.resolve()
  const result = previous.then(mutation)
  const tail = result.catch(() => {})
  sessionMutationQueues.set(conversationId, tail)
  void tail.then(() => {
    if (sessionMutationQueues.get(conversationId) === tail) {
      sessionMutationQueues.delete(conversationId)
    }
  })
  return result
}

function expertStateVersion(id: string): ExpertStateVersion {
  const current = expertStateVersions.get(id) ?? { next: 0, committed: 0 }
  expertStateVersions.set(id, current)
  return current
}

function nextExpertStateVersion(id: string): number {
  const current = expertStateVersion(id)
  current.next += 1
  return current.next
}

function commitExpertStateVersion(id: string, version: number): boolean {
  const current = expertStateVersion(id)
  if (version < current.committed) return false
  current.committed = version
  return true
}

/** 操作按发起顺序取号；较新的成功提交压过旧响应，失败的回读不阻塞旧写入。 */
export function beginExpertStateSync(id: string): number {
  return nextExpertStateVersion(id)
}

const ACTIVE_CONV_KEY = 'prismclaw-active-conv'

function loadInitialActiveConvId(): string | null {
  if (typeof window === 'undefined') return null
  try {
    const stored = readUserScopedStorage(ACTIVE_CONV_KEY, getAuthUserId())
    window.localStorage.removeItem(ACTIVE_CONV_KEY)
    if (stored && typeof stored === 'string') {
      const s = stored.trim()
      return s ? s : null
    }
  } catch {}
  return null
}

function persistActiveConvId(id: string | null): void {
  writeUserScopedStorage(ACTIVE_CONV_KEY, getAuthUserId(), id)
  try { window.localStorage.removeItem(ACTIVE_CONV_KEY) } catch {}
}

interface SessionState {
  conversations: Conversation[]
  activeConvId: string | null
  expertStates: Record<string, ExpertState>
  /** 会话列表是否已至少成功加载过一次（刷新后用于避免误清空恢复的 activeConvId） */
  sessionsLoaded: boolean
  /** 是否仍有未加载的会话分页；为 true 时列表不完整，不能据此判定会话不存在 */
  sessionsHasMore: boolean
}

interface SessionActions {
  setConversations: (conversations: Conversation[]) => void
  resetForUserChange: () => void
  markSessionsLoaded: () => void
  setSessionsHasMore: (hasMore: boolean) => void
  updateConversations: (updater: (prev: Conversation[]) => Conversation[]) => void
  prependConversation: (conv: Conversation) => void
  removeConversation: (id: string) => string | null
  setActiveConvId: (id: string | null) => void
  setExpertState: (id: string, state: ExpertState, version?: number) => boolean
  setSelectedSkillIds: (id: string, selectedSkillIds: string[], version?: number) => boolean
}

type SessionStore = SessionState & SessionActions

export const useSessionStore = create<SessionStore>((set, get) => ({
  conversations: [],
  activeConvId: loadInitialActiveConvId(),
  expertStates: {},
  sessionsLoaded: false,
  sessionsHasMore: true,

  setConversations: (conversations) => set({ conversations }),

  resetForUserChange: () => {
    persistActiveConvId(null)
    set({
      conversations: [],
      activeConvId: null,
      expertStates: {},
      sessionsLoaded: false,
      sessionsHasMore: true,
    })
  },

  markSessionsLoaded: () => set({ sessionsLoaded: true }),

  setSessionsHasMore: (hasMore) => set({ sessionsHasMore: hasMore }),

  updateConversations: (updater) =>
    set((state) => ({ conversations: updater(state.conversations) })),

  prependConversation: (conv) =>
    set((state) => {
      if (state.conversations.some((c) => c.id === conv.id)) {
        return state
      }
      return { conversations: [conv, ...state.conversations] }
    }),

  removeConversation: (id) => {
    const { conversations, activeConvId } = get()
    const remaining = conversations.filter((c) => c.id !== id)
    set({ conversations: remaining })
    if (activeConvId === id) {
      return remaining[0]?.id ?? null
    }
    return activeConvId
  },

  setActiveConvId: (id) => {
    persistActiveConvId(id)
    set({ activeConvId: id })
  },

  setExpertState: (id, expertState, version) => {
    const next = version ?? nextExpertStateVersion(id)
    if (!commitExpertStateVersion(id, next)) return false
    set((state) => ({ expertStates: { ...state.expertStates, [id]: expertState } }))
    return true
  },

  setSelectedSkillIds: (id, selectedSkillIds, version) => {
    const next = version ?? nextExpertStateVersion(id)
    if (!commitExpertStateVersion(id, next)) return false
    set((state) => ({
      expertStates: {
        ...state.expertStates,
        [id]: {
          ...(state.expertStates[id] ?? EMPTY_EXPERT_STATE),
          selected_skill_ids: selectedSkillIds,
        },
      },
    }))
    return true
  },
}))

export function commitExpertStateSync(id: string, version: number, state: ExpertState): boolean {
  return useSessionStore.getState().setExpertState(id, state, version)
}

export function commitSelectedSkillIdsSync(
  id: string,
  version: number,
  selectedSkillIds: string[],
): boolean {
  return useSessionStore.getState().setSelectedSkillIds(id, selectedSkillIds, version)
}
