import { useState } from 'react'
import { Loader2, Sparkles, X } from 'lucide-react'
import type { ConvState } from '../../stores/chat'
import { authedUrl } from '../../lib/system-adapter'
import { monogram } from './monogram'

/**
 * 弱条头像：始终占 24px，有图用图，无图或坏图用首字母块。
 * 失败状态留在 React state 里，不直接改 DOM；候选切换后新组件会重新尝试加载。
 */
function HintAvatar({ name, avatarUrl, token }: { name: string; avatarUrl?: string; token: string | null }) {
  const [failed, setFailed] = useState(false)
  if (avatarUrl && !failed) {
    return (
      <img
        src={authedUrl(avatarUrl, token)}
        alt=""
        aria-hidden
        onError={() => setFailed(true)}
        className="h-6 w-6 shrink-0 rounded-full object-cover ring-1 ring-[var(--c-border)]"
      />
    )
  }
  return (
    <span
      aria-hidden
      className="grid h-6 w-6 shrink-0 place-items-center rounded-full bg-[var(--c-accent-soft)] text-[length:11px] font-semibold leading-none text-[var(--c-accent)] ring-1 ring-[var(--c-accent)]/15"
    >
      {monogram(name)}
    </span>
  )
}

export interface ExpertHintBarProps {
  hint: NonNullable<ConvState['expertHint']>
  /** 头像鉴权用；`<img>` 只能靠查询参数带 token。 */
  token: string | null
  /** 正在落选的候选 id：选专家要等两次网络往返，慢网下没有进行中态会被反复点。 */
  pickingId: string | null
  onPick: (id: string) => void
  onDismiss: () => void
}

/**
 * 门控降级后的弱推荐条：紧贴输入框上方的一行，不阻断输入、不占卡片面积。
 * 头像与文字是同一视觉单元，不能用 display:none 把失败头像从布局里抹掉。
 */
export default function ExpertHintBar({
  hint,
  token,
  pickingId,
  onPick,
  onDismiss,
}: ExpertHintBarProps) {
  const busy = pickingId !== null
  return (
    <div className="ml-5 mr-3 mt-2.5 mb-1.5 flex min-w-0 items-center gap-3">
      <Sparkles size={13} className="shrink-0 text-[var(--c-accent)]" aria-hidden />
      <span className="shrink-0 text-[length:var(--fs-sm)] text-[var(--c-text-tertiary)]">
        为你推荐
      </span>
      <div className="flex min-w-0 flex-wrap items-center gap-2.5">
        {hint.candidates.map((candidate) => (
          <button
            key={candidate.id}
            type="button"
            onClick={() => onPick(candidate.id)}
            disabled={busy}
            aria-busy={pickingId === candidate.id || undefined}
            title={candidate.description || candidate.name}
            className="group flex items-center gap-2.5 rounded-full border border-[var(--c-border)] bg-[var(--c-surface)] py-1.5 pl-2 pr-3.5 text-[length:var(--fs-sm)] font-medium text-[var(--c-text)] transition-colors hover:border-[var(--c-accent)] hover:text-[var(--c-accent)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--c-ring)] disabled:opacity-60"
          >
            <HintAvatar name={candidate.name} avatarUrl={candidate.avatar_url} token={token} />
            <span className="max-w-[12rem] truncate">{candidate.name}</span>
            {pickingId === candidate.id && (
              <Loader2 size={11} className="shrink-0 animate-spin text-[var(--c-accent)]" />
            )}
          </button>
        ))}
      </div>
      <button
        type="button"
        onClick={onDismiss}
        disabled={busy}
        className="btn btn-icon btn-ghost ml-auto shrink-0"
        title="关闭推荐"
        aria-label="关闭推荐"
      >
        <X size={13} />
      </button>
    </div>
  )
}
