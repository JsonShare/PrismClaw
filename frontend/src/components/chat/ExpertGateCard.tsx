import { useEffect, useState } from 'react'
import { ArrowRight, Info, Loader2, Sparkles, X } from 'lucide-react'
import type { ConvState } from '../../stores/chat'
import { authedUrl } from '../../lib/system-adapter'
import { monogram } from './monogram'

const GATE_ERROR_TEXT: Record<string, string> = {
  MODULE_DISABLED: '所选专家已被禁用，请改选或跳过',
  EXTERNAL_SKILLS_CONFLICT: '所选专家与当前技能冲突，请改选或跳过',
  EXPERT_UNAVAILABLE: '该专家当前不可用，请改选或跳过',
  EXPERT_NOT_FOUND: '未找到所选专家，请改选或跳过',
  expert_unavailable: '专家推荐暂不可用，请改选或跳过',
}

/** 后端把候选裁到「歧义时前三」，因此列表恒为 1–3 项：整块展示，不滚动、不裁切。 */
function kindLabel(kind: string): string {
  return kind === 'expert_team' ? '专家团' : '专家'
}

/**
 * 候选头像：优先用服务端下发的包内头像，加载失败或缺失时回落为字母块。
 * `<img>` 无法携带 Authorization 头，因此沿用全局 `authedUrl` 拼 `_token`。
 *
 * 边界用 `--c-border-strong` 而非 `--c-divider`：头像原图明暗跨度极大
 * （深底人物插画亮度 ~40，浅底徽章 ~200），暗色卡底只有 #0D1117，
 * divider(#2A2E36) 与深底头像几乎同亮度 → 头像会糊进卡片。strong 档
 * 在亮/暗两侧都比 divider 强一档，能给出稳定轮廓。
 *
 * 不做放大裁切：专家团头像是「徽章居中」构图，裁切会切掉成员；
 * 单人头像虽是半身像，跨包统一规则必须对所有构图安全。
 */
function CandidateAvatar({
  name,
  avatarUrl,
  token,
}: {
  name: string
  avatarUrl?: string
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
        className="mt-px h-9 w-9 shrink-0 rounded-[10px] border border-[var(--c-border-strong)] object-cover"
      />
    )
  }
  return (
    <span className="mt-px grid h-9 w-9 shrink-0 place-items-center rounded-[10px] bg-[var(--c-accent-soft)] text-[length:var(--fs-md)] font-semibold text-[var(--c-accent)]">
      {monogram(name)}
    </span>
  )
}

export interface ExpertGateCardProps {
  gate: NonNullable<ConvState['expertGate']>
  /**
   * 正在落决策的候选 id。只有「选专家」需要它：这条路径要等清技能、选专家
   * 两次网络往返，慢网下卡片若毫无变化，用户会以为点空了并反复点（会重复重发）。
   * 跳过是同步动作（门控当场清除、卡片随即卸载），不需要进行中态。
   */
  decidingId: string | null
  /** 头像鉴权用；`<img>` 只能靠查询参数带 token。 */
  token: string | null
  onSelect: (id: string) => void
  onSkip: () => void
  onDismiss: () => void
}

/**
 * 专家推荐门控卡：输入框内部的托盘式卡片（不是 modal）。
 * 视觉三层：托板（次面）→ 候选白卡（1px 线 + 柔影）→ 底部操作，
 * 与 ClarifyCard 的「卡片里套选项」语言一致，但刻意留出可继续编辑的输入区。
 */
export default function ExpertGateCard({
  gate,
  decidingId,
  token,
  onSelect,
  onSkip,
  onDismiss,
}: ExpertGateCardProps) {
  const [remainingS, setRemainingS] = useState(() =>
    Math.max(0, Math.ceil((gate.countdownEndsAt - Date.now()) / 1000)),
  )

  useEffect(() => {
    const tick = () => setRemainingS(Math.max(0, Math.ceil((gate.countdownEndsAt - Date.now()) / 1000)))
    tick()
    const timer = window.setInterval(tick, 1000)
    return () => window.clearInterval(timer)
  }, [gate.countdownEndsAt])

  if (gate.status === 'dismissed') return null

  const restored = gate.candidates.length === 0
  const countdownOver = remainingS <= 0
  const errorText = gate.errorCode
    ? GATE_ERROR_TEXT[gate.errorCode] ?? '专家选择失败，请改选或跳过'
    : null
  // 命中行：只让被点的那一行转圈，其余行只是禁用——否则用户看不出点中了哪个。
  const busy = decidingId !== null

  return (
    <div className="ml-5 mr-3 mt-3 mb-1 rounded-[var(--radius-md)] border border-[var(--c-divider)] bg-[var(--c-surface-2)] p-3">
      {/* ── 标题行：图标锚点 + 标题/说明 + 倒计时 + 收起 ── */}
      <div className="flex items-start justify-between gap-2">
        <div className="flex min-w-0 items-start gap-2">
          <span className="mt-px grid h-6 w-6 shrink-0 place-items-center rounded-[var(--radius-control)] bg-[var(--c-accent-soft)] text-[var(--c-accent)]">
            {restored ? <Info size={13} /> : <Sparkles size={13} />}
          </span>
          <div className="min-w-0">
            <div className="text-[length:var(--fs-md)] font-semibold leading-tight text-[var(--c-text)]">
              {restored ? '候选已失效' : '为这个任务选个专家？'}
            </div>
            <div className="mt-0.5 text-[length:var(--fs-xs)] leading-snug text-[var(--c-text-tertiary)]">
              {restored
                ? '页面刷新后候选未保留，跳过即可继续'
                : `已匹配 ${gate.candidates.length} 位，可直接选用，也能跳过`}
            </div>
          </div>
        </div>
        <div className="flex shrink-0 items-center gap-1.5">
          {!restored && (
            <span
              className={`tabular-nums text-[length:var(--fs-xs)] ${
                countdownOver ? 'text-[var(--c-text-tertiary)]' : 'text-[var(--c-text-secondary)]'
              }`}
            >
              {countdownOver ? '可稍后决定' : `剩余 ${remainingS}s`}
            </span>
          )}
          <button
            type="button"
            onClick={onDismiss}
            disabled={busy}
            className="btn btn-icon btn-ghost"
            title="暂时收起"
            aria-label="暂时收起"
          >
            <X size={14} />
          </button>
        </div>
      </div>

      {errorText && (
        <p className="mt-2 rounded-[var(--radius-control)] bg-[var(--c-danger-soft)] px-2 py-1.5 text-[length:var(--fs-xs)] leading-snug text-[var(--c-danger)]">
          {errorText}
        </p>
      )}

      {/* ── 候选：白卡浮于托板，整行可点 ── */}
      {!restored && (
        <div className="mt-2.5 space-y-1.5">
          {gate.candidates.map((candidate) => (
            <button
              key={candidate.id}
              type="button"
              onClick={() => onSelect(candidate.id)}
              disabled={busy}
              aria-busy={decidingId === candidate.id || undefined}
              className={`group flex w-full items-start gap-2.5 rounded-[var(--radius-md)] border bg-[var(--c-surface)] px-2.5 py-2 text-left shadow-[var(--c-shadow-float)] transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--c-ring)] ${
                decidingId === candidate.id ? 'border-[var(--c-accent)]' : 'border-[var(--c-border)]'
              } ${busy ? '' : 'hover:border-[var(--c-accent)] hover:bg-[var(--c-hover-bg)]'}`}
            >
              <CandidateAvatar
                name={candidate.name}
                avatarUrl={candidate.avatar_url}
                token={token}
              />
              <span className="min-w-0 flex-1">
                <span className="flex min-w-0 items-center gap-1.5">
                  <span className="truncate text-[length:var(--fs-sm)] font-medium text-[var(--c-text)]">
                    {candidate.name}
                  </span>
                  <span className="shrink-0 rounded-[var(--radius-control)] bg-[var(--c-surface-3)] px-1.5 py-px text-[length:var(--fs-xs)] text-[var(--c-text-secondary)]">
                    {kindLabel(candidate.kind)}
                  </span>
                </span>
                {candidate.description && (
                  <span className="mt-0.5 line-clamp-2 block text-[length:var(--fs-xs)] leading-snug text-[var(--c-text-secondary)]">
                    {candidate.description}
                  </span>
                )}
                {candidate.scenarios.length > 0 && (
                  <span className="mt-1 flex flex-wrap gap-1">
                    {candidate.scenarios.slice(0, 3).map((scenario) => (
                      <span
                        key={scenario}
                        className="rounded-[var(--radius-control)] bg-[var(--c-surface-2)] px-1.5 py-px text-[length:var(--fs-xs)] text-[var(--c-text-tertiary)]"
                      >
                        {scenario}
                      </span>
                    ))}
                  </span>
                )}
              </span>
              {decidingId === candidate.id ? (
                <Loader2 size={13} className="mt-1.5 shrink-0 animate-spin text-[var(--c-accent)]" />
              ) : (
                <ArrowRight
                  size={13}
                  className="mt-1.5 shrink-0 text-[var(--c-text-tertiary)] transition-transform group-hover:translate-x-0.5 group-hover:text-[var(--c-accent)]"
                />
              )}
            </button>
          ))}
        </div>
      )}

      {/* ── 底部：只剩「跳过」。主操作是上面的候选行，跳过是逃生口，靠右不争视线。
          不加分割线：单操作时一条横线只会把卡片切成两半，且留白足够区分。 ── */}
      <div className="mt-4 flex items-center justify-end">
        <button
          type="button"
          onClick={onSkip}
          disabled={busy}
          className="btn btn-md btn-secondary"
        >
          跳过
        </button>
      </div>
    </div>
  )
}
