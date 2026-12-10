import { useCallback } from 'react'
import { apiUrl } from '../../lib/system-adapter'
import { useToast } from '../../lib/toast'
import {
  beginExpertStateSync,
  commitExpertStateSync,
  commitSelectedSkillIdsSync,
  DRAFT_SESSION_KEY,
  EMPTY_EXPERT_STATE,
  queueSessionMutation,
  useSessionStore,
} from '../../stores/session'
import type { ExpertState } from '../../stores/session'
import type { SkillCatalogItem } from '../../components/chat/SkillSelector'

/** 专家不可用原因码 → 用户可读文案（码与后端 ExpertErrorCode 一致）。 */
export const EXPERT_UNAVAILABLE_TEXT: Record<string, string> = {
  EXPERT_UNAVAILABLE: '该专家已不可用：未部署或已被移除，请重新选择专家或继续不使用专家',
  MODULE_DISABLED: '该专家已被管理员禁用，请重新选择专家或继续不使用专家',
  EXTERNAL_SKILLS_CONFLICT: '当前会话保留了其他专家的技能，请重新选择专家以清理旧技能后再发送',
  EXPERT_ID_AMBIGUOUS: '该专家名称存在歧义，请重新选择',
  EXPERT_PROMPT_MISSING: '该专家的人格文件缺失',
  EXPERT_NOT_FOUND: '所选专家或技能已不可用，请重新选择',
}

/** 从失败响应里取可读原因；后端用 `detail.{code,message}` 表达业务错误。 */
export async function readExpertFailureReason(response: Response): Promise<string | null> {
  const body = (await response.json().catch(() => null)) as { detail?: unknown } | null
  const detail = body?.detail
  if (typeof detail === 'string') return detail.trim() || null
  if (!detail || typeof detail !== 'object') return null
  const { code, message } = detail as Record<string, unknown>
  const codeText = typeof code === 'string' ? code.trim() : ''
  const messageText = typeof message === 'string' ? message.trim() : ''
  if (codeText && messageText) return `${codeText}：${messageText}`
  return messageText || codeText || null
}

/**
 * 会话级专家选择 / 取消。
 *
 * 输入框专家面板与「专家·技能」页的详情弹窗共用这一份实现：两处都要处理
 * 「无会话时写草稿态、有会话时串行写服务端 + 版本号防旧响应覆盖」，
 * 各写一套必然分叉（曾因提前清空导致 skill_scope_denied）。
 */
export function useExpertSelection(token: string | null) {
  const { toast } = useToast()
  const activeConvId = useSessionStore((s) => s.activeConvId)

  /**
   * 写入失败后回读服务端权威状态；回读本身再失败则提交失败前的本地快照。
   *
   * 回读失败不额外提示：用户已经看到「选择失败」的 toast，再报一次网络错误
   * 属于噪声；此时本地状态退回操作前，界面与服务端仍然一致。
   */
  const recoverExpertState = useCallback(
    async (convId: string, previous: ExpertState, version: number) => {
      let recovered = previous
      try {
        const res = await fetch(apiUrl(`/api/sessions/${encodeURIComponent(convId)}`), {
          headers: { Authorization: `Bearer ${token}` },
        })
        if (res.ok) {
          const data = (await res.json()) as { expert_state?: ExpertState }
          if (data.expert_state) recovered = data.expert_state
        }
      } catch {
        // 保留 previous：见上方注释
      }
      commitExpertStateSync(convId, version, recovered)
    },
    [token],
  )

  /** 选择专家；返回是否成功（草稿态恒成功）。 */
  const selectExpert = useCallback(
    async (expertId: string): Promise<boolean> => {
      if (!activeConvId) {
        const current =
          useSessionStore.getState().expertStates[DRAFT_SESSION_KEY] ?? EMPTY_EXPERT_STATE
        useSessionStore.getState().setExpertState(DRAFT_SESSION_KEY, {
          ...current,
          expert_id: expertId,
          source: 'user',
        })
        return true
      }
      const conversationId = activeConvId
      let ok = false
      await queueSessionMutation(conversationId, async () => {
        const previous =
          useSessionStore.getState().expertStates[conversationId] ?? EMPTY_EXPERT_STATE
        const version = beginExpertStateSync(conversationId)
        try {
          const res = await fetch(
            apiUrl(`/api/sessions/${encodeURIComponent(conversationId)}/expert`),
            {
              method: 'POST',
              headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
              body: JSON.stringify({ expert_id: expertId }),
            },
          )
          if (!res.ok) {
            const reason = await readExpertFailureReason(res)
            toast(`选择专家失败：${reason ?? '请求失败，请稍后重试'}`, 'error')
          } else {
            const next = (await res.json()) as ExpertState
            commitExpertStateSync(conversationId, version, next)
            ok = true
            return
          }
        } catch {
          toast('选择专家失败，请检查网络后重试', 'error')
        }
        await recoverExpertState(conversationId, previous, version)
      })
      return ok
    },
    [activeConvId, queueSessionMutation, recoverExpertState, toast, token],
  )

  const cancelExpert = useCallback(async (): Promise<boolean> => {
    if (!activeConvId) {
      const current =
        useSessionStore.getState().expertStates[DRAFT_SESSION_KEY] ?? EMPTY_EXPERT_STATE
      useSessionStore.getState().setExpertState(DRAFT_SESSION_KEY, {
        ...current,
        expert_id: null,
        source: null,
      })
      return true
    }
    const conversationId = activeConvId
    let ok = false
    await queueSessionMutation(conversationId, async () => {
      const previous =
        useSessionStore.getState().expertStates[conversationId] ?? EMPTY_EXPERT_STATE
      const version = beginExpertStateSync(conversationId)
      try {
        const res = await fetch(
          apiUrl(`/api/sessions/${encodeURIComponent(conversationId)}/expert`),
          { method: 'DELETE', headers: { Authorization: `Bearer ${token}` } },
        )
        if (!res.ok) {
          const reason = await readExpertFailureReason(res)
          toast(`取消专家失败：${reason ?? '请求失败，请稍后重试'}`, 'error')
        } else {
          const next = (await res.json()) as ExpertState
          commitExpertStateSync(conversationId, version, next)
          ok = true
          return
        }
      } catch {
        toast('取消专家失败，请检查网络后重试', 'error')
      }
      await recoverExpertState(conversationId, previous, version)
    })
    return ok
  }, [activeConvId, queueSessionMutation, recoverExpertState, toast, token])

  /**
   * 切换专家前清理不属于目标包的技能选择。
   *
   * 所有专家切换入口都必须经过这里；后端保留用户显式技能选择，不在选择
   * 专家时隐式改写。目录未加载成功时跳过清理，避免空清单误删全部选择。
   */
  const pruneSkillsForExpert = useCallback(
    async (
      expertId: string | null,
      skills: SkillCatalogItem[],
      skillsLoaded: boolean,
    ): Promise<boolean> => {
      // 取消专家只改变专家字段；无专家会话仍可保留显式技能组合。
      if (expertId === null) return true
      const currentBeforeLoad =
        useSessionStore.getState().expertStates[
          activeConvId ?? DRAFT_SESSION_KEY
        ] ?? EMPTY_EXPERT_STATE
      if (!skillsLoaded && currentBeforeLoad.selected_skill_ids.length > 0) {
        toast('技能目录尚未加载，无法核对旧技能，暂未切换专家', 'error')
        return false
      }
      if (!skillsLoaded) return true
      const available = new Set(
        skills
          .filter((skill) => skill.pluginName === 'base' || skill.pluginName === expertId)
          .map((skill) => skill.id),
      )
      if (!activeConvId) {
        const current =
          useSessionStore.getState().expertStates[DRAFT_SESSION_KEY] ?? EMPTY_EXPERT_STATE
        const keep = current.selected_skill_ids.filter((id) => available.has(id))
        useSessionStore.getState().setSelectedSkillIds(DRAFT_SESSION_KEY, keep)
        return true
      }
      const conversationId = activeConvId
      try {
        let cleaned = true
        await queueSessionMutation(conversationId, async () => {
          const version = beginExpertStateSync(conversationId)
          const latest =
            useSessionStore.getState().expertStates[conversationId] ?? EMPTY_EXPERT_STATE
          const kept = latest.selected_skill_ids.filter((id) => available.has(id))
          if (kept.length === latest.selected_skill_ids.length) return
          const res = await fetch(
            apiUrl(`/api/sessions/${encodeURIComponent(conversationId)}/skills`),
            {
              method: 'PUT',
              headers: {
                Authorization: `Bearer ${token}`,
                'Content-Type': 'application/json',
              },
              body: JSON.stringify({ selected_skill_ids: kept }),
            },
          )
          if (!res.ok) throw new Error(`HTTP ${res.status}`)
          const data = (await res.json()) as { selected_skill_ids: string[] }
          if (!commitSelectedSkillIdsSync(conversationId, version, data.selected_skill_ids)) {
            cleaned = false
          }
        })
        return cleaned
      } catch {
        toast('技能选择同步失败，未切换专家', 'error')
        return false
      }
    },
    [activeConvId, queueSessionMutation, toast, token],
  )

  return { selectExpert, cancelExpert, pruneSkillsForExpert }
}
