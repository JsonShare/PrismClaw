import { useEffect, useRef, useState } from 'react'

/**
 * 轮次快速定位（咨询页右侧轮次导航）。
 *
 * 收起态：一列短横线，每个用户提问一条；当前阅读轮次变黑加粗。
 * 展开态（悬停）：浮出轮次列表，每行是「右对齐提问摘要 + 右侧刻度」，
 * 点击任意一行跳到该轮提问。
 *
 * 定位：容器距中间栏右缘 `TURN_NAV_RIGHT_PX`，收起态按钮宽 `TURN_NAV_BUTTON_PX`。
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

/**
 * 导航容器距中间栏右缘的距离。
 * 滚动条只占 4px，这里取 28px 是为了让刻度明显离开右边缘 —— 贴边时视觉上
 * 像滚动条的附庸，与正文之间也过于局促。
 * 注意：该值直接决定 `TURN_NAV_MIN_GAP_PX`，调大会抬高显隐阈值，
 * 中间栏偏窄时导航会整体不显示（宁可不显示也不压正文）。
 */
export const TURN_NAV_RIGHT_PX = 28
/** 收起态刻度按钮宽度（点击热区；视觉刻度仅 8px，右对齐落在容器右缘） */
export const TURN_NAV_BUTTON_PX = 24
/** 刻度与正文之间额外保留的安全边 */
export const TURN_NAV_SAFETY_PX = 4
/** 内容列右缘到中间栏右缘的最小空隙，低于此值不显示导航（否则会压正文） */
export const TURN_NAV_MIN_GAP_PX = TURN_NAV_RIGHT_PX + TURN_NAV_BUTTON_PX + TURN_NAV_SAFETY_PX

/**
 * 展开面板比收起态刻度列再向右探出 16px。
 * 参考交互实测（GIF 视口 504 宽）：收起态刻度右缘 x=476，面板边框右缘 x=492。
 * 面板内的行尾刻度右缘仍落在 x=476 + 8 = 484 —— 即行内刻度跟着面板右移了 8px，
 * 剩余 8px 是被内边距吃掉的。两个值都由浏览器实测校验过（见 e2e geometry 用例）。
 * 不写「距视口 N px」这种绝对值 —— 聊天区不一定贴窗口右缘，
 * 只有相对刻度列的关系才可移植。
 */
const TURN_NAV_PANEL_OUTSET_PX = 16

/**
 * 收起态行距 = 刻度按钮高度。参考交互中相邻刻度中心正好相隔 14px，
 * 因此按钮自身撑满行距、不再另加 gap。
 */
const TURN_NAV_RAIL_ROW_PX = 14
/** 展开态行高：参考交互 11 行严格 28px 步进 */
const TURN_NAV_ITEM_ROW_PX = 28
/** 展开面板最小可见宽度兜底（内容极短时不至于压成窄条） */
const TURN_NAV_PANEL_MIN_PX = 200
/**
 * 展开面板宽度封顶 = 参考交互实测宽度。
 * 参考图里第 1/2/4/5/6/10 行都以「…」结尾 —— 说明它对长提问是在
 * 这个宽度处截断的，不是无限自适应。封顶取实测 321px 才能复现同样的截断点；
 * 短标题仍由 `w-max` 收缩（不留空白），两者不冲突。
 */
const TURN_NAV_PANEL_MAX_PX = 321

interface TurnNavigatorProps {
  turns: TurnNavItem[]
  /** 当前阅读到的轮次下标；无匹配时为 null */
  activeIndex: number | null
  onJump: (index: number) => void
}

/**
 * 刻度：圆角短横线。
 * 尺寸来自参考交互逐帧实测：收起态 8×2px、当前轮 9×3px；
 * 展开态行内默认 8×2px、当前轮 15×3px（右缘对齐，向左生长）。
 * 参考交互展开态没有行 hover 底色/字色变化 —— 三帧里鼠标经过的行
 * 背景恒为 252，可点的反馈只靠指针形状。此处不额外造效果。
 *
 * 尺寸一律写 px：本项目 `html { font-size: var(--fs-md) }`（14px），
 * Tailwind 的 `w-2`（0.5rem）实际只有 7px，用它复现不了 8px 刻度。
 */
function Dash({ active, scope }: { active: boolean; scope: 'rail' | 'row' }) {
  const activeWidth = scope === 'rail' ? 'w-[9px]' : 'w-[15px]'
  return (
    <span
      aria-hidden
      className={`block shrink-0 rounded-full transition-all duration-200 ${
        active
          ? `h-[3px] bg-[var(--c-text)] ${activeWidth}`
          : 'h-[2px] w-[8px] bg-[var(--c-text-tertiary)] opacity-40'
      }`}
    />
  )
}

export default function TurnNavigator({ turns, activeIndex, onJump }: TurnNavigatorProps) {
  const [expanded, setExpanded] = useState(false)
  // 关闭用短延时：鼠标从刻度列移向面板边缘时，直接 mouseleave 收起会让面板
  // 提前消失。延时给横移留出容错，进入面板即取消关闭。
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

  return (
    <div
      className="absolute top-1/2 z-20 -translate-y-1/2"
      style={{ right: TURN_NAV_RIGHT_PX }}
      onMouseEnter={openCard}
      onMouseLeave={scheduleClose}
    >
      {/* 收起态：轮次刻度。展开时保留占位（invisible），确保容器高度不变，
          面板的垂直居中不会跳动；刻度已移入面板行内，此处不再绘制。 */}
      <div
        className={`no-scrollbar flex max-h-[70vh] flex-col items-end overflow-y-auto ${
          expanded ? 'invisible' : ''
        }`}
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
              className="flex shrink-0 cursor-pointer items-center justify-end"
              style={{ height: TURN_NAV_RAIL_ROW_PX, width: TURN_NAV_BUTTON_PX }}
            >
              <Dash active={active} scope="rail" />
            </button>
          )
        })}
      </div>

      {/* 展开态：面板右缘比刻度列再向右探出（见 TURN_NAV_PANEL_OUTSET_PX）。
          宽度：`w-max` 按最长一条提问自适应，短标题不再撑出大片空白；
          `maxWidth` 封顶防止长标题把面板拉成一整行，超出部分由行内 truncate 省略；
          `minWidth` 兜底，避免极短标题（如「你好」）把面板压成窄条。
          不能用 `w-fit`：面板是绝对定位元素，其包含块只有刻度列那么宽（约 24px），
          fit-content 会被这个可用宽度夹住；`max-content` 不受可用宽度约束。
          高度：上限取「视口高 - 上下安全边」与 560px 的较小值，列表内部滚动 ——
          轮次再多也不会把面板撑出屏幕。
          不预留滚动条槽（scrollbar-gutter）：参考交互中行尾刻度距卡内右缘 7px，
          预留槽会把它推到 15px 以外、整块显得松散；滚动条宽 6px，正好落在
          padding 的 7px 空白里，不与刻度重叠。
          内边距/间距一律写 px：本项目根字号 14px，Tailwind 的 `p-1.5` / `gap-3` /
          `pl-4` 实际只有 5.25 / 10.5 / 14px，按类名复现不了参考图的 7 / 14 / 16px。 */}
      {expanded && (
        <div
          className="overlay-panel absolute top-1/2 flex max-h-[min(calc(100dvh-96px),560px)] w-max -translate-y-1/2 flex-col overflow-hidden rounded-[var(--radius-card)]"
          style={{
            right: -TURN_NAV_PANEL_OUTSET_PX,
            minWidth: TURN_NAV_PANEL_MIN_PX,
            maxWidth: `min(${TURN_NAV_PANEL_MAX_PX}px, 46vw)`,
          }}
        >
          <div className="min-h-0 flex-1 overflow-y-auto p-[7px]" style={{ scrollbarWidth: 'thin' }}>
            {turns.map((turn) => {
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
                  className="flex w-full cursor-pointer items-center gap-[14px] pl-[16px] text-right"
                  style={{ height: TURN_NAV_ITEM_ROW_PX }}
                >
                  {/* 提问摘要：单行截断，右对齐 —— 与右侧刻度贴合成一条视觉基线。
                      字号用 --fs-xs（12px）：参考交互里文字带高 11–12px，
                      按 14px 排会明显偏大、行内塞不下 11 行。
                      非当前轮用 tertiary 灰：参考交互里正文最深处仅到 #838 左右，
                      换成 secondary 会整体变重、抢走当前轮的强调。 */}
                  <span
                    className={`min-w-0 flex-1 truncate text-[length:var(--fs-xs)] leading-[1.4] ${
                      active
                        ? 'font-semibold text-[var(--c-text)]'
                        : 'text-[var(--c-text-tertiary)]'
                    }`}
                  >
                    {turn.label}
                  </span>
                  <Dash active={active} scope="row" />
                </button>
              )
            })}
          </div>
        </div>
      )}
    </div>
  )
}
