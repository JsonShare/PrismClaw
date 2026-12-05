/** PrismDoc 富文本工具栏（P2-02 + §9 导出）。
 *
 * 外壳直接复用 Tiptap 官方 UI Components（MIT，源文件经 CLI 装入 src/components）：
 * Toolbar / ToolbarGroup / ToolbarSeparator / Spacer，分组与键盘导航与官网模板一致。
 * 官方 Toolbar 的 variant 默认是 fixed（强制 --white 背景 + sticky），会覆盖
 * 「背景与中间栏一致」的要求，故用 floating + data-plain 让背景透明；
 * justify-center 保住居中，Spacer 只传固定 size（不启用默认 flex:1，
 * 否则会把控件推到两端，破坏居中）。
 *
 * 按产品裁决排除：Code Block、Add image、Superscript、Subscript、主题切换。
 * 编辑器扩展只多注册 StarterKit 没有的 Highlight / TextAlign / TaskList /
 * TaskItem；blockquote 由 StarterKit 提供，不重复注册。
 *
 * 排版设置分为页面视图与阅读模式：页面视图遵守 Word 导出契约；
 * 阅读偏好只切宿主 class，不写进文档事件，也不改变 revision。
 */
import { useState } from 'react'
import { FileInput, Settings2 } from 'lucide-react'
import type { Editor } from '@tiptap/core'
import { Button } from '@/components/tiptap-ui-primitive/button'
import { Toolbar, ToolbarGroup, ToolbarSeparator } from '@/components/tiptap-ui-primitive/toolbar'
import { Spacer } from '@/components/tiptap-ui-primitive/spacer'
import { UndoRedoButton } from '@/components/tiptap-ui/undo-redo-button'
import { HeadingDropdownMenu } from '@/components/tiptap-ui/heading-dropdown-menu'
import { ListDropdownMenu } from '@/components/tiptap-ui/list-dropdown-menu'
import { BlockquoteButton } from '@/components/tiptap-ui/blockquote-button'
import { MarkButton } from '@/components/tiptap-ui/mark-button'
import { ColorHighlightButton } from '@/components/tiptap-ui/color-highlight-button'
import { HighlighterIcon } from '@/components/tiptap-icons/highlighter-icon'
import { TextAlignDropdownMenu } from '@/components/tiptap-ui/text-align-dropdown-menu'
import { LinkPopover } from '@/components/tiptap-ui/link-popover'

export type PrismDocViewMode = 'print' | 'reading'

export interface PrismDocTypography {
  /** 页面视图与 Word 导出一致；阅读模式只优化屏幕阅读。 */
  mode: PrismDocViewMode
  /** 阅读模式使用无衬线字体；页面视图忽略此项。 */
  sans: boolean
  /** 阅读模式保留首行缩进；页面视图忽略此项。 */
  indent: boolean
  /** 阅读模式保留两端对齐；页面视图忽略此项。 */
  justify: boolean
}

interface Props {
  editor: Editor | null
  /** 审阅视图只读：编辑命令禁用，导出仍可用。 */
  readOnly?: boolean
  onExportWord: () => void
  typography: PrismDocTypography
  onTypographyChange: (next: PrismDocTypography) => void
}

/** 分组之间的固定间隔；不给 Spacer 默认 flex:1，避免破坏居中。 */
function GroupGap() {
  return (
    <>
      <Spacer size="6px" />
      <ToolbarSeparator />
      <Spacer size="6px" />
    </>
  )
}

type ReadingPreferenceKey = 'sans' | 'indent' | 'justify'

const TYPOGRAPHY_ROWS: Array<{ key: ReadingPreferenceKey; label: string }> = [
  { key: 'sans', label: '无衬线字体' },
  { key: 'indent', label: '首行缩进' },
  { key: 'justify', label: '两端对齐' },
]

export default function PrismDocToolbar({
  editor, readOnly, onExportWord, typography, onTypographyChange,
}: Props) {
  const [settingsOpen, setSettingsOpen] = useState(false)

  return (
    <Toolbar
      variant="floating"
      data-plain="true"
      aria-label="文稿工具栏"
      style={{ overflow: 'visible' }}
      className="min-w-0 flex-wrap items-center justify-center gap-0.5"
    >
      <ToolbarGroup>
        <UndoRedoButton editor={editor} action="undo" aria-label="撤销" disabled={readOnly} />
        <UndoRedoButton editor={editor} action="redo" aria-label="重做" disabled={readOnly} />
        <HeadingDropdownMenu
          editor={editor}
          levels={[1, 2, 3]}
          aria-label="标题级别"
          disabled={readOnly}
        />
        <ListDropdownMenu
          editor={editor ?? undefined}
          types={['bulletList', 'orderedList', 'taskList']}
          aria-label="列表"
          disabled={readOnly}
        />
        <BlockquoteButton editor={editor} aria-label="引用块" disabled={readOnly} />
      </ToolbarGroup>

      <GroupGap />

      <ToolbarGroup>
        <MarkButton editor={editor} type="bold" aria-label="加粗" disabled={readOnly} />
        <MarkButton editor={editor} type="italic" aria-label="斜体" disabled={readOnly} />
        <MarkButton editor={editor} type="strike" aria-label="删除线" disabled={readOnly} />
        <MarkButton editor={editor} type="code" aria-label="行内代码" disabled={readOnly} />
        <MarkButton editor={editor} type="underline" aria-label="下划线" disabled={readOnly} />
        {/* 官方 useColorHighlight 在不传 highlightColor 时直接 return false，
            必须给颜色值；用官方黄色变量，与 Simple Editor 默认一致。 */}
        <ColorHighlightButton
          editor={editor}
          highlightColor="var(--tt-color-highlight-yellow)"
          aria-label="高亮"
          disabled={readOnly}
        >
          <HighlighterIcon className="tiptap-button-icon" />
        </ColorHighlightButton>
        <LinkPopover editor={editor} aria-label="链接" disabled={readOnly} />
        <TextAlignDropdownMenu
          editor={editor}
          alignments={['left', 'center', 'right', 'justify']}
          aria-label="对齐"
          disabled={readOnly}
        />
        <div className="pdoc-settings">
          <Button
            type="button"
            variant="ghost"
            tooltip="排版设置"
            aria-label="排版设置"
            onClick={() => setSettingsOpen((v) => !v)}
          >
            <Settings2 className="tiptap-button-icon" />
          </Button>
          {settingsOpen && (
            <div className="pdoc-settings-panel" role="dialog" aria-label="排版设置">
              <div className="pdoc-settings-title">视图与排版</div>
              <div className="pdoc-settings-row">
                <span>页面视图（与导出一致）</span>
                <button
                  type="button"
                  className="pdoc-settings-switch"
                  data-on={typography.mode === 'print'}
                  aria-label="页面视图"
                  aria-pressed={typography.mode === 'print'}
                  onClick={() => onTypographyChange({ ...typography, mode: 'print' })}
                />
              </div>
              <div className="pdoc-settings-row">
                <span>阅读模式（仅屏幕）</span>
                <button
                  type="button"
                  className="pdoc-settings-switch"
                  data-on={typography.mode === 'reading'}
                  aria-label="阅读模式"
                  aria-pressed={typography.mode === 'reading'}
                  onClick={() => onTypographyChange({ ...typography, mode: 'reading' })}
                />
              </div>
              {typography.mode === 'reading' ? (
                <>
                  {TYPOGRAPHY_ROWS.map((row) => (
                    <div className="pdoc-settings-row" key={row.key}>
                      <span>{row.label}</span>
                      <button
                        type="button"
                        className="pdoc-settings-switch"
                        data-on={typography[row.key]}
                        aria-label={row.label}
                        aria-pressed={typography[row.key]}
                        onClick={() => onTypographyChange({
                          ...typography,
                          [row.key]: !typography[row.key],
                        })}
                      />
                    </div>
                  ))}
                  <div className="pdoc-settings-note">阅读偏好只影响屏幕，不改变 Word 导出。</div>
                </>
              ) : (
                <div className="pdoc-settings-note">当前按 Word 导出规范显示；阅读偏好仅在阅读模式生效。</div>
              )}
            </div>
          )}
        </div>
      </ToolbarGroup>

      <GroupGap />

      <ToolbarGroup>
        {/* 官方 Button 提供 hover 灰底与黑色 tooltip。 */}
        <Button type="button" variant="ghost" tooltip="导出为 Word" onClick={onExportWord}>
          <FileInput className="tiptap-button-icon" />
          <span className="tiptap-button-text">导出 Word</span>
        </Button>
      </ToolbarGroup>
    </Toolbar>
  )
}
