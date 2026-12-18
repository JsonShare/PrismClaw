import { useCallback, useEffect, useMemo, useRef } from 'react'
import { apiUrl } from '../../lib/system-adapter'
import {
  SUGGEST_DEBOUNCE_MS,
  normalizeSuggestions,
  suggestTextOf,
} from '../../lib/chat/expertSuggest'
import { useChatStore } from '../../stores'

/**
 * 输入期专家推荐：输入停顿 1s 后调一次 `/api/experts/suggest`，把非空结果写入
 * 会话级弱推荐槽（`setExpertHint`，与推荐卡片 30s 降级共用同一个 `ExpertHintBar`）。
 *
 * 约定：
 * - 不看当前是否已选专家（只看输入文本）；已选中的那个专家在渲染层被过滤掉；
 * - 不靠 hook 本地态持有推荐：非空结果**覆盖**旧弱条（下一次推荐更新）；空结果 /
 *   失败 / 超时 / 发送后清空输入一律不碰弱条——弱条不自动消失，只有用户 × 或
 *   点选成功（`dismissExpertRecommend`）才清空；
 * - 同一段文本只请求一次（`requestedTextRef`），失败后允许同文本重试；请求失败与
 *   文本已变化时的过期响应一律丢弃。
 */
export function useExpertSuggest({
  input,
  enabled,
  token,
  hintKey,
}: {
  input: string
  enabled: boolean
  token: string | null
  hintKey: string
}): void {
  const text = useMemo(() => suggestTextOf(input), [input])

  const textRef = useRef(text)
  textRef.current = text
  const timerRef = useRef<number | null>(null)
  const abortRef = useRef<AbortController | null>(null)
  const seqRef = useRef(0)
  /** 已经为哪段文本发过请求（同一段文本不重复请求） */
  const requestedTextRef = useRef<string | null>(null)
  /** 上一次的会话键：切会话后允许同一段文本重新请求（结果写进新会话的槽位） */
  const hintKeyRef = useRef(hintKey)

  const cancelPending = useCallback(() => {
    if (timerRef.current !== null) {
      window.clearTimeout(timerRef.current)
      timerRef.current = null
    }
    abortRef.current?.abort()
    abortRef.current = null
  }, [])

  useEffect(() => {
    cancelPending()
    if (hintKeyRef.current !== hintKey) {
      hintKeyRef.current = hintKey
      requestedTextRef.current = null
    }
    if (!enabled || !token || !text) return
    if (text === requestedTextRef.current) return

    let cancelled = false
    timerRef.current = window.setTimeout(() => {
      timerRef.current = null
      if (cancelled) return
      const seq = ++seqRef.current
      const controller = new AbortController()
      abortRef.current = controller
      requestedTextRef.current = text
      void (async () => {
        try {
          const res = await fetch(apiUrl('/api/experts/suggest'), {
            method: 'POST',
            headers: {
              Authorization: `Bearer ${token}`,
              'Content-Type': 'application/json',
            },
            body: JSON.stringify({ text }),
            signal: controller.signal,
          })
          if (!res.ok) throw new Error(`HTTP ${res.status}`)
          const data = (await res.json()) as { experts?: unknown }
          if (seq !== seqRef.current || textRef.current !== text) return
          const rows = normalizeSuggestions(data?.experts)
          // 空结果不清弱条：不是一次「推荐更新」，旧推荐保持到用户 × 或下一次更新。
          if (rows.length > 0) {
            useChatStore.getState().setExpertHint(hintKey, rows)
          }
        } catch {
          if (seq !== seqRef.current) return
          // 失败静默降级：不碰弱条；允许同文本在下一轮触发时重试
          requestedTextRef.current = null
        }
      })()
    }, SUGGEST_DEBOUNCE_MS)

    return () => {
      cancelled = true
      cancelPending()
    }
  }, [text, enabled, token, hintKey, cancelPending])
}
