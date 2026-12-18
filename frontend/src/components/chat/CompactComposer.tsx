/**
 * 精简咨询框：与 ChatInputBox 同款输入体验，只保留定时任务执行内容所需能力。
 *
 * 保留：RichInput（自适应高度 + 400px 上限滚动）、内联专家/技能卡片、
 *       ➕ 选专家/技能、语音输入、工作区切换。
 * 去掉：呼吸灯（不用 .input-surface）、提示词润色、发送按钮。
 *
 * 受控值由宿主持有（instruction / expertId / workspaceId），本组件只负责
 * 输入交互与目录/面板/语音状态；提交契约始终留在宿主。
 */
import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties, type RefObject } from 'react'
import { Mic, Pause, Plus, LoaderCircle, X } from 'lucide-react'
import RichInput from './RichInput'
import type { RichInputHandle } from './RichInput'
import PlusMenu from './PlusMenu'
import type { PlusMenuAction } from './PlusMenu'
import SkillSelector from './SkillSelector'
import PluginSelector, { expertLocalizedText } from './PluginSelector'
import { useExpertCatalog, useSkillCatalog } from '../../hooks/chat/useCatalogs'
import { useStreamingVoiceInput } from '../../hooks/chat/useStreamingVoiceInput'
import { collectChips, encodeChip, splitMarkers } from '../../lib/chat/inputMarkers'
import type { ChipRef } from '../../lib/chat/inputMarkers'
import { useItemTooltip } from './useItemTooltip'
import ServerWorkspaceManager from '../file/ServerWorkspaceManager'
import type { Workspace } from '../../types/chat'

/** ➕ 菜单只保留专家/技能：模块级常量，避免每次渲染新数组让 PlusMenu 的 useMemo 失效。 */
const PLUS_ACTIONS: PlusMenuAction[] = ['expert', 'skill']

/** 与咨询页一致：一级菜单和右侧飞出面板必须各用一套坐标，否则互相覆盖，专家面板看不见。 */
const MENU_WIDTH = 240
const SUB_PANEL_WIDTH = 360
const POPOVER_GAP = 8
const VIEWPORT_EDGE = 12

export interface CompactComposerProps {
  /** 含专家/技能标记的正文（与咨询框同一套 marker 契约） */
  instruction: string
  onInstructionChange: (value: string) => void
  expertId: string | null
  /** 切专家时由宿主清理新专家不可见的技能卡（与咨询框口径一致） */
  onExpertChange: (expertId: string | null) => void
  workspaceId: string
  onWorkspaceChange: (workspaceId: string) => void
  workspaces: Workspace[]
  token: string | null
  /**
   * 浮层边界：定时任务弹窗把面板 portal 到 body，弹窗自身的 overflow-hidden 管不到。
   * 宿主传入弹窗容器，锚点计算时把二级面板限高在弹窗内，避免它向上「跑飞」。
   */
  floatingBoundaryRef?: RefObject<HTMLElement | null>
}

export default function CompactComposer({
  instruction,
  onInstructionChange,
  expertId,
  onExpertChange,
  workspaceId,
  onWorkspaceChange,
  workspaces,
  token,
  floatingBoundaryRef,
}: CompactComposerProps) {
  const editorRef = useRef<RichInputHandle>(null)
  const [plusMenuOpen, setPlusMenuOpen] = useState(false)
  const [skillPanelOpen, setSkillPanelOpen] = useState(false)
  const [pluginPanelOpen, setPluginPanelOpen] = useState(false)
  const toolbarRef = useRef<HTMLDivElement>(null)
  const plusBtnRef = useRef<HTMLButtonElement>(null)
  const cardRef = useRef<HTMLDivElement>(null)
  /**
   * 三个浮层 portal 到 body 后失去 absolute 锚点，按实测位置算 fixed 坐标。
   * 一级菜单（240px）与二级面板（360px）各一套坐标：二级从一级右缘飞出，
   * 共用一套会精确重叠——这正是「看不到专家」的原因。
   */
  const [menuStyle, setMenuStyle] = useState<CSSProperties>({})
  const [subStyle, setSubStyle] = useState<CSSProperties>({})
  const anchorPopovers = useCallback(() => {
    const rect = plusBtnRef.current?.getBoundingClientRect()
    if (!rect) return
    // 底边贴整张卡片上沿，不能贴 ➕ 按钮顶边，否则面板下半截被输入区盖住
    const cardTop = cardRef.current?.getBoundingClientRect().top ?? rect.top
    const bottom = window.innerHeight - cardTop + POPOVER_GAP
    const menuLeft = Math.max(
      VIEWPORT_EDGE,
      Math.min(rect.left, window.innerWidth - MENU_WIDTH - VIEWPORT_EDGE),
    )
    setMenuStyle({ left: menuLeft, top: 'auto', bottom })
    const toRight = menuLeft + MENU_WIDTH + POPOVER_GAP
    const subLeft =
      toRight + SUB_PANEL_WIDTH <= window.innerWidth - VIEWPORT_EDGE
        ? toRight
        : Math.max(VIEWPORT_EDGE, menuLeft - SUB_PANEL_WIDTH - POPOVER_GAP)
    // 面板底边贴卡片上沿；高度若有 26rem 而锚点又低（弹窗里的输入卡），
    // 它会一路长到弹窗/视口之外。限制到「边界顶部 + 留白」为止，列表自身滚动。
    const boundaryTop = floatingBoundaryRef?.current?.getBoundingClientRect().top
    const topLimit = Math.max(
      VIEWPORT_EDGE,
      (boundaryTop ?? VIEWPORT_EDGE) + VIEWPORT_EDGE,
    )
    const maxSubHeight = Math.max(160, cardTop - POPOVER_GAP - topLimit)
    setSubStyle({ left: subLeft, top: 'auto', bottom, maxHeight: maxSubHeight })
  }, [floatingBoundaryRef])
  const { show: showTip, hide: hideTip, render: tipEl } = useItemTooltip()

  const { experts, loading: expertsLoading } = useExpertCatalog(true, token)
  const { skills, loading: skillsLoading } = useSkillCatalog(true, token)
  // 内置技能恒可见，专家技能只在选中该专家时可见（与 ChatInputBox 同口径）
  const visibleSkills = useMemo(
    () => skills.filter((s) => s.pluginName === 'base' || s.pluginName === expertId),
    [skills, expertId],
  )
  const selectedSkillIds = useMemo(
    () => collectChips(instruction).filter((c) => c.kind === 'skill').map((c) => c.value),
    [instruction],
  )
  const expertName = useMemo(() => {
    const found = experts.find((e) => e.id === expertId)
    return (found && expertLocalizedText(found.displayName)) || expertId
  }, [experts, expertId])
  const focusAfter = useCallback(() => {
    requestAnimationFrame(() => editorRef.current?.focusEnd())
  }, [])
  const { isRecording, isTranscribing, toggle } = useStreamingVoiceInput({
    token,
    getBaseText: () => instruction,
    onText: onInstructionChange,
    focusAfter,
  })

  const handleChipRemove = useCallback((chip: ChipRef) => {
    onInstructionChange(splitMarkers(instruction)
      .filter((seg) => seg.type !== 'chip' || seg.chip.kind !== chip.kind || seg.chip.value !== chip.value)
      .map((seg) => (seg.type === 'text' ? seg.text : encodeChip(seg.chip)))
      .join(''))
  }, [instruction, onInstructionChange])

  const handleSkillToggle = useCallback((skillId: string) => {
    if (collectChips(instruction).some((c) => c.kind === 'skill' && c.value === skillId)) return
    onInstructionChange(`${instruction}${encodeChip({ kind: 'skill', value: skillId })}`)
  }, [instruction, onInstructionChange])

  const handlePlusAction = useCallback((action: PlusMenuAction) => {
    // 与咨询页一致：一级菜单保持展开，二级面板从其右缘飞出，两者同时可见。
    setSkillPanelOpen(false)
    setPluginPanelOpen(false)
    if (action === 'expert') setPluginPanelOpen(true)
    else if (action === 'skill') setSkillPanelOpen(true)
    // 锚点在 ➕ 点击时已算过；这里补一次以应对滚动/窗口变化期间的坐标漂移
    anchorPopovers()
  }, [anchorPopovers])

  // 点击工具栏（主菜单 + 子面板）外部时整体收起
  useEffect(() => {
    const anyOpen = plusMenuOpen || skillPanelOpen || pluginPanelOpen
    if (!anyOpen) return
    const handler = (e: MouseEvent) => {
      const target = e.target
      // portal 出去的浮层不在 toolbarRef 内；点在浮层上不算「点外部」
      if (target instanceof Element && target.closest('[data-floating-panel]')) return
      if (toolbarRef.current && !toolbarRef.current.contains(target as Node)) {
        setPlusMenuOpen(false)
        setSkillPanelOpen(false)
        setPluginPanelOpen(false)
      }
    }
    document.addEventListener('mousedown', handler)
    return () => document.removeEventListener('mousedown', handler)
  }, [plusMenuOpen, skillPanelOpen, pluginPanelOpen])

  const anySubPanelOpen = plusMenuOpen || skillPanelOpen || pluginPanelOpen

  return (
    <div ref={cardRef} className="rounded-[14px] border border-[var(--c-border)] bg-[var(--c-surface)] shadow-[0_1px_2px_rgba(31,35,43,0.04)]">
      <RichInput
        ref={editorRef}
        value={instruction}
        onChange={onInstructionChange}
        placeholder="请输入"
        minLines={4}
        className="block w-full px-[20px] pt-[16px] pb-[6px] bg-transparent
                   text-[14px] leading-[24px] text-[var(--c-text)] placeholder:text-[var(--c-text-tertiary)]
                   focus:outline-none"
        submitOnEnter={false}
        onChipRemove={handleChipRemove}
      />

      <div className="flex items-center justify-between px-[16px] pb-[12px]">
        <div className="relative flex items-center gap-[2px]" ref={toolbarRef}>
          {/* 图标顺序：左起 ➕、切换工作区；右侧只留语音。➕ 在首位才与咨询页一致。 */}
          <button
            ref={plusBtnRef}
            type="button"
            onClick={() => {
              hideTip()
              if (!plusMenuOpen) anchorPopovers()
              const next = !plusMenuOpen
              setPlusMenuOpen(next)
              setSkillPanelOpen(false)
              setPluginPanelOpen(false)
            }}
            data-state={anySubPanelOpen ? 'accent' : undefined}
            aria-label="选择专家或技能"
            onMouseEnter={(e) => showTip(e, '专家 / 技能', true)}
            onMouseLeave={hideTip}
            className="btn btn-circle btn-ghost !h-[28px] !w-[28px]"
          >
            <Plus size={16} strokeWidth={2} />
          </button>

          {/* 切换工作区：复用咨询页的 ServerWorkspaceManager（菜单弹窗，不是胶囊 select）。
              只传选择相关 props，不暴露上传/新建/删除/重命名——定时任务只需要换工作区。 */}
          <ServerWorkspaceManager
            workspaceId={workspaceId}
            workspaces={workspaces}
            onSelectWorkspace={onWorkspaceChange}
          />
          {expertName && (
            <span className="flex items-center gap-[2px]">
              <button
                type="button"
                onClick={() => {
                  anchorPopovers()
                  setSkillPanelOpen(false)
                  setPluginPanelOpen(true)
                }}
                onMouseEnter={(e) => showTip(e, `专家：${expertName}`, true)}
                onMouseLeave={hideTip}
                className="max-w-[120px] truncate text-[12px] text-[var(--c-text-secondary)] hover:text-[var(--c-accent)] cursor-pointer"
              >
                {expertName}
              </button>
              <button
                type="button"
                onClick={() => onExpertChange(null)}
                aria-label="清除专家"
                onMouseEnter={(e) => showTip(e, '清除专家', true)}
                onMouseLeave={hideTip}
                className="h-[18px] w-[18px] grid place-items-center rounded-full text-[var(--c-text-tertiary)] hover:bg-[var(--c-surface-2)] hover:text-[var(--c-text)] cursor-pointer"
              >
                <X size={11} strokeWidth={2} />
              </button>
            </span>
          )}
          <PlusMenu
            open={plusMenuOpen}
            only={PLUS_ACTIONS}
            floating
            floatingStyle={menuStyle}
            onAction={handlePlusAction}
            onClose={() => setPlusMenuOpen(false)}
            onHoverItem={(action) => {
              if (action !== 'expert') setPluginPanelOpen(false)
              if (action !== 'skill') setSkillPanelOpen(false)
            }}
          />
          <SkillSelector
            open={skillPanelOpen}
            floating
            floatingStyle={subStyle}
            onClose={() => { setSkillPanelOpen(false); focusAfter() }}
            selected={selectedSkillIds}
            onChange={handleSkillToggle}
            skills={visibleSkills}
            loading={skillsLoading}
          />
          <PluginSelector
            open={pluginPanelOpen}
            floating
            floatingStyle={subStyle}
            onClose={() => setPluginPanelOpen(false)}
            selected={expertId}
            onChange={(id) => onExpertChange(id)}
            experts={experts}
            loading={expertsLoading}
            token={token}
          />
        </div>

        <button
          type="button"
          onClick={toggle}
          data-state={isRecording ? 'error' : isTranscribing ? 'accent' : undefined}
          aria-label={isRecording ? '停止录音' : isTranscribing ? '识别中…' : '语音输入'}
          onMouseEnter={(e) => showTip(e, isRecording ? '停止录音' : '语音输入', true)}
          onMouseLeave={hideTip}
          className="btn btn-circle btn-ghost !h-[28px] !w-[28px]"
        >
          {isTranscribing
            ? <LoaderCircle size={17} strokeWidth={2} className="animate-spin" />
            : isRecording
              ? <Pause size={17} strokeWidth={2} fill="currentColor" />
              : <Mic size={17} strokeWidth={2} />}
        </button>
      </div>
      {tipEl}
    </div>
  )
}
