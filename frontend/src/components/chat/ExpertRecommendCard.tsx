import { useState } from 'react'
import { X } from 'lucide-react'
import { authedUrl } from '../../lib/system-adapter'
import type { ExpertHintCandidate } from '../../lib/chat/expertHint'
import { monogram } from './monogram'

/**
 * 专家推荐卡片（纯渲染 + 点选回调），两段式的第一段。
 *
 * 候选来自 conv 级 `expertRecommend`（WS expert.recommend，后到覆盖），经
 * `normalizeRecommendations` 归一成与弱推荐条共用的 `ExpertHintCandidate`。
 * 本组件不碰 runGate、不挂起输入。卡片停留 30s 未被点选/关闭 → ChatArea 的
 * useExpertRecommendDwell 调用 downgradeExpertRecommend：清空卡片、候选写入
 * store.expertHint，由同一个 `ExpertHintBar` 收成输入框上方的弱推荐条。
 * 卡片与弱条都不会自动消失，只有用户 ×、点选成功或下一次推荐更新才变化。
 * 点选链路在 ChatArea：isExpertAvailable → pruneSkillsForExpert → selectExpert，
 * 成功才回调 onDismiss 清掉推荐；失败保留卡片重试。关闭仅隐藏（onDismiss），
 * 不做任何后端调用。头像 URL 由归一化时从 `/api/experts` 目录项填入，缺图走 monogram。
 */
export default function ExpertRecommendCard({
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
    <div className="mx-5 mt-3 mb-1 rounded-[var(--radius-md)] border border-[var(--c-divider)] bg-[var(--c-surface-2)]">
      <div className="flex items-center justify-between px-4 py-2.5 border-b border-[var(--c-border)]/60">
        <div className="flex items-center gap-2">
          <span className="inline-flex h-1.5 w-1.5 rounded-full bg-[var(--c-accent)]" />
          <span className="text-[length:var(--fs-sm)] font-semibold text-[var(--c-text)]">
            为这个任务推荐了 {candidates.length} 个专家
          </span>
          <span className="text-[length:var(--fs-xs)] text-[var(--c-text-secondary)]">
            点选后切换会话专家；不选则按当前方式继续
          </span>
        </div>
        <button
          type="button"
          onClick={onDismiss}
          disabled={picking !== null}
          className="btn btn-icon btn-ghost"
          title="关闭"
        >
          <X size={14} />
        </button>
      </div>
      <ul className="flex flex-col">
        {candidates.map((candidate) => (
          <li
            key={candidate.id}
            className="flex items-start gap-3 px-4 py-3 border-b border-[var(--c-border)]/40 last:border-b-0"
          >
            <span className="grid h-9 w-9 shrink-0 place-items-center overflow-hidden rounded-full bg-[var(--c-accent)] text-[length:var(--fs-xs)] font-semibold text-[var(--c-btn-primary-fg)]">
              {candidate.avatarUrl ? (
                <img
                  src={authedUrl(candidate.avatarUrl, token)}
                  alt=""
                  className="h-full w-full object-cover"
                />
              ) : (
                monogram(candidate.name)
              )}
            </span>
            <div className="min-w-0 flex-1">
              <div className="text-[length:var(--fs-md)] font-semibold leading-tight text-[var(--c-text)]">
                {candidate.name}
              </div>
              {candidate.description && (
                <p className="mt-0.5 text-[length:var(--fs-xs)] leading-snug text-[var(--c-text-secondary)]">
                  {candidate.description}
                </p>
              )}
              {candidate.reason && (
                <p className="mt-1 text-[length:var(--fs-xs)] leading-snug text-[var(--c-accent)]">
                  {candidate.reason}
                </p>
              )}
            </div>
            <button
              type="button"
              onClick={() => void handlePick(candidate.id)}
              disabled={picking !== null}
              className="btn btn-md btn-secondary shrink-0 self-center"
            >
              {picking === candidate.id ? '切换中…' : '选用'}
            </button>
          </li>
        ))}
      </ul>
    </div>
  )
}
