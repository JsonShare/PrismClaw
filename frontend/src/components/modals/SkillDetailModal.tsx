import { X } from 'lucide-react'
import type { Skill } from '../../types/skill'
import { PrimaryButton } from '../ui/PrimaryButton'

interface Props {
  open: boolean
  skill: Skill | null
  onClose: () => void
  /** 「去使用」：跳回会话页并勾选该技能；未提供时退化为只关闭弹窗 */
  onUse?: (skillId: string) => void
}

/**
 * 技能详情弹窗：仅展示对外元数据（名称 / slug / 版本 / 描述 / 标签）。
 * SKILL.md 正文属于系统资产，不在前端呈现，也不下发到前端。
 */
export default function SkillDetailModal({ open, skill, onClose, onUse }: Props) {
  if (!open || !skill) return null

  const displayName = skill.title || skill.id || 'Skill'
  const slug = skill.id || displayName

  // 版本号：从标签中识别形如 x.y.z 的项，归到 slug 行；其余作为业务标签展示
  const versionPattern = /^\d+(?:\.\d+)+$/
  const version = skill.tags?.find((tag) => versionPattern.test(tag.trim()))
  const businessTags = (skill.tags ?? []).filter((tag) => tag !== version)

  return (
    <div className="overlay-scrim fixed inset-0 z-50 flex items-center justify-center p-4 animate-in fade-in duration-200">
      <div
        role="dialog"
        aria-modal="true"
        aria-label={`${displayName} 详情`}
        className="overlay-panel w-full max-w-xl rounded-[var(--radius-card)] flex flex-col animate-in zoom-in-95 duration-200 overflow-hidden
          bg-[var(--c-surface)] [backdrop-filter:none] [-webkit-backdrop-filter:none]"
        onClick={(e) => e.stopPropagation()}
      >
        {/* header：头像 + 名称 + slug(含版本) + 关闭 */}
        <div className="px-6 pt-[22px] flex items-start justify-between gap-3 shrink-0">
          <div className="flex items-center gap-3 min-w-0">
            <div className="w-[42px] h-[42px] rounded-[10px] bg-[var(--c-accent-soft)] grid place-items-center shrink-0">
              <span className="text-[length:var(--fs-lg)] font-semibold text-[var(--c-accent)]">{displayName.slice(0, 1)}</span>
            </div>
            <div className="min-w-0">
              <h2 className="text-[length:var(--fs-xl)] font-semibold text-[var(--c-text)] leading-tight truncate">{displayName}</h2>
              <div className="mt-1 font-mono text-[length:var(--fs-sm)] text-[var(--c-text-tertiary)] truncate">
                @{slug}{version ? <span className="ml-0.5"> · v{version}</span> : null}
              </div>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="btn btn-icon btn-ghost shrink-0"
            aria-label="关闭"
          >
            <X size={14} />
          </button>
        </div>

        {/* body：描述 + 业务标签（正文不呈现） */}
        <div className="px-6 pt-[18px] pb-[22px] flex-1 overflow-y-auto">
          {skill.desc ? (
            <p className="m-0 text-[length:var(--fs-md)] text-[var(--c-text)] leading-[1.65]">{skill.desc}</p>
          ) : null}
          {businessTags.length > 0 ? (
            <div className="mt-5 flex flex-wrap gap-2">
              {businessTags.map((tag) => (
                <span
                  key={tag}
                  className="px-2.5 py-[7px] rounded-[var(--radius-control)] bg-[var(--c-surface-2)] border border-[var(--c-border)] text-[length:var(--fs-sm)] leading-none text-[var(--c-text-secondary)]"
                >
                  {tag}
                </span>
              ))}
            </div>
          ) : null}
        </div>

        {/* footer：仅「去使用」，跳新任务页并勾选技能 */}
        <div className="px-6 py-4 flex items-center justify-end gap-2 shrink-0">
          <PrimaryButton
            type="button"
            onClick={() => {
              if (onUse) onUse(skill.id)
              else onClose()
            }}
          >
            去使用
          </PrimaryButton>
        </div>
      </div>
    </div>
  )
}
