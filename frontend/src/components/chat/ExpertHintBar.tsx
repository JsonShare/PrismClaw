import { useState } from 'react'
import { Loader2, Sparkles, X } from 'lucide-react'
import { authedUrl } from '../../lib/system-adapter'
import type { ExpertHintCandidate } from '../../lib/chat/expertHint'
import { monogram } from './monogram'

/**
 * 弱条头像：始终占 20px，有图用图，无图或坏图用首字母块。
 * 失败状态留在 React state 里，不直接改 DOM；候选切换后新组件会重新尝试加载。
 */
function HintAvatar({
  name,
  avatarUrl,
  token,
}: {
  name: string
  avatarUrl: string
  token: string | null
}) {
  const [failed, setFailed] = useState(false)
  if (avatarUrl && !failed) {
    return (
      <img
        src={authedUrl(avatarUrl, token)}
        alt=""
        aria-hidden
        onError={() => setFailed(true)}
        className="h-5 w-5 shrink-0 rounded-full object-cover ring-1 ring-[var(--c-border)]"
      />
    )
  }
  return (
    <span
      aria-hidden
      className="grid h-5 w-5 shrink-0 place-items-center rounded-full bg-[var(--c-accent-soft)] text-[length:10px] font-semibold leading-none text-[var(--c-accent)]"
    >
      {monogram(name)}
    </span>
  )
}

/**
 * 弱推荐条：紧贴输入框上方的一行，不阻断输入、不占卡片面积。
 *
 * 两路来源共用本组件（模型与合并规则见 lib/chat/expertHint.ts）：
 * - 推荐卡片 30s 未操作后降级写入的候选（store.expertHint）
 * - 输入停顿 1s 后 `/api/experts/suggest` 返回的非空候选（覆盖写入同一个槽）
 * 槽位持久保留：发送消息 / 清空输入 / 轮次切换都不会让它消失，只有用户 ×、
 * 点选成功（ChatArea 的 dismissExpertHint）或下一次推荐更新才变化。
 * 本组件只做展示与点选（回调由 ChatArea 提供：可用性检查 → 旧技能清理 → 写会话专家），
 * 成功才收起；失败保留候选可重试。关闭只隐藏，不做任何后端调用。
 */
export default function ExpertHintBar({
  candidates,
  token,
  onPick,
  onDismiss,
}: {
  candidates: ExpertHintCandidate[]
  token: string | null
  onPick: (expertId: string) => Promise<boolean>
  onDismiss: () => void
}) {
  const [picking, setPicking] = useState<string | null>(null)

  if (candidates.length === 0) return null

  const handlePick = async (expertId: string) => {
    if (picking) return
    setPicking(expertId)
    try {
      const ok = await onPick(expertId)
      if (ok) onDismiss()
    } finally {
      setPicking(null)
    }
  }

  return (
    <div className="ml-5 mr-3 mt-2.5 mb-1.5 flex min-w-0 items-center gap-3">
      <Sparkles size={13} className="shrink-0 text-[var(--c-accent)]" aria-hidden />
      <span className="shrink-0 text-[length:var(--fs-sm)] text-[var(--c-text-tertiary)]">
        为你推荐
      </span>
      <div className="flex min-w-0 flex-wrap items-center gap-2.5">
        {candidates.map((candidate) => (
          <button
            key={candidate.id}
            type="button"
            onClick={() => void handlePick(candidate.id)}
            disabled={picking !== null}
            aria-busy={picking === candidate.id || undefined}
            title={candidate.description || candidate.name}
            className="group flex h-7 items-center gap-2 rounded-full border border-[var(--c-border)] bg-[var(--c-surface)] pl-1.5 pr-3 text-[length:var(--fs-sm)] font-medium text-[var(--c-text)] transition-colors hover:border-[var(--c-accent)] hover:bg-[var(--c-accent-soft)] hover:text-[var(--c-accent)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--c-ring)] disabled:opacity-60"
          >
            <HintAvatar name={candidate.name} avatarUrl={candidate.avatarUrl} token={token} />
            <span className="max-w-[12rem] truncate">{candidate.name}</span>
            {picking === candidate.id && (
              <Loader2 size={12} className="shrink-0 animate-spin text-[var(--c-accent)]" />
            )}
          </button>
        ))}
      </div>
      <button
        type="button"
        onClick={onDismiss}
        disabled={picking !== null}
        className="btn btn-icon btn-ghost ml-auto shrink-0"
        title="关闭推荐"
        aria-label="关闭推荐"
      >
        <X size={13} />
      </button>
    </div>
  )
}
