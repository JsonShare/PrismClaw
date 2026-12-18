import { useEffect } from 'react'
import { useChatStore } from '../../stores'

/**
 * 推荐卡片的 30s 停留计时：到点未被点选/关闭 → 降级为输入框上方的弱推荐条。
 *
 * 只驱动 store 里的降级（expertRecommend → 清空卡片 + 候选写入 expertHint 弱推荐槽），
 * 不碰输入、不阻塞发送。计时起点是 store 里记的绝对时刻（downgradeAt），
 * 切走会话再切回按剩余时间续上；旧卡残留的计时器由 downgradeExpertRecommend 的
 * toolCallId 守卫兜底。
 */
export function useExpertRecommendDwell(conversationId: string): void {
  const toolCallId = useChatStore(
    (s) => s.convStates[conversationId]?.expertRecommend?.toolCallId ?? null,
  )
  const downgradeAt = useChatStore(
    (s) => s.convStates[conversationId]?.expertRecommend?.downgradeAt ?? null,
  )

  useEffect(() => {
    if (!conversationId || !toolCallId || downgradeAt === null) return
    const timer = window.setTimeout(() => {
      useChatStore.getState().downgradeExpertRecommend(conversationId, toolCallId)
    }, Math.max(0, downgradeAt - Date.now()))
    return () => window.clearTimeout(timer)
  }, [conversationId, toolCallId, downgradeAt])
}
