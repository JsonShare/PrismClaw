import { useEffect, useState } from 'react'
import { X, Lightbulb, MessageSquareQuote, Users, Loader2 } from 'lucide-react'
import { authedUrl } from '../../lib/system-adapter'
import { monogram } from '../chat/monogram'

export interface ExpertDetailPrompt {
  en?: string
  zh?: string
}

export interface ExpertDetailMember {
  id: string
  displayName: string | ExpertDetailPrompt
  profession: string | ExpertDetailPrompt
  role: 'lead' | 'member'
  avatarUrl: string
}

/** 详情弹窗所需的最小数据面；列表页与输入框都能提供。 */
export interface ExpertDetailData {
  id: string
  expertType: 'agent' | 'team'
  displayName: string | ExpertDetailPrompt
  profession: string | ExpertDetailPrompt
  description: string | ExpertDetailPrompt
  tags: string[]
  avatarUrl: string | null
  members: ExpertDetailMember[]
  quickPrompts: Array<string | ExpertDetailPrompt>
}

interface Props {
  open: boolean
  expert: ExpertDetailData | null
  token: string | null
  /** 点击「召唤」：由调用方决定选中与是否跳转会话页 */
  onSummon: (expertId: string) => void | Promise<void>
  /** 点击某条推荐提问右侧的图标：召唤该专家并把这句话填入咨询框 */
  onPickPrompt: (text: string) => void
  onClose: () => void
}

function loc(value: string | ExpertDetailPrompt | undefined | null): string {
  if (!value) return ''
  if (typeof value === 'string') return value
  return value.zh || value.en || ''
}

/** 头像：加载失败或无 URL 时回落首字母，避免破图。 */
function Avatar({
  name,
  src,
  size,
  rounded,
}: {
  name: string
  src?: string | null
  size: number
  rounded: number
}) {
  const [failed, setFailed] = useState(false)
  useEffect(() => setFailed(false), [src])
  if (src && !failed) {
    return (
      <img
        src={src}
        alt=""
        aria-hidden
        onError={() => setFailed(true)}
        className="shrink-0 object-cover"
        style={{ width: size, height: size, borderRadius: rounded }}
      />
    )
  }
  return (
    <span
      aria-hidden
      className="grid shrink-0 place-items-center bg-[var(--c-accent)] font-semibold text-[var(--c-btn-primary-fg)]"
      style={{ width: size, height: size, borderRadius: rounded, fontSize: Math.round(size * 0.36) }}
    >
      {monogram(name)}
    </span>
  )
}

export default function ExpertDetailModal({
  open,
  expert,
  token,
  onSummon,
  onPickPrompt,
  onClose,
}: Props) {
  const [summoning, setSummoning] = useState(false)

  useEffect(() => {
    if (!open) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault()
        onClose()
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [open, onClose])

  useEffect(() => {
    setSummoning(false)
  }, [expert?.id, open])

  if (!open || !expert) return null

  const isTeam = expert.expertType === 'team'
  const name = loc(expert.displayName) || expert.id
  const profession = loc(expert.profession)
  const description = loc(expert.description)
  const avatarSrc = expert.avatarUrl ? authedUrl(expert.avatarUrl, token) : null
  const lead = expert.members.find((m) => m.role === 'lead') ?? null
  const members = expert.members
  const prompts = expert.quickPrompts.filter((p) => loc(p))

  const handleSummon = async () => {
    if (summoning) return
    setSummoning(true)
    // 是否关闭弹窗、是否跳转会话页由 onSummon 的调用方决定：
    // 「召唤」语义是快捷选择专家，成功后要跳到会话页，不能再由弹窗自己 close。
    try {
      await onSummon(expert.id)
    } finally {
      setSummoning(false)
    }
  }

  return (
    <div
      className="overlay-scrim fixed inset-0 z-50 flex items-center justify-center px-4 py-8 animate-in fade-in duration-200"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) onClose()
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label={`${name} 详情`}
        className="overlay-panel flex max-h-full w-full max-w-[720px] flex-col overflow-hidden rounded-[var(--radius-card)] animate-in zoom-in-95 duration-200
          bg-[var(--c-surface)] [backdrop-filter:none] [-webkit-backdrop-filter:none]"
      >
        <div className="min-h-0 flex-1 overflow-y-auto px-7 pb-7 pt-6">
          {/* 头部：头像 + 名称（专家团用「名称」单行，专家用「名称 | 姓名」）+ 召唤 + 关闭 */}
          <div className="flex items-start gap-4">
            <Avatar name={name} src={avatarSrc} size={72} rounded={14} />

            <div className="min-w-0 flex-1">
              <div className="flex items-start justify-between gap-3">
                <h2 className="min-w-0 text-[22px] font-bold leading-[30px] text-[var(--c-text)]">
                  <span className="truncate">{name}</span>
                  {!isTeam && profession ? (
                    <span className="font-normal text-[var(--c-text-secondary)]"> | {profession}</span>
                  ) : null}
                </h2>
                <button
                  type="button"
                  onClick={onClose}
                  aria-label="关闭"
                  className="btn btn-icon btn-ghost -mr-1 shrink-0"
                >
                  <X size={16} />
                </button>
              </div>

              {/* 召唤与技能弹窗的「去使用」保持同一套系统主按钮：
                  颜色全部来自 --c-btn-primary-*，亮/暗主题各自一套，不再用
                  反色（暗色下反色会变成白底胶囊，与全站主按钮不一致）。 */}
              <button
                type="button"
                onClick={() => void handleSummon()}
                disabled={summoning}
                className="btn btn-md btn-primary mt-3 rounded-full px-5"
              >
                {summoning && <Loader2 size={14} className="animate-spin" />}
                召唤
              </button>
            </div>
          </div>

          {description ? (
            <p className="mt-5 text-[length:var(--fs-md)] leading-[1.7] text-[var(--c-text)]">
              {description}
            </p>
          ) : null}

          {expert.tags.length > 0 ? (
            <div className="mt-4 flex flex-wrap items-center gap-2">
              {expert.tags.map((tag) => (
                <span
                  key={tag}
                  className="inline-flex h-[26px] items-center rounded-[5px] bg-[var(--c-surface-2)]
                   px-2.5 text-[length:var(--fs-sm)] text-[var(--c-text-secondary)]"
                >
                  {tag}
                </span>
              ))}
            </div>
          ) : null}

          <div className="my-6 h-px bg-[var(--c-border)]" />

          {/* 帮你做：专家→「专家帮你做」，专家团→「团队帮你做」 */}
          <div className="flex items-center gap-1.5">
            <Lightbulb size={16} className="shrink-0 text-[var(--c-text)]" aria-hidden />
            <h3 className="text-[length:var(--fs-lg)] font-semibold text-[var(--c-text)]">
              {isTeam ? '团队帮你做' : '专家帮你做'}
            </h3>
          </div>

          {/* 整条只是一个静态展示行：只有右侧图标是可点击的「召唤并填入」入口。
              文字区域刻意不做 hover / cursor-pointer，避免让人误以为整行可点。 */}
          <ul className="mt-4 flex flex-col gap-3">
            {prompts.map((prompt) => {
              const text = loc(prompt)
              return (
                <li
                  key={text}
                  className="flex w-full items-center gap-4 rounded-[14px] bg-[var(--c-surface-2)] px-5 py-4"
                >
                  <span className="min-w-0 flex-1 text-[length:var(--fs-md)] leading-[1.65] text-[var(--c-text)]">
                    “{text}”
                  </span>
                  <button
                    type="button"
                    onClick={() => onPickPrompt(text)}
                    aria-label={`召唤并填入：${text}`}
                    title="召唤并填入咨询框"
                    className="btn btn-icon h-9 w-9 shrink-0 rounded-full bg-transparent
                      text-[var(--c-text-secondary)] transition-colors
                      hover:bg-[var(--c-surface-3)] hover:text-[var(--c-text)]"
                  >
                    <MessageSquareQuote size={19} strokeWidth={1.8} aria-hidden />
                  </button>
                </li>
              )
            })}
          </ul>

          {/* 团队成员：仅专家团有；点成员不跳转，只作为组成说明 */}
          {isTeam && members.length > 0 ? (
            <>
              <div className="mt-8 flex items-center gap-1.5">
                <Users size={16} className="shrink-0 text-[var(--c-text)]" aria-hidden />
                <h3 className="text-[length:var(--fs-lg)] font-semibold text-[var(--c-text)]">
                  团队成员
                </h3>
              </div>

              <div className="mt-4 grid grid-cols-1 gap-x-6 gap-y-4 sm:grid-cols-2 lg:grid-cols-3">
                {members.map((member) => {
                  const memberName = loc(member.displayName) || member.id
                  return (
                    <div key={member.id} className="flex min-w-0 items-center gap-3">
                      <Avatar
                        name={memberName}
                        src={authedUrl(member.avatarUrl, token)}
                        size={38}
                        rounded={10}
                      />
                      <div className="min-w-0">
                        <div className="flex min-w-0 items-center gap-1.5">
                          <span className="truncate text-[length:var(--fs-md)] font-semibold text-[var(--c-text)]">
                            {memberName}
                          </span>
                          {member.id === lead?.id ? (
                            <span className="shrink-0 rounded-[4px] bg-[var(--c-surface-3)] px-1.5 py-[1px] text-[length:var(--fs-xs)] text-[var(--c-text-secondary)]">
                              主理人
                            </span>
                          ) : null}
                        </div>
                        <div className="truncate text-[length:var(--fs-sm)] text-[var(--c-text-tertiary)]">
                          {loc(member.profession)}
                        </div>
                      </div>
                    </div>
                  )
                })}
              </div>
            </>
          ) : null}
        </div>
      </div>
    </div>
  )
}
