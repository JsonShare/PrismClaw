import { useState } from 'react'
import { X } from 'lucide-react'
import { authedUrl } from '../../lib/system-adapter'
import type { ExpertRecommendCandidate } from '../../types'
import { monogram } from './monogram'

/**
 * 专家推荐卡片（纯渲染 + 点选回调）。
 *
 * 数据来自 conv 级 `expertRecommend`（WS expert.recommend，后到覆盖）；本组件
 * 不碰 runGate、不挂起输入。点选链路在 ChatArea：isExpertAvailable →
 * pruneSkillsForExpert → selectExpert，成功才回调 onPick 关闭卡片；失败保留
 * 卡片重试。关闭仅隐藏（onDismiss），不做任何后端调用。
 *
 * 头像 URL 一律取自 `/api/experts` 目录项（服务端单点生成、含 mtime 版本号），
 * 与 PluginSelector / ChatInputBox 同一约定；缺图走 monogram，不手拼路由。
 */
export default function ExpertRecommendCard({
  candidates,
  avatarUrls,
  token,
  onPick,
  onDismiss,
}: {
  candidates: ExpertRecommendCandidate[]
  avatarUrls: Record<string, string | undefined>
  token: string | null
  onPick: (expertPackage: string) => Promise<boolean>
  onDismiss: () => void
}) {
  const [picking, setPicking] = useState<string | null>(null)

  if (candidates.length === 0) return null

  const handlePick = async (expertPackage: string) => {
    if (picking) return
    setPicking(expertPackage)
    try {
      const ok = await onPick(expertPackage)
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
        {candidates.map((c) => {
          const name = c.name || c.package
          const avatarUrl = avatarUrls[c.package]
          return (
            <li
              key={c.package}
              className="flex items-start gap-3 px-4 py-3 border-b border-[var(--c-border)]/40 last:border-b-0"
            >
              <span className="grid h-9 w-9 shrink-0 place-items-center overflow-hidden rounded-full bg-[var(--c-accent)] text-[length:var(--fs-xs)] font-semibold text-[var(--c-btn-primary-fg)]">
                {avatarUrl ? (
                  <img
                    src={authedUrl(avatarUrl, token)}
                    alt=""
                    className="h-full w-full object-cover"
                  />
                ) : (
                  monogram(name)
                )}
              </span>
              <div className="min-w-0 flex-1">
                <div className="text-[length:var(--fs-md)] font-semibold leading-tight text-[var(--c-text)]">
                  {name}
                </div>
                {c.description && (
                  <p className="mt-0.5 text-[length:var(--fs-xs)] leading-snug text-[var(--c-text-secondary)]">
                    {c.description}
                  </p>
                )}
                {c.reason && (
                  <p className="mt-1 text-[length:var(--fs-xs)] leading-snug text-[var(--c-accent)]">
                    {c.reason}
                  </p>
                )}
              </div>
              <button
                type="button"
                onClick={() => void handlePick(c.package)}
                disabled={picking !== null}
                className="btn btn-md btn-secondary shrink-0 self-center"
              >
                {picking === c.package ? '切换中…' : '选用'}
              </button>
            </li>
          )
        })}
      </ul>
    </div>
  )
}
