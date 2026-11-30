import { useEffect, useMemo, useRef, useState } from 'react'

/**
 * 轮次快速定位（咨询页右侧轮次导航）。
 *
 * 收起态：一列短横线，每个用户提问一条；当前阅读轮次加粗加长。
 * 展开态（悬停）：浮出轮次列表，点击任意一条跳到该轮提问。
 * 显隐条件由调用方决定（轮次数 > 2 且内容列右侧留出了足够空隙）。
 *
 * 定位：容器距中间栏右缘 `TURN_NAV_RIGHT_PX`，按钮宽 `TURN_NAV_BUTTON_PX`。
 * 右偏移不能贴边 —— 滚动条就贴在同一个右缘（Chrome 4px、Firefox thin 约 8px），
 * 刻度贴边会与滚动条挤成一团。留出的距离同时给滚动条与视觉呼吸感。
 * 调用方据此要求内容列右侧至少留 `TURN_NAV_MIN_GAP_PX` 空隙；
 * 不能用 chatWidth 反算 —— 内容列有 px 内边距、窄栏时 maxWidth 不生效，
 * 反算会把刻度算到正文上。
 */
export interface TurnNavItem {
  /** 消息 id，作为列表 key */
  key: string
  /** 消息在虚拟列表中的下标，用于跳转 */
  index: number
  /** 提问摘要（纯文本，单行截断） */
  label: string
}

/** 导航容器距中间栏右缘的距离：让开滚动条（4px）后再留 8px 呼吸感 */
export const TURN_NAV_RIGHT_PX = 12
/** 收起态刻度按钮宽度 */
export const TURN_NAV_BUTTON_PX = 24
/** 刻度与正文之间额外保留的安全边 */
export const TURN_NAV_SAFETY_PX = 4
/** 内容列右缘到中间栏右缘的最小空隙，低于此值不显示导航（否则会压正文） */
export const TURN_NAV_MIN_GAP_PX = TURN_NAV_RIGHT_PX + TURN_NAV_BUTTON_PX + TURN_NAV_SAFETY_PX

interface TurnNavigatorProps {
  turns: TurnNavItem[]
  /** 当前阅读到的轮次下标；无匹配时为 null */
  activeIndex: number | null
  onJump: (index: number) => void
}

/** 收起态刻度：2px 圆角短横线，当前轮次加长加实 */
function Dash({ active, className = '' }: { active: boolean; className?: string }) {
  return (
    <span
      aria-hidden
      className={`block h-[2px] rounded-full transition-all duration-200 ${
        active
          ? 'w-4 bg-[var(--c-text)]'
          : 'w-3 bg-[var(--c-text-tertiary)] opacity-40'
      } ${className}`}
    />
  )
}

export default function TurnNavigator({ turns, activeIndex, onJump }: TurnNavigatorProps) {
  const [expanded, setExpanded] = useState(false)
  // 关闭用短延时：刻度与卡片之间有一段空隙，直接 mouseleave 收起会让鼠标
  // 横移途中卡片就消失、永远点不到。
  const closeTimerRef = useRef<number | null>(null)
  useEffect(
    () => () => {
      if (closeTimerRef.current) window.clearTimeout(closeTimerRef.current)
    },
    [],
  )
  const openCard = () => {
    if (closeTimerRef.current) {
      window.clearTimeout(closeTimerRef.current)
      closeTimerRef.current = null
    }
    setExpanded(true)
  }
  const scheduleClose = () => {
    if (closeTimerRef.current) window.clearTimeout(closeTimerRef.current)
    closeTimerRef.current = window.setTimeout(() => {
      closeTimerRef.current = null
      setExpanded(false)
    }, 220)
  }

  // 当前轮次从 1 开始的序号；无匹配时不显示
  const activeOrdinal = useMemo(
    () => (activeIndex === null ? null : turns.findIndex((t) => t.index === activeIndex) + 1),
    [turns, activeIndex],
  )

  return (
    <div
      // 距右缘 16px：让开滚动条（4–8px）再留呼吸感，不贴边。
      className="absolute top-1/2 z-20 -translate-y-1/2"
      style={{ right: TURN_NAV_RIGHT_PX }}
      onMouseEnter={openCard}
      onMouseLeave={scheduleClose}
    >
      {/* 收起态：轮次刻度。按钮固定宽 TURN_NAV_BUTTON_PX，
          调用方据此要求内容列右侧空隙 ≥ TURN_NAV_MIN_GAP_PX 才不会压到正文。 */}
      <div
        className="no-scrollbar flex max-h-[70vh] flex-col items-end gap-[7px] overflow-y-auto py-2"
      >
        {turns.map((turn) => {
          const active = turn.index === activeIndex
          return (
            <button
              key={turn.key}
              type="button"
              onClick={() => onJump(turn.index)}
              title={turn.label}
              aria-label={turn.label}
              aria-current={active ? 'true' : undefined}
              className="group/turn flex h-3 w-6 shrink-0 cursor-pointer items-center justify-end"
            >
              <Dash
                active={active}
                className={active ? '' : 'group-hover/turn:opacity-80'}
              />
            </button>
          )
        })}
      </div>

      {/* 展开态：轮次列表。与刻度之间留 24px（right-6）避免鼠标横移时
          误触收起；卡片自带毛玻璃与柔影（overlay-panel）。
          高度：整体上限取「视口高 - 上下安全边」与 600px 的较小值，卡头固定、
          列表区 flex-1 内部滚动 —— 轮次再多也不会把面板撑出屏幕。 */}
      {expanded && (
        <div className="overlay-panel absolute right-6 top-1/2 flex max-h-[min(calc(100dvh-96px),600px)] w-[min(460px,42vw)] -translate-y-1/2 flex-col overflow-hidden rounded-[var(--radius-card)]">
          {/* 卡头：标题 + 当前轮次序号，给浮层一个明确的上下文锚点 */}
          <div className="flex shrink-0 items-baseline justify-between gap-3 border-b border-[var(--c-border)] px-4 pb-2.5 pt-3">
            <span className="text-[length:var(--fs-sm)] font-semibold tracking-wide text-[var(--c-text)]">
              对话轮次
            </span>
            <span className="shrink-0 text-[length:var(--fs-xs)] tabular-nums text-[var(--c-text-tertiary)]">
              {activeOrdinal === null ? `${turns.length} 轮` : `${activeOrdinal} / ${turns.length}`}
            </span>
          </div>

          {/* 列表区：超过最大高度时内部滚动。不用 no-scrollbar ——
              面板限高后若隐藏滚动条，用户无法感知还有更多轮次。 */}
          <div className="min-h-0 flex-1 overflow-y-auto p-1.5">
            {turns.map((turn, i) => {
              const active = turn.index === activeIndex
              return (
                <button
                  key={turn.key}
                  type="button"
                  onClick={() => {
                    setExpanded(false)
                    onJump(turn.index)
                  }}
                  title={turn.label}
                  aria-current={active ? 'true' : undefined}
                  className={`group/item flex w-full cursor-pointer items-center gap-3 rounded-[8px] px-2.5 py-2 text-left transition-colors ${
                    active ? 'bg-[var(--c-accent-soft)]' : 'hover:bg-[var(--c-hover-bg)]'
                  }`}
                >
                  {/* 序号列：等宽数字，当前轮次用品牌色，便于快速数数 */}
                  <span
                    className={`w-5 shrink-0 text-right text-[length:var(--fs-xs)] tabular-nums ${
                      active ? 'font-semibold text-[var(--c-accent)]' : 'text-[var(--c-text-tertiary)]/70'
                    }`}
                  >
                    {i + 1}
                  </span>
                  <span
                    className={`min-w-0 flex-1 truncate text-[length:var(--fs-md)] leading-snug ${
                      active
                        ? 'font-medium text-[var(--c-text)]'
                        : 'text-[var(--c-text-secondary)] group-hover/item:text-[var(--c-text)]'
                    }`}
                  >
                    {turn.label}
                  </span>
                  {active && (
                    <span className="shrink-0 text-[length:var(--fs-xs)] font-medium text-[var(--c-accent)]">
                      当前
                    </span>
                  )}
                </button>
              )
            })}
          </div>
        </div>
      )}
    </div>
  )
}
