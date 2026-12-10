import { useCallback, useEffect, useRef, useState } from 'react'
import { StreamingAsrSession } from '../../lib/chat/streamingAsr'
import { useToast } from '../../lib/toast'

/**
 * 流式语音输入：PCM 采集 → WS 逐片段送 ASR → 边说话边出字。
 *
 * 从 ChatArea 抽出，供咨询框与「精简咨询框」（定时任务执行内容）共用。
 * 识别结果按「开始录音那一刻的正文 + 空格 + 本次识别文本」整体覆盖写回，
 * 增量片段反复改写时不做追加（与抽出前 ChatArea 的行为逐字一致）。
 */
export interface StreamingVoiceOptions {
  token: string | null
  /** 写入识别后的完整正文（调用方据此更新受控值） */
  onText: (text: string) => void
  /** 开始录音前取当前正文作为拼接基线；不传则视为空 */
  getBaseText?: () => string
  /** 返回 true 时拒绝启动（上传中 / 流式生成中 / 澄清中等），不传则恒可启动 */
  canStart?: () => boolean
  /** final / 错误后把焦点交回编辑器 */
  focusAfter?: () => void
}

export interface StreamingVoiceHandle {
  isRecording: boolean
  isTranscribing: boolean
  /** 录制中点击 = 停止并等待最终结果；否则 = 开始录制 */
  toggle: () => void
}

export function useStreamingVoiceInput(options: StreamingVoiceOptions): StreamingVoiceHandle {
  const [isRecording, setIsRecording] = useState(false)
  const [isTranscribing, setIsTranscribing] = useState(false)
  const sessionRef = useRef<StreamingAsrSession | null>(null)
  const { toast } = useToast()

  // 回调/基线每次渲染都可能换身份；经 ref 读最新版本，让 toggle 保持稳定身份，
  // 也避免录音过程中闭包里的 base 文本停留在开始那一帧之外的旧值。
  const optionsRef = useRef(options)
  optionsRef.current = options

  const toggle = useCallback(() => {
    const opts = optionsRef.current

    // 流式识别进行中 → 停止采集并等待最终结果
    if (sessionRef.current) {
      setIsRecording(false)
      setIsTranscribing(true)
      sessionRef.current.stop()
      return
    }
    if (opts.canStart?.()) return
    if (!opts.token) {
      toast('登录已过期，请重新登录', 'error')
      return
    }

    const base = (opts.getBaseText?.() ?? '').trim()
    const session = new StreamingAsrSession()
    sessionRef.current = session
    void session.start(opts.token, {
      onReady: () => setIsRecording(true),
      onPartial: (text) => {
        opts.onText(base ? `${base} ${text}` : text)
      },
      onFinal: (text) => {
        opts.onText(base ? `${base} ${text}` : text)
        setIsRecording(false)
        setIsTranscribing(false)
        sessionRef.current = null
        opts.focusAfter?.()
      },
      onError: (message) => {
        toast(message, 'error')
        setIsRecording(false)
        setIsTranscribing(false)
        sessionRef.current = null
      },
      onClosed: () => {
        // 没拿到 final 就结束（停止过早 / 上游中断）：复位 UI，保留已有文字
        if (sessionRef.current !== session) return
        sessionRef.current = null
        setIsRecording(false)
        setIsTranscribing(false)
      },
    }).catch((err: unknown) => {
      // 先取状态再 abort：abort() 会把 userClosed 置为 true
      const wasUserClosed = session.userClosed
      session.abort()
      sessionRef.current = null
      setIsRecording(false)
      setIsTranscribing(false)
      // 用户主动中断（连接尚未就绪时点停止）不算错误
      if (wasUserClosed) return
      const message = err instanceof Error ? err.message : '实时语音识别不可用'
      toast(message, 'error')
    })
  }, [toast])

  // 组件卸载时中断流式识别
  useEffect(() => {
    return () => {
      sessionRef.current?.abort()
      sessionRef.current = null
    }
  }, [])

  return { isRecording, isTranscribing, toggle }
}

export default useStreamingVoiceInput
