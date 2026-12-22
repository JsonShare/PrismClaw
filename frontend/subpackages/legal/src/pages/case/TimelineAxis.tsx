import { Trash2 } from 'lucide-react'
import type { TimelineEntry } from '../../types/case'
import { chipWarn, formatDateDisplay, rowShell } from './ui'

/**
 * 行内垂直留白放在各列上（不放 li）：竖轴列才能撑满整行，行与行之间不留断口。
 * 行高 = py-2(8+8) + leading-[21px] = 37px；节点 `mt-[14px]`（8 + 21/2 − 9/2）落在正文首行中线上（18.5px），
 * 竖轴首行 `top-[18px]`、末行 `h-[18px]` 都收在节点圆内（节点覆盖 14–23px），首尾不悬出。
 */
const ROW_PAD = 'py-2'

/**
 * 时间轴（工作时间线 / 概述办案时间轴共用）：「日期列 — 3px 竖轴 + 节点 — 事件」。
 *
 * 视觉约定（继承减线规则）：
 *   · 竖轴是唯一的结构线：3px、`--legal-line-2`；首尾节点外不延伸（首行轴从节点起、末行止于节点）；
 *   · 节点 9px 实心圆：常规 `--legal-accent-2`，冲突日期 `--legal-warn-text`（轴压在其下，不再描边）；
 *   · 行仍保留 hover 浅底，删除按钮 hover/focus 才显现（与待办行一致）。
 */
export function TimelineAxis({
  items,
  onRemove,
}: {
  items: TimelineEntry[]
  /** 传入即允许删除（工作时间线区），概述最近 5 条不传 */
  onRemove?: (item: TimelineEntry, index: number) => void
}) {
  return (
    <ol className="flex flex-col">
      {items.map((item, index) => {
        const first = index === 0
        const last = index === items.length - 1
        const conflict = item.tone === 'conflict'
        return (
          <li
            key={`${item.date}-${index}`}
            className={`${rowShell} group flex items-stretch gap-3 text-[length:var(--fs-sm)]`}
          >
            <time
              className={`mono w-[84px] shrink-0 ${ROW_PAD} text-[length:var(--fs-xs)] leading-[21px] text-[var(--legal-text-2)]`}
            >
              {formatDateDisplay(item.date) || '—'}
            </time>
            <span className="relative flex w-[10px] shrink-0 justify-center" aria-hidden="true">
              {items.length > 1 && (
                <span
                  className={`absolute left-1/2 w-[3px] -translate-x-1/2 bg-[var(--legal-line-2)] ${
                    first ? 'top-[18px]' : 'top-0'
                  } ${last ? 'h-[18px]' : 'bottom-0'}`}
                />
              )}
              <span
                className={`relative z-10 mt-[14px] h-[9px] w-[9px] rounded-full ${
                  conflict ? 'bg-[var(--legal-warn-text)]' : 'bg-[var(--legal-accent-2)]'
                }`}
              />
            </span>
            <div className={`min-w-0 grow ${ROW_PAD} leading-[21px]`}>
              <span className={conflict ? 'text-[var(--legal-warn-text)]' : 'text-[var(--legal-text)]'}>
                {item.event}
              </span>
              {item.ref && (
                <span className="ml-1.5 text-[length:var(--fs-xs)] text-[var(--legal-text-3)]">· {item.ref}</span>
              )}
            </div>
            {conflict && <span className={`${chipWarn} my-2 shrink-0 self-start`}>冲突日期</span>}
            {onRemove && (
              <button
                type="button"
                aria-label={`删除事件 ${item.event}`}
                onClick={() => onRemove(item, index)}
                className="my-1 shrink-0 self-start rounded p-1 text-[var(--legal-text-3)] opacity-0 transition-opacity hover:bg-[var(--legal-btn-hover)] hover:text-[var(--legal-danger)] focus-visible:opacity-100 group-hover:opacity-100"
              >
                <Trash2 size={14} aria-hidden="true" />
              </button>
            )}
          </li>
        )
      })}
    </ol>
  )
}
